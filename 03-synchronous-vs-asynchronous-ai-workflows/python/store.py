"""The job record: SQLite tables for jobs and completed steps. The job row is the source of truth that polling reads.

Status: queued -> running -> succeeded | failed | cancelled, with cancel_requested between running and cancelled.
Times in the database are time.time() (wall clock), written by whichever process changes the row.
"""

import json
import sqlite3
import time
import uuid

TERMINAL = {"succeeded", "failed", "cancelled"}
ACTIVE = ("queued", "running", "cancel_requested")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  idem_key TEXT UNIQUE,          -- NULL when the client sent no key; a key can create one job only
  body_hash TEXT NOT NULL,
  document_id TEXT NOT NULL,
  executor TEXT NOT NULL,
  status TEXT NOT NULL,
  steps_total INTEGER NOT NULL,
  current_step TEXT,
  created_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL,
  result TEXT,
  error TEXT,
  failed_step TEXT
);
CREATE TABLE IF NOT EXISTS steps (
  job_id TEXT NOT NULL,
  step TEXT NOT NULL,
  output TEXT NOT NULL,
  finished_at REAL NOT NULL,
  PRIMARY KEY (job_id, step)
);
"""


def connect(path: str) -> sqlite3.Connection:
    """One connection per thread. Autocommit, with explicit BEGIN IMMEDIATE where a read and a write must not
    interleave with another writer."""
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.executescript(SCHEMA)
    return conn


def submit(conn, *, document_id: str, key: str | None, body_hash: str, steps_total: int, cap: int,
           executor: str) -> tuple[str, dict | None]:
    """Returns ("created", job), ("duplicate", job), ("conflict", job) or ("busy", None).
    A duplicate is answered before admission, so a retried submit is never refused for load."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        if key is not None:
            row = conn.execute("SELECT * FROM jobs WHERE idem_key = ?", (key,)).fetchone()
            if row is not None:
                conn.execute("COMMIT")
                return ("duplicate" if row["body_hash"] == body_hash else "conflict"), dict(row)
        active = conn.execute(f"SELECT COUNT(*) FROM jobs WHERE status IN {ACTIVE}").fetchone()[0]
        if active >= cap:
            conn.execute("COMMIT")
            return "busy", None
        job_id = uuid.uuid4().hex[:12]
        conn.execute("INSERT INTO jobs (id, idem_key, body_hash, document_id, executor, status, steps_total, "
                     "created_at) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)",
                     (job_id, key, body_hash, document_id, executor, steps_total, time.time()))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return "created", get(conn, job_id)


def claim(conn) -> dict | None:
    """The oldest queued job becomes running. BEGIN IMMEDIATE makes the read and the write one step, so two
    worker threads can't claim the same job."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT id FROM jobs WHERE status = 'queued' ORDER BY created_at LIMIT 1").fetchone()
        if row is not None:
            conn.execute("UPDATE jobs SET status = 'running', started_at = ? WHERE id = ?", (time.time(), row["id"]))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return get(conn, row["id"]) if row is not None else None


def mark_running(conn, job_id: str) -> bool:
    """Queued -> running. False if the job was no longer queued (for example, cancelled in the meantime)."""
    cur = conn.execute("UPDATE jobs SET status = 'running', started_at = ? WHERE id = ? AND status = 'queued'",
                       (time.time(), job_id))
    return cur.rowcount == 1


def set_current(conn, job_id: str, step: str) -> None:
    conn.execute("UPDATE jobs SET current_step = ? WHERE id = ?", (step, job_id))


def record_step(conn, job_id: str, step: str, output: dict) -> None:
    conn.execute("INSERT OR REPLACE INTO steps (job_id, step, output, finished_at) VALUES (?, ?, ?, ?)",
                 (job_id, step, json.dumps(output), time.time()))


def finish(conn, job_id: str, status: str, *, result=None, error=None, failed_step=None) -> bool:
    """Record the outcome, but only while the job is still active: a finished or cancelled job is never
    overwritten. Returns whether the row changed."""
    cur = conn.execute(f"UPDATE jobs SET status = ?, result = ?, error = ?, failed_step = ?, current_step = NULL, "
                       f"finished_at = ? WHERE id = ? AND status IN {ACTIVE}",
                       (status, json.dumps(result) if result is not None else None, error, failed_step, time.time(),
                        job_id))
    return cur.rowcount == 1


def stop_reason(conn, job_id: str, max_runtime_s: float) -> str | None:
    """Asked at every step boundary: has the user asked to cancel, or has the job run past its deadline?"""
    row = conn.execute("SELECT status, started_at FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row["status"] in ("cancel_requested", "cancelled"):
        return "cancelled"
    if row["started_at"] is not None and time.time() - row["started_at"] > max_runtime_s:
        return "deadline_exceeded"
    return None


def request_cancel(conn, job_id: str) -> tuple[str, str] | None:
    """Returns (status before, status after), or None for an unknown job. A queued job is cancelled at once; a
    running one is asked to stop at its next step boundary; a finished one is left as it is."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return None
        before = row["status"]
        after = before
        if before == "queued":
            after = "cancelled"
            conn.execute("UPDATE jobs SET status = 'cancelled', finished_at = ? WHERE id = ?", (time.time(), job_id))
        elif before == "running":
            after = "cancel_requested"
            conn.execute("UPDATE jobs SET status = 'cancel_requested' WHERE id = ?", (job_id,))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return before, after


def get(conn, job_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        return None
    job = dict(row)
    job["steps"] = {r["step"]: json.loads(r["output"]) for r in
                    conn.execute("SELECT step, output FROM steps WHERE job_id = ? ORDER BY finished_at", (job_id,))}
    job["result"] = json.loads(job["result"]) if job["result"] else None
    return job


def view(job: dict) -> dict:
    """What GET /jobs/{id} returns. Progress is counted from the completed step rows, not from a counter."""
    body = {"job_id": job["id"], "status": job["status"], "document_id": job["document_id"],
            "progress": {"steps_done": len(job["steps"]), "steps_total": job["steps_total"],
                         "current_step": job["current_step"]}}
    if job["status"] == "succeeded":
        body["result"] = job["result"]
    if job["status"] == "failed":
        body["error"], body["failed_step"] = job["error"], job["failed_step"]
    if job["status"] in ("failed", "cancelled"):
        body["partial"] = job["steps"]
    return body
