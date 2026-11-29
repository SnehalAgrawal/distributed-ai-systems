"""Run the article's "Idempotent Consumers" snippet (article_snippet.py) against a stand-in pipeline: the four cases
the article describes. Output: results/article-snippet.txt.

    python run_article_snippet.py
"""

import platform
import sqlite3

import article_snippet as s
from common import DEMO

db = sqlite3.connect(":memory:")
db.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY, status TEXT, lease_version INTEGER DEFAULT 0, result TEXT)")
calls: list[str] = []
acks: list[str] = []


def new_job(job_id: str) -> None:
    db.execute("INSERT INTO jobs (id, status) VALUES (?, 'queued')", (job_id,))
    db.commit()
    calls.clear()
    acks.clear()


def pipeline(tag: str, interleave=None, n: int = 3):
    """n model calls; still_mine is checked before each. interleave = (after call i, do this)."""

    def run(check):
        for i in range(n):
            check()
            calls.append(tag)
            if interleave and i == interleave[0]:
                interleave[1]()
        return f"result-{tag}"

    return run


def row(job_id: str):
    return db.execute("SELECT status, lease_version, result FROM jobs WHERE id = ?", (job_id,)).fetchone()


lines = [f"Python {platform.python_version()}, SQLite {sqlite3.sqlite_version}", ""]
new_job("j1")
out = s.handle(db, "j1", pipeline("A"), lambda: acks.append("A"))
lines.append(f"1. first delivery: {out}; calls {len(calls)}; acks {acks}; job {row('j1')}")
calls.clear()
acks.clear()
out = s.handle(db, "j1", pipeline("B"), lambda: acks.append("B"))
lines.append(f"2. redelivery after success: {out}; calls {len(calls)}; acks {acks}; job {row('j1')}")
new_job("j2")
out = s.handle(db, "j2", pipeline("C", interleave=(1, lambda: s.claim(db, "j2"))), lambda: acks.append("C"))
lines.append(f"3. claimed by another during call 2 of 3: {out}; calls {len(calls)}; acks {acks}; job {row('j2')}")
new_job("j3")
out = s.handle(db, "j3", pipeline("E", interleave=(2, lambda: s.claim(db, "j3"))), lambda: acks.append("E"))
lines.append(f"4. claimed by another during the last call: {out}; calls {len(calls)}; acks {acks}; job {row('j3')}")
text = "\n".join(lines) + "\n"
(DEMO / "results" / "article-snippet.txt").write_text(text)
print(text, end="")
