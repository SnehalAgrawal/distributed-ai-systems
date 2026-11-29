"""store.db: the application's system of record, its schema, and the fixture loader."""

import json
from pathlib import Path

from common import CONFIG, CONV, FIXTURE, USER, connect

SCHEMA = """
CREATE TABLE clock (now INTEGER NOT NULL);
CREATE TABLE model_calls (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, actor TEXT);
CREATE TABLE conversations (conversation_id TEXT PRIMARY KEY, user_id TEXT,
    provider_conversation_id TEXT, doc TEXT);
CREATE TABLE turns (conversation_id TEXT NOT NULL, seq INTEGER NOT NULL, role TEXT, user_id TEXT,
    content TEXT, status TEXT, heartbeat INTEGER, context_turns INTEGER, author TEXT,
    UNIQUE (conversation_id, seq));
CREATE TABLE summaries (conversation_id TEXT PRIMARY KEY, text TEXT, version INTEGER,
    covers_from INTEGER, covers_to INTEGER);
CREATE TABLE claims (job_id TEXT PRIMARY KEY, owner TEXT, lease_until INTEGER, token INTEGER);
CREATE TABLE jobs (job_id TEXT PRIMARY KEY, result_by TEXT, result_digest TEXT);
CREATE TABLE runs (conversation_id TEXT PRIMARY KEY, owner TEXT, lease_until INTEGER);
CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, actor TEXT, conversation_id TEXT);
CREATE TABLE chunks (chunk_id TEXT PRIMARY KEY, conversation_id TEXT, from_seq INTEGER, to_seq INTEGER,
    text TEXT);
CREATE TABLE cache (key TEXT PRIMARY KEY, value TEXT, source_conversation TEXT);
CREATE TABLE tombstones (conversation_id TEXT, seq INTEGER, erased_at INTEGER);
"""

# Which store each table belongs to, for the holder search (E8).
TABLE_STORE = {
    "turns": "transcript",
    "conversations": "transcript",
    "summaries": "summary",
    "chunks": "chunks",
    "cache": "cache",
    "tombstones": "tombstones",
    "claims": "claims",
    "jobs": "jobs",
    "runs": "runs",
    "events": "events",
    "clock": "clock",
    "model_calls": "model_calls",
}


def create(sdir, turns_through=12, summary=True, doc=False, provider_link=False):
    """A fresh store.db holding conv-42's first `turns_through` turns (12 from the fixture, then 13-14)."""
    sdir = Path(sdir)
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "logs").mkdir(exist_ok=True)
    db = connect(sdir / "store.db")
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript(SCHEMA)
    db.execute("INSERT INTO clock VALUES (?)", (CONFIG["clock_start"],))
    turns = fixture_turns(turns_through)
    db.execute("BEGIN")
    db.execute(
        "INSERT INTO conversations VALUES (?, ?, ?, ?)",
        (
            CONV,
            USER,
            CONFIG["provider_conversation_id"] if provider_link else None,
            json.dumps([{"role": t["role"], "content": t["content"]} for t in turns]) if doc else None,
        ),
    )
    for t in turns:
        db.execute(
            "INSERT INTO turns (conversation_id, seq, role, user_id, content, status, author)"
            " VALUES (?, ?, ?, ?, ?, 'completed', 'fixture')",
            (CONV, t["seq"], t["role"], USER if t["role"] == "user" else None, t["content"]),
        )
    for job in ("summary:" + CONV, "notes:" + CONV):
        db.execute("INSERT INTO claims VALUES (?, NULL, 0, 0)", (job,))
    db.execute("INSERT INTO jobs VALUES (?, NULL, NULL)", ("notes:" + CONV,))
    if summary:
        s = FIXTURE["summary_v1"]
        db.execute("INSERT INTO summaries VALUES (?, ?, 1, ?, ?)", (CONV, s["text"], s["covers_from"], s["covers_to"]))
    db.execute("COMMIT")
    db.close()


def fixture_turns(through):
    turns = [dict(t) for t in FIXTURE["turns"]]
    if through >= 13:
        turns.append({"seq": 13, "role": "user", "content": FIXTURE["messages"]["correction"]})
    if through >= 14:
        turns.append(
            {"seq": 14, "role": "assistant", "content": "Done: the confirmation will go to finance@birch.example."}
        )
    return [t for t in turns if t["seq"] <= through]


def load_turns(db, conversation_id=CONV, through=None):
    sql = "SELECT seq, role, content FROM turns WHERE conversation_id = ?"
    args = [conversation_id]
    if through is not None:
        sql += " AND seq <= ?"
        args.append(through)
    rows = db.execute(sql + " ORDER BY seq", args).fetchall()
    return [{"seq": s, "role": r, "content": c} for s, r, c in rows]
