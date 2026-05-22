#!/usr/bin/env python3
"""trajectory-compiler — CLI.

Commands:
    extract            List candidate trajectories.
    compile            Compile trajectories into QA pairs and store them.
    stats              Show stored-pair distribution.
    sample             Show N sample pairs from the DB.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from compile import compile_trajectory
from extract import iter_trajectories, render_trajectory_text
from store import insert_pairs, stats


def cmd_extract(args) -> int:
    for traj in iter_trajectories(
        min_turns=args.min_turns, limit=args.limit, agent_filter=args.agent
    ):
        print(f"{traj['session_id']:<40s}  {traj['agent']:>8}  {traj['turn_count']:>5} turns  "
              f"{traj['started_at']}")
    return 0


def cmd_compile(args) -> int:
    total_pairs = 0
    total_cost = 0.0
    total_compiled = 0
    started = time.monotonic()
    for traj in iter_trajectories(
        min_turns=args.min_turns, limit=args.limit, agent_filter=args.agent
    ):
        pairs, meta = compile_trajectory(traj, tier=args.tier)
        if args.dry_run:
            written = 0
        else:
            written = insert_pairs(
                traj["session_id"], traj.get("agent") or "unknown",
                traj["turn_count"], pairs, meta,
                db_path=args.db, supabase_mirror=args.supabase_mirror,
            )
        total_pairs += written
        total_cost += meta["cost_usd"]
        total_compiled += 1
        marker = "DRY" if args.dry_run else "OK "
        print(f"[{marker}] {traj['session_id']:<40s}  {traj['turn_count']:>5} turns  "
              f"→ {len(pairs)} pairs  ${meta['cost_usd']:.4f}  via {meta['model_id']}")
    elapsed = time.monotonic() - started
    print(f"\n--- compiled {total_compiled} trajectories in {elapsed:.1f}s ---")
    print(f"--- {total_pairs} pairs stored, ${total_cost:.4f} total compute cost ---")
    return 0


def cmd_stats(args) -> int:
    from store import stats as get_stats
    s = get_stats(getattr(args, "db", None))
    if not s or not s["total"]:
        print("(no data yet — run `compile` first)")
        return 1
    print(f"Total stored QA pairs: {s['total']}")
    print(f"Distinct sessions:     {s['sessions']}")
    print(f"Total compute cost:    ${s['cost_usd']:.4f}")
    print("By type:")
    for t, n in sorted(s["by_type"].items(), key=lambda x: -x[1]):
        print(f"  {t:<12s} {n}")
    print("By agent:")
    for a, n in sorted(s["by_agent"].items(), key=lambda x: -x[1]):
        print(f"  {a:<12s} {n}")
    return 0


def cmd_sample(args) -> int:
    from store import sample as get_sample
    rows = get_sample(getattr(args, "db", None), limit=args.limit, qa_type=args.qa_type)
    if not rows:
        print("(no pairs found)")
        return 1
    for r in rows:
        print(f"\n— [{r['qa_type']:>11}] {r['agent']} · {r['session_id']} "
              f"({r['turn_count']} turns, via {r['source_model']})")
        print(f"  supporting: {r['supporting_turns']}")
        print(f"  Q: {r['question']}")
        print(f"  A: {r['answer']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="trajectory-compiler")
    sub = p.add_subparsers(dest="cmd", required=True)

    pe = sub.add_parser("extract", help="List candidate trajectories")
    pe.add_argument("--min-turns", type=int, default=5)
    pe.add_argument("--limit", type=int, default=20)
    pe.add_argument("--agent")

    pc = sub.add_parser("compile", help="Compile + store QA pairs")
    pc.add_argument("--min-turns", type=int, default=5)
    pc.add_argument("--limit", type=int, default=20)
    pc.add_argument("--tier", default="cheap")
    pc.add_argument("--agent")
    pc.add_argument("--dry-run", action="store_true")
    pc.add_argument("--db", help="SQLite path (default: ./data/qa_pairs.sqlite)")
    pc.add_argument("--supabase-mirror", action="store_true",
                    help="Also INSERT into workloft_trajectory_qa_pairs on Supabase")

    pst = sub.add_parser("stats", help="Show distribution of stored pairs")
    pst.add_argument("--db")

    ps = sub.add_parser("sample", help="Show recent stored pairs")
    ps.add_argument("--limit", type=int, default=5)
    ps.add_argument("--qa-type")
    ps.add_argument("--db")

    args = p.parse_args(argv)
    return {
        "extract": cmd_extract,
        "compile": cmd_compile,
        "stats": cmd_stats,
        "sample": cmd_sample,
    }[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
