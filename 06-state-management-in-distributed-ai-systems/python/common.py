"""Shared paths, fixtures, the fake clock, the model-call counter and allowlisted logging."""

import json
import sqlite3
from pathlib import Path

DEMO = Path(__file__).resolve().parent.parent
DATA = DEMO / "data"
CONFIG = json.loads((DATA / "config.json").read_text())
FIXTURE = json.loads((DATA / "conversation.json").read_text())

CONV = CONFIG["conversation_id"]
USER = CONFIG["user_id"]
TENANT = CONFIG["tenant_id"]
PHONE = CONFIG["phone"]
MARKER = CONFIG["redaction_marker"]
MSG = FIXTURE["messages"]

LOG_FIELDS = ("event", "scenario", "design", "conversation_id", "seq", "outcome", "n", "token")


def connect(path, timeout=5.0):
    """Autocommit connection: transactions are opened explicitly with BEGIN."""
    db = sqlite3.connect(path, timeout=timeout, isolation_level=None)
    db.execute("PRAGMA foreign_keys = ON")
    return db


def store(sdir, timeout=5.0):
    return connect(Path(sdir) / "store.db", timeout)


def now(db):
    return db.execute("SELECT now FROM clock").fetchone()[0]


def advance(sdir, seconds):
    db = store(sdir)
    db.execute("UPDATE clock SET now = now + ?", (seconds,))
    db.close()


def call_model(db, kind, actor):
    """Record one model call; its row id is the call number n, global across processes."""
    return db.execute("INSERT INTO model_calls (kind, actor) VALUES (?, ?)", (kind, actor)).lastrowid


def log(sdir, actor, **fields):
    """Append one log line, keeping only allowlisted fields: message content never reaches a log."""
    record = {k: fields[k] for k in LOG_FIELDS if k in fields}
    record["actor"] = actor
    path = Path(sdir) / "logs" / f"{actor}.jsonl"
    path.parent.mkdir(exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


def turn_text(turns):
    return "\n".join(t["content"] for t in turns)
