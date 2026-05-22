"""
Extractor — pull multi-turn agent trajectories from workloft_audit_log.

A trajectory is one session_id's turns, ordered by created_at. Each turn is a dict
with the audit-log fields the compiler needs to reconstruct what happened.

Usage:
    from extract import iter_trajectories
    for traj in iter_trajectories(min_turns=5, limit=50):
        print(traj["session_id"], len(traj["turns"]))
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Iterator
from urllib import error as urlerror, parse as urlparse, request as urlrequest


def _load_env(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    out = {}
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _creds() -> tuple[str, str]:
    env = _load_env("/home/workloft/conexus/.env")
    return (
        os.environ.get("NEXT_PUBLIC_SUPABASE_URL") or env.get("NEXT_PUBLIC_SUPABASE_URL", ""),
        os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or env.get("SUPABASE_SERVICE_ROLE_KEY", ""),
    )


def _supabase_get(path: str, params: dict | None = None, range_header: str | None = None) -> list[dict]:
    base, key = _creds()
    if not base or not key:
        raise RuntimeError("Supabase creds missing")
    url = f"{base.rstrip('/')}/rest/v1/{path}"
    if params:
        url += "?" + urlparse.urlencode(params, safe=",.()*=:")
    headers = {"apikey": key, "Authorization": f"Bearer {key}"}
    if range_header:
        headers["Range"] = range_header
    req = urlrequest.Request(url, headers=headers)
    with urlrequest.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def fetch_all_sessions(min_turns: int = 3) -> list[tuple[str, int]]:
    """Return [(session_id, turn_count)] sorted by turn_count desc."""
    sessions: dict[str, int] = {}
    offset = 0
    page = 1000
    while True:
        rows = _supabase_get(
            "workloft_audit_log",
            {"select": "session_id", "order": "created_at.desc"},
            range_header=f"{offset}-{offset + page - 1}",
        )
        if not rows:
            break
        for r in rows:
            sid = r.get("session_id")
            if sid:
                sessions[sid] = sessions.get(sid, 0) + 1
        if len(rows) < page:
            break
        offset += page
    return sorted(
        ((sid, n) for sid, n in sessions.items() if n >= min_turns),
        key=lambda x: -x[1],
    )


def fetch_session(session_id: str) -> list[dict]:
    """Fetch all turns for one session, ordered by created_at asc."""
    turns: list[dict] = []
    offset = 0
    page = 1000
    while True:
        rows = _supabase_get(
            "workloft_audit_log",
            {
                "select": "id,agent,action,tool,category,arguments,response,success,error,cost_usd,duration_ms,created_at",
                "session_id": f"eq.{session_id}",
                "order": "created_at.asc",
            },
            range_header=f"{offset}-{offset + page - 1}",
        )
        if not rows:
            break
        turns.extend(rows)
        if len(rows) < page:
            break
        offset += page
    return turns


def iter_trajectories(min_turns: int = 5, limit: int | None = None,
                       agent_filter: str | None = None) -> Iterator[dict]:
    """Yield trajectories ordered by turn_count desc."""
    sessions = fetch_all_sessions(min_turns=min_turns)
    yielded = 0
    for sid, n in sessions:
        turns = fetch_session(sid)
        if not turns:
            continue
        if agent_filter and turns[0].get("agent") != agent_filter:
            continue
        yield {
            "session_id": sid,
            "turn_count": len(turns),
            "agent": turns[0].get("agent"),
            "started_at": turns[0].get("created_at"),
            "turns": turns,
        }
        yielded += 1
        if limit and yielded >= limit:
            return


def render_trajectory_text(traj: dict, max_chars_per_turn: int = 600) -> str:
    """Compact text representation for sending to an LLM."""
    lines = [
        f"Session: {traj['session_id']}",
        f"Agent: {traj.get('agent') or '(unknown)'}",
        f"Turn count: {traj['turn_count']}",
        f"Started: {traj.get('started_at') or '(unknown)'}",
        "",
        "TURNS:",
    ]
    for i, t in enumerate(traj["turns"]):
        args = json.dumps(t.get("arguments") or {}, default=str)[:max_chars_per_turn]
        resp = json.dumps(t.get("response") or {}, default=str)[:max_chars_per_turn]
        status = "ok" if t.get("success") else f"FAIL: {t.get('error') or ''}"
        lines.append(
            f"#{i+1:03d} [{t.get('agent')}] {t.get('action')} via {t.get('tool') or '-'} "
            f"({t.get('category')}, {status})"
        )
        lines.append(f"     args: {args}")
        lines.append(f"     resp: {resp}")
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("--min-turns", type=int, default=5)
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--agent")
    p.add_argument("--show", action="store_true", help="Print full trajectory text")
    args = p.parse_args()

    for traj in iter_trajectories(min_turns=args.min_turns, limit=args.limit,
                                  agent_filter=args.agent):
        print(f"{traj['session_id']}  {traj['agent']:>8}  {traj['turn_count']:>4} turns  "
              f"started {traj['started_at']}")
        if args.show:
            print(render_trajectory_text(traj))
            print("-" * 80)
