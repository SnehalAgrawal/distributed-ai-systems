"""SQLite access shared by the services: one short-lived connection per use, so request threads never share one.

isolation_level=None means no implicit transactions: a service that needs one says BEGIN IMMEDIATE itself.
"""

import sqlite3
from contextlib import contextmanager


@contextmanager
def connect(path):
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        yield db
    finally:
        db.close()


@contextmanager
def transaction(path):
    """BEGIN IMMEDIATE ... COMMIT, or ROLLBACK if the block raises."""
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")
