"""The "Idempotent Consumers" snippet from Article #46, verbatim (PROTOCOL-ADDENDUM-2.md). Run it with
run_article_snippet.py; it is not used by the demo, whose worker is worker.py."""

import sqlite3


class Superseded(Exception):
    pass


def claim(db: sqlite3.Connection, job_id: str) -> int | None:
    """Start an execution unless the job has finished. Returns this execution's lease version."""
    row = db.execute(
        "UPDATE jobs SET status = 'running', lease_version = lease_version + 1 "
        "WHERE id = ? AND status IN ('queued', 'running') RETURNING lease_version",
        (job_id,),
    ).fetchone()
    db.commit()
    return row[0] if row else None


def still_mine(db: sqlite3.Connection, job_id: str, version: int) -> bool:
    """Asked before every model call."""
    row = db.execute("SELECT lease_version, status FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return tuple(row) == (version, "running")


def complete(db: sqlite3.Connection, job_id: str, version: int, result: str) -> bool:
    """Store the result only if no later claim has happened. The write is the check."""
    cur = db.execute(
        "UPDATE jobs SET status = 'succeeded', result = ? "
        "WHERE id = ? AND lease_version = ? AND status = 'running'",
        (result, job_id, version),
    )
    db.commit()
    return cur.rowcount == 1


def handle(db: sqlite3.Connection, job_id: str, run_pipeline, acknowledge) -> str:
    """Process one delivery of a job. run_pipeline(check) calls check() before every model call."""
    version = claim(db, job_id)
    if version is None:
        acknowledge()  # already finished: no model call
        return "already_done"

    def check():
        if not still_mine(db, job_id, version):
            raise Superseded

    try:
        result = run_pipeline(check)
    except Superseded:
        return "superseded"  # another execution owns the job now; don't acknowledge
    if not complete(db, job_id, version, result):
        return "write_refused"  # a later claim happened during the last call
    acknowledge()  # only after the result is stored
    return "executed"
