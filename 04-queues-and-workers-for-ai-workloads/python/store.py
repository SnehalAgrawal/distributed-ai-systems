"""The job record (jobs.db): the application's durable state. The broker never reads or writes it.

Copied from 03-synchronous-vs-asynchronous-ai-workflows (code freeze v2) and extended for queue workers:
- counters: attempts (executions started), lease_version (incremented by every claim and by the reconciler);
- conditional transitions: an execution's writes apply only while the job's lease_version is still its own
  (`conditional=False` is the naive consumer, which writes whatever the row says);
- tables: transitions (every status change), deliveries (every message a worker received, and what it did),
  writes (every attempted terminal or requeue write, accepted or refused), dead_letters (the reconciler's records).

Status: queued -> running -> succeeded | failed | cancelled, with cancel_requested between running and cancelled;
running -> running when a redelivered message is claimed; running -> queued for a retry (#45's names).
Times are time.monotonic(): one clock for every process on this machine, and the clock every log uses.
"""

import json
import sqlite3
import time
import uuid

TERMINAL = ("succeeded", "failed", "cancelled")
ACTIVE = ("queued", "running", "cancel_requested")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  idem_key TEXT UNIQUE,          -- NULL when the client sent no key; a key can create one job only
  body_hash TEXT NOT NULL,
  document_id TEXT NOT NULL,
  status TEXT NOT NULL,
  steps_total INTEGER NOT NULL,
  current_step TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,       -- executions started (claims)
  lease_version INTEGER NOT NULL DEFAULT 0,  -- incremented by every claim and by the reconciler
  owner TEXT,                                -- the worker that made the latest claim
  failure_kind TEXT,                         -- permanent | dead_lettered | enqueue_failed
  last_error TEXT,
  last_error_kind TEXT,                      -- transient | permanent | unexpected
  created_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL,
  result TEXT,
  result_execution INTEGER                   -- which execution's result is stored
);
CREATE TABLE IF NOT EXISTS steps (
  job_id TEXT NOT NULL,
  step TEXT NOT NULL,
  output TEXT NOT NULL,
  finished_at REAL NOT NULL,
  PRIMARY KEY (job_id, step)
);
CREATE TABLE IF NOT EXISTS transitions (
  job_id TEXT NOT NULL, from_status TEXT, to_status TEXT NOT NULL, actor TEXT NOT NULL,
  execution INTEGER, lease_version INTEGER, t REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS deliveries (
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, worker TEXT NOT NULL, message_id TEXT NOT NULL,
  receipt TEXT NOT NULL, broker_receive_count INTEGER NOT NULL, received_at REAL NOT NULL,
  execution INTEGER, outcome TEXT, outcome_at REAL
);
CREATE TABLE IF NOT EXISTS writes (
  job_id TEXT NOT NULL, kind TEXT NOT NULL, actor TEXT NOT NULL, execution INTEGER, accepted INTEGER NOT NULL,
  t REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS dead_letters (
  message_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, source_receive_count INTEGER, status_at_reconcile TEXT,
  last_error TEXT, deliveries INTEGER, executions INTEGER, history TEXT, t REAL NOT NULL
);
"""


def now() -> float:
    return time.monotonic()


def connect(path: str) -> sqlite3.Connection:
    """One connection per thread. Autocommit, with BEGIN IMMEDIATE where a read and a write must not interleave
    with another writer (several worker processes share this file)."""
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.executescript(SCHEMA)
    return conn


class _Tx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, *_):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")


def _transition(conn, job_id, from_status, to_status, actor, execution=None, version=None) -> None:
    conn.execute(
        "INSERT INTO transitions VALUES (?, ?, ?, ?, ?, ?, ?)",
        (job_id, from_status, to_status, actor, execution, version, now()),
    )


def _write(conn, job_id, kind, actor, execution, accepted) -> None:
    conn.execute("INSERT INTO writes VALUES (?, ?, ?, ?, ?, ?)", (job_id, kind, actor, execution, int(accepted), now()))


# ------------------------------------------------------------------------------------------------- the API side


def submit(
    conn, *, document_id: str, key: str | None, body_hash: str, steps_total: int, cap: int
) -> tuple[str, dict | None]:
    """Returns ("created", job), ("duplicate", job), ("conflict", job) or ("busy", None).
    A duplicate is answered before admission, so a retried submit is never refused for load."""
    with _Tx(conn):
        if key is not None:
            row = conn.execute("SELECT * FROM jobs WHERE idem_key = ?", (key,)).fetchone()
            if row is not None:
                return ("duplicate" if row["body_hash"] == body_hash else "conflict"), dict(row)
        active = conn.execute(f"SELECT COUNT(*) FROM jobs WHERE status IN {ACTIVE}").fetchone()[0]
        if active >= cap:
            return "busy", None
        job_id = uuid.uuid4().hex[:12]
        conn.execute(
            "INSERT INTO jobs (id, idem_key, body_hash, document_id, status, steps_total, created_at) "
            "VALUES (?, ?, ?, ?, 'queued', ?, ?)",
            (job_id, key, body_hash, document_id, steps_total, now()),
        )
        _transition(conn, job_id, None, "queued", "api")
    return "created", get(conn, job_id)


def mark_enqueue_failed(conn, job_id: str, error: str) -> bool:
    """queued -> failed (enqueue_failed), only if the job is still queued. Returns False when a worker has already
    taken it: the send failed or timed out, but the message reached the broker (addendum 2, D4)."""
    with _Tx(conn):
        cur = conn.execute(
            "UPDATE jobs SET status = 'failed', failure_kind = 'enqueue_failed', last_error = ?, "
            "finished_at = ? WHERE id = ? AND status = 'queued'",
            (error, now(), job_id),
        )
        if cur.rowcount != 1:
            return False
        _transition(conn, job_id, "queued", "failed", "api")
    return True


def request_cancel(conn, job_id: str) -> tuple[str, str] | None:
    """Returns (status before, status after), or None for an unknown job. A queued job is cancelled at once (its
    message stays in the queue; the worker that receives it acknowledges it without executing); a running one is
    asked to stop before its next model call; a finished one is left as it is."""
    with _Tx(conn):
        row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        before = after = row["status"]
        if before == "queued":
            after = "cancelled"
            conn.execute("UPDATE jobs SET status = 'cancelled', finished_at = ? WHERE id = ?", (now(), job_id))
        elif before == "running":
            after = "cancel_requested"
            conn.execute("UPDATE jobs SET status = 'cancel_requested' WHERE id = ?", (job_id,))
        if after != before:
            _transition(conn, job_id, before, after, "api")
    return before, after


# ---------------------------------------------------------------------------------------------- the worker side


def record_delivery(conn, job_id, worker, message: dict) -> int:
    cur = conn.execute(
        "INSERT INTO deliveries (job_id, worker, message_id, receipt, broker_receive_count, "
        "received_at) VALUES (?, ?, ?, ?, ?, ?)",
        (job_id, worker, message["message_id"], message["receipt"], message["receive_count"], now()),
    )
    return cur.lastrowid


def delivery_outcome(conn, delivery_id: int, outcome: str, execution: int | None = None) -> None:
    conn.execute(
        "UPDATE deliveries SET outcome = ?, outcome_at = ?, execution = COALESCE(?, execution) WHERE id = ?",
        (outcome, now(), execution, delivery_id),
    )


def claim(conn, job_id: str, worker: str, *, conditional: bool) -> tuple[int, int] | None:
    """Start an execution: attempts + 1, lease_version + 1, status running, step rows of earlier executions
    cleared (a redelivered job starts again from extract). Returns (execution, lease_version).
    conditional (the idempotent consumer): only from queued or running. Naive: from any status."""
    with _Tx(conn):
        row = conn.execute("SELECT status, attempts, lease_version FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None or (conditional and row["status"] not in ("queued", "running")):
            return None
        execution, version = row["attempts"] + 1, row["lease_version"] + 1
        conn.execute(
            "UPDATE jobs SET status = 'running', attempts = ?, lease_version = ?, owner = ?, "
            "current_step = NULL, started_at = COALESCE(started_at, ?) WHERE id = ?",
            (execution, version, worker, now(), job_id),
        )
        conn.execute("DELETE FROM steps WHERE job_id = ?", (job_id,))
        _transition(conn, job_id, row["status"], "running", worker, execution, version)
    return execution, version


def lease_state(conn, job_id: str) -> dict:
    row = conn.execute("SELECT status, lease_version FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row)


def _guard(conditional: bool, version: int | None) -> tuple[str, tuple]:
    if conditional:
        return " AND lease_version = ? AND status IN ('running', 'cancel_requested')", (version,)
    return "", ()


def set_current(conn, job_id, step, *, version=None, conditional=True) -> None:
    g, a = _guard(conditional, version)
    conn.execute(f"UPDATE jobs SET current_step = ? WHERE id = ?{g}", (step, job_id, *a))


def record_step(conn, job_id, step, output, *, version=None, conditional=True) -> bool:
    with _Tx(conn):
        g, a = _guard(conditional, version)
        if conn.execute(f"SELECT 1 FROM jobs WHERE id = ?{g}", (job_id, *a)).fetchone() is None:
            return False
        conn.execute(
            "INSERT OR REPLACE INTO steps (job_id, step, output, finished_at) VALUES (?, ?, ?, ?)",
            (job_id, step, json.dumps(output), now()),
        )
    return True


def _finish(conn, job_id, to_status, actor, execution, version, conditional, kind, sets: str, args: tuple) -> bool:
    """One guarded transition, recorded in transitions and writes in the same transaction."""
    return (
        _finish_to(conn, job_id, lambda _: to_status, actor, execution, version, conditional, kind, sets, args)
        is not None
    )


def _finish_to(
    conn, job_id, target, actor, execution, version, conditional, kind, sets: str, args: tuple
) -> str | None:
    """As _finish, with the target status chosen from the current one inside the same transaction. Returns the status
    written, or None if the guarded write changed no row."""
    with _Tx(conn):
        row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        to_status = target(row["status"])
        g, a = _guard(conditional, version)
        cur = conn.execute(
            f"UPDATE jobs SET status = ?, current_step = NULL, {sets} WHERE id = ?{g}", (to_status, *args, job_id, *a)
        )
        accepted = cur.rowcount == 1
        if accepted:
            _transition(conn, job_id, row["status"], to_status, actor, execution, version)
        _write(conn, job_id, kind, actor, execution, accepted)
    return to_status if accepted else None


def complete(conn, job_id, result, *, actor, execution, version, conditional=True) -> bool:
    return _finish(
        conn,
        job_id,
        "succeeded",
        actor,
        execution,
        version,
        conditional,
        "complete",
        "result = ?, result_execution = ?, finished_at = ?",
        (json.dumps(result), execution, now()),
    )


def fail_permanent(conn, job_id, error, *, actor, execution, version, conditional=True) -> bool:
    return _finish(
        conn,
        job_id,
        "failed",
        actor,
        execution,
        version,
        conditional,
        "fail_permanent",
        "failure_kind = 'permanent', last_error = ?, last_error_kind = 'permanent', finished_at = ?",
        (error, now()),
    )


def requeue(conn, job_id, error, error_kind, *, actor, execution, version, conditional=True) -> str | None:
    """running -> queued, waiting for the message to come back. last_error is kept on the job. A job whose cancel was
    requested during the failed call goes to cancelled instead, so the failure doesn't undo the cancel (addendum 2,
    D2). Returns the status written ("queued" or "cancelled"), or None if the guarded write changed no row."""
    t = now()
    return _finish_to(
        conn,
        job_id,
        lambda status: "cancelled" if status == "cancel_requested" else "queued",
        actor,
        execution,
        version,
        conditional,
        f"requeue_{error_kind}",
        "last_error = ?, last_error_kind = ?, finished_at = CASE WHEN status = 'cancel_requested' THEN ? END",
        (error, error_kind, t),
    )


def cancel_running(conn, job_id, *, actor, execution, version) -> bool:
    return _finish(conn, job_id, "cancelled", actor, execution, version, True, "cancel", "finished_at = ?", (now(),))


def finish_cancel(conn, job_id, *, actor) -> bool:
    """cancel_requested -> cancelled, for a job whose owner can no longer do it: its message came back to another
    worker (the owner died, or paused until its lease expired). lease_version + 1, so a paused owner that resumes
    finds the job no longer its own (addendum 2, D1)."""
    with _Tx(conn):
        row = conn.execute("SELECT lease_version FROM jobs WHERE id = ?", (job_id,)).fetchone()
        cur = conn.execute(
            "UPDATE jobs SET status = 'cancelled', current_step = NULL, finished_at = ?, "
            "lease_version = lease_version + 1 WHERE id = ? AND status = 'cancel_requested'",
            (now(), job_id),
        )
        if cur.rowcount != 1:
            return False
        _transition(conn, job_id, "cancel_requested", "cancelled", actor, None, row["lease_version"] + 1)
    return True


# ------------------------------------------------------------------------------------------- the reconciler side


def reconcile_dead_letter(conn, message_id: str, job_id: str, source_receive_count: int | None) -> str:
    """Record a dead-lettered message on its job. Returns "duplicate" (this message was reconciled before),
    "failed" (the job was not terminal and is now failed / dead_lettered) or "left_terminal"."""
    with _Tx(conn):
        if conn.execute("SELECT 1 FROM dead_letters WHERE message_id = ?", (message_id,)).fetchone():
            return "duplicate"
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return "unknown_job"
        history = [
            dict(r)
            for r in conn.execute(
                "SELECT worker, broker_receive_count, execution, outcome FROM deliveries WHERE job_id = ? ORDER BY id",
                (job_id,),
            )
        ]
        conn.execute(
            "INSERT INTO dead_letters VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                message_id,
                job_id,
                source_receive_count,
                row["status"],
                row["last_error"],
                len(history),
                row["attempts"],
                json.dumps(history),
                now(),
            ),
        )
        if row["status"] in TERMINAL:
            return "left_terminal"
        conn.execute(
            "UPDATE jobs SET status = 'failed', failure_kind = 'dead_lettered', current_step = NULL, "
            "lease_version = lease_version + 1, finished_at = ? WHERE id = ?",
            (now(), job_id),
        )
        _transition(conn, job_id, row["status"], "failed", "reconciler", None, row["lease_version"] + 1)
        _write(conn, job_id, "dead_lettered", "reconciler", None, True)
    return "failed"


# --------------------------------------------------------------------------------------------------- reading


def get(conn, job_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        return None
    job = dict(row)
    job["steps"] = {
        r["step"]: json.loads(r["output"])
        for r in conn.execute("SELECT step, output FROM steps WHERE job_id = ? ORDER BY finished_at", (job_id,))
    }
    job["result"] = json.loads(job["result"]) if job["result"] else None
    job["deliveries"] = conn.execute("SELECT COUNT(*) FROM deliveries WHERE job_id = ?", (job_id,)).fetchone()[0]
    return job


def view(job: dict) -> dict:
    """What GET /jobs/{id} returns. Deliveries and executions are separate counters."""
    body = {
        "job_id": job["id"],
        "status": job["status"],
        "document_id": job["document_id"],
        "progress": {
            "steps_done": len(job["steps"]),
            "steps_total": job["steps_total"],
            "current_step": job["current_step"],
        },
        "deliveries": job["deliveries"],
        "attempts": job["attempts"],
        "lease_version": job["lease_version"],
        "last_error": job["last_error"],
        "last_error_kind": job["last_error_kind"],
    }
    if job["status"] == "succeeded":
        body["result"], body["result_execution"] = job["result"], job["result_execution"]
    if job["status"] == "failed":
        body["failure_kind"] = job["failure_kind"]
    if job["status"] in ("failed", "cancelled"):
        body["partial"] = job["steps"]
    return body
