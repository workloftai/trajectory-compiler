"""Storage layer — write compiled QA pairs to local SQLite, optionally mirror to Supabase."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib import error as urlerror, request as urlrequest

DEFAULT_DB = Path(__file__).resolve().parent / "data" / "qa_pairs.sqlite"

DDL = """
CREATE TABLE IF NOT EXISTS qa_pairs (
  id              TEXT PRIMARY KEY,
  session_id      TEXT NOT NULL,
  agent           TEXT,
  turn_count      INTEGER NOT NULL,
  question        TEXT NOT NULL,
  answer          TEXT NOT NULL,
  supporting_turns TEXT NOT NULL,   -- JSON array
  qa_type         TEXT NOT NULL,
  source_model    TEXT,
  cost_usd        REAL DEFAULT 0,
  raw_extraction  TEXT,             -- JSON
  created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qa_session ON qa_pairs (session_id);
CREATE INDEX IF NOT EXISTS idx_qa_agent   ON qa_pairs (agent);
CREATE INDEX IF NOT EXISTS idx_qa_type    ON qa_pairs (qa_type);
"""


def _open_db(path: Path | str | None = None) -> sqlite3.Connection:
    p = Path(path) if path else DEFAULT_DB
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.executescript(DDL)
    return conn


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


def _mirror_supabase(rows: list[dict]) -> bool:
    base, key = _creds()
    if not base or not key:
        return False
    data = json.dumps(rows).encode()
    req = urlrequest.Request(
        f"{base.rstrip('/')}/rest/v1/workloft_trajectory_qa_pairs",
        data=data,
        headers={
            "apikey": key, "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Prefer": "return=minimal",
        },
    )
    try:
        with urlrequest.urlopen(req, timeout=15) as r:
            r.read()
        return True
    except urlerror.HTTPError as e:
        body = e.read()[:200].decode("utf-8", "replace")
        print(f"[store] supabase mirror skipped ({e.code}): {body}", file=sys.stderr)
        return False
    except Exception as e:
        print(f"[store] supabase mirror skipped: {e}", file=sys.stderr)
        return False


def insert_pairs(session_id: str, agent: str, turn_count: int,
                 pairs: list[dict], meta: dict,
                 db_path: Path | str | None = None,
                 supabase_mirror: bool = False) -> int:
    """Insert pairs into SQLite; optionally mirror to Supabase. Returns rows written."""
    if not pairs:
        return 0
    rows = []
    now = datetime.now(timezone.utc).isoformat()
    per_pair_cost = meta.get("cost_usd", 0.0) / max(len(pairs), 1)
    for p in pairs:
        rows.append({
            "id": str(uuid.uuid4()),
            "session_id": session_id,
            "agent": agent or "unknown",
            "turn_count": int(turn_count),
            "question": p["question"],
            "answer": p["answer"],
            "supporting_turns": json.dumps(p["supporting_turns"]),
            "qa_type": p["qa_type"],
            "source_model": meta.get("model_id"),
            "cost_usd": float(per_pair_cost),
            "raw_extraction": json.dumps(p),
            "created_at": now,
        })

    conn = _open_db(db_path)
    try:
        conn.executemany(
            """INSERT INTO qa_pairs (id, session_id, agent, turn_count, question, answer,
                                     supporting_turns, qa_type, source_model, cost_usd,
                                     raw_extraction, created_at)
               VALUES (:id, :session_id, :agent, :turn_count, :question, :answer,
                       :supporting_turns, :qa_type, :source_model, :cost_usd,
                       :raw_extraction, :created_at)""",
            rows,
        )
        conn.commit()
    finally:
        conn.close()

    if supabase_mirror:
        # Supabase expects array columns (text[]); we already serialised to JSON for SQLite.
        sb_rows = []
        for src, row in zip(pairs, rows):
            sb_rows.append({
                "session_id": row["session_id"],
                "agent": row["agent"],
                "turn_count": row["turn_count"],
                "question": row["question"],
                "answer": row["answer"],
                "supporting_turn_ids": src["supporting_turns"],
                "qa_type": row["qa_type"],
                "source_model": row["source_model"],
                "cost_usd": row["cost_usd"],
                "raw_extraction": src,
            })
        _mirror_supabase(sb_rows)
    return len(rows)


def stats(db_path: Path | str | None = None) -> dict:
    conn = _open_db(db_path)
    try:
        total = conn.execute("SELECT COUNT(*) FROM qa_pairs").fetchone()[0]
        cost = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM qa_pairs").fetchone()[0]
        by_type = dict(conn.execute(
            "SELECT qa_type, COUNT(*) FROM qa_pairs GROUP BY qa_type"
        ).fetchall())
        by_agent = dict(conn.execute(
            "SELECT agent, COUNT(*) FROM qa_pairs GROUP BY agent"
        ).fetchall())
        sessions = conn.execute(
            "SELECT COUNT(DISTINCT session_id) FROM qa_pairs"
        ).fetchone()[0]
        return {
            "total": int(total),
            "sessions": int(sessions),
            "cost_usd": float(cost),
            "by_type": by_type,
            "by_agent": by_agent,
        }
    finally:
        conn.close()


def sample(db_path: Path | str | None = None, *, limit: int = 5,
           qa_type: str | None = None) -> list[dict]:
    conn = _open_db(db_path)
    try:
        q = ("SELECT session_id, agent, qa_type, question, answer, "
             "       supporting_turns, source_model, turn_count "
             "FROM qa_pairs ")
        params: list = []
        if qa_type:
            q += "WHERE qa_type = ? "
            params.append(qa_type)
        q += "ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        rows = []
        for r in conn.execute(q, params):
            rows.append({
                "session_id": r[0],
                "agent": r[1],
                "qa_type": r[2],
                "question": r[3],
                "answer": r[4],
                "supporting_turns": json.loads(r[5]),
                "source_model": r[6],
                "turn_count": r[7],
            })
        return rows
    finally:
        conn.close()
