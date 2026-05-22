"""
Compiler — turn a trajectory into structured QA pairs via an LLM.

ACC-style: long multi-turn agent runs contain implicit supervision for long-context
reasoning. A useful QA pair asks something whose answer requires combining
non-adjacent turns from the trajectory. We extract those pairs and store them as
training/evaluation data.

Usage:
    from compile import compile_trajectory
    pairs = compile_trajectory(traj, model_tier="cheap")
    # → list[dict] with: question, answer, supporting_turns, qa_type
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, "/home/workloft/ruby")
sys.path.insert(0, "/home/workloft/audit")

import ruby  # type: ignore
from logger import log as audit_log  # type: ignore

from extract import render_trajectory_text

SYSTEM_PROMPT = """You distil multi-turn AI-agent trajectories into long-context QA pairs.

You will receive a trajectory: an ordered list of turns produced by an agent, each
turn showing an action, the arguments it called with, and the response it received.

Your task: extract 1–5 QA pairs where the ANSWER requires combining information
from at least TWO non-adjacent turns. These pairs are training / evaluation data
for long-context reasoning, so:

  • The question must be answerable ONLY by reading the trajectory. Do not ask
    questions whose answer is general knowledge.
  • The answer must be grounded in the trajectory text. Quote the relevant fact.
  • supporting_turns must list the turn numbers (e.g. ["#003","#017"]) that
    contain the evidence. Two or more is required.
  • qa_type ∈ {factoid, reasoning, composition, temporal, other}.
      - factoid    : single fact that needs two turns to recover (e.g. "what did
                     the call at turn 17 use as its input, given turn 3's output?")
      - composition: multi-step combination across the trajectory
      - reasoning  : requires inference, not just lookup
      - temporal   : depends on order/before-after
      - other      : doesn't fit cleanly

If the trajectory is degenerate (all turns identical, or no cross-turn dependency),
return an empty list rather than inventing pairs.

Return ONLY a JSON array. No prose, no markdown fences. Schema per item:

  {"question": str, "answer": str, "supporting_turns": [str,...], "qa_type": str}
"""


def _strip_fences(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _extract_json_array(text: str) -> list[dict]:
    text = _strip_fences(text)
    # Find first `[` and last `]`
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return []
    blob = text[start : end + 1]
    try:
        parsed = json.loads(blob)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [p for p in parsed if isinstance(p, dict)]


VALID_TYPES = {"factoid", "reasoning", "composition", "temporal", "other"}


def _validate(pair: dict) -> dict | None:
    q = (pair.get("question") or "").strip()
    a = (pair.get("answer") or "").strip()
    sup = pair.get("supporting_turns") or []
    qa_type = (pair.get("qa_type") or "other").strip().lower()
    if not q or not a:
        return None
    if not isinstance(sup, list) or len(sup) < 2:
        return None
    sup = [str(s).strip() for s in sup if str(s).strip()]
    if len({s for s in sup}) < 2:
        return None
    if qa_type not in VALID_TYPES:
        qa_type = "other"
    return {
        "question": q,
        "answer": a,
        "supporting_turns": sup,
        "qa_type": qa_type,
    }


def compile_trajectory(traj: dict, *, tier: str = "cheap",
                       max_turns_for_llm: int = 60,
                       max_tokens: int = 1500) -> tuple[list[dict], dict]:
    """Compile one trajectory into QA pairs.

    Returns (pairs, meta) where meta = {model_id, cost_usd, raw_text}.
    """
    # If a trajectory is longer than the LLM-window-friendly cap, sub-sample
    # evenly so we still capture long-range dependencies.
    turns = traj["turns"]
    if len(turns) > max_turns_for_llm:
        step = max(1, len(turns) // max_turns_for_llm)
        sampled = turns[::step][:max_turns_for_llm]
        traj_for_prompt = {**traj, "turns": sampled}
        sample_note = (
            f"\n[NOTE: trajectory has {len(turns)} turns; sub-sampled to "
            f"{len(sampled)} every {step}th turn for context.]"
        )
    else:
        traj_for_prompt = traj
        sample_note = ""

    body = render_trajectory_text(traj_for_prompt) + sample_note

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": body},
    ]

    text, model_dict = ruby.chat(
        messages,
        category="classify",
        tier=tier,
        max_tokens=max_tokens,
        temperature=0.0,
    )

    raw_pairs = _extract_json_array(text)
    pairs = []
    for p in raw_pairs:
        v = _validate(p)
        if v:
            pairs.append(v)

    cost = ruby.estimate_cost(
        model_dict,
        in_tokens=len(body) // 4 + 200,
        out_tokens=len(text) // 4,
    )

    meta = {
        "model_id": model_dict.get("id"),
        "cost_usd": float(cost),
        "raw_text": text,
    }

    audit_log(
        agent="bob",
        action="trajectory_compile",
        tool=model_dict.get("id"),
        category="compute",
        arguments={"session_id": traj["session_id"], "turn_count": traj["turn_count"]},
        response={"pairs_extracted": len(pairs), "raw_preview": text[:200]},
        cost_usd=float(cost),
        actor="trajectory-compiler",
    )

    return pairs, meta


if __name__ == "__main__":
    import argparse

    from extract import iter_trajectories

    p = argparse.ArgumentParser()
    p.add_argument("--min-turns", type=int, default=5)
    p.add_argument("--limit", type=int, default=3)
    p.add_argument("--tier", default="cheap")
    p.add_argument("--agent")
    args = p.parse_args()

    for traj in iter_trajectories(min_turns=args.min_turns, limit=args.limit,
                                  agent_filter=args.agent):
        print(f"=== {traj['session_id']} ({traj['turn_count']} turns, agent={traj['agent']}) ===")
        pairs, meta = compile_trajectory(traj, tier=args.tier)
        print(f"model={meta['model_id']}  cost=${meta['cost_usd']:.4f}  "
              f"pairs={len(pairs)}")
        for i, pair in enumerate(pairs, 1):
            print(f"  [{i}] ({pair['qa_type']}) supporting={pair['supporting_turns']}")
            print(f"      Q: {pair['question']}")
            print(f"      A: {pair['answer']}")
