"""The memory service: a separate process with its own memory.db, reached over loopback HTTP.

    python memory_service.py <dir> <port> [--unique] [--fencing]

--unique   one derivation per (conversation, turns, extractor): a second gets 409 already_derived (E4)
--fencing  PUT /notes/{conversation} rejects a token lower than the highest seen for it (E6)
"""

import json
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import connect  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS derivations (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT,
    from_seq INTEGER, to_seq INTEGER, extractor TEXT, author TEXT);
CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, conversation_id TEXT,
    from_seq INTEGER, to_seq INTEGER, extractor TEXT, author TEXT, derivation_id INTEGER, text TEXT);
CREATE TABLE IF NOT EXISTS fence (conversation_id TEXT PRIMARY KEY, max_token INTEGER);
"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    path_db = None
    fencing = False

    def log_message(self, *args):  # no request log: bodies never reach a log
        pass

    def _db(self):
        return connect(self.path_db)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _send(self, status, obj):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        db = self._db()
        try:
            if url.path == "/health":
                return self._send(200, {"ok": True})
            if url.path == "/derivations":
                n = db.execute(
                    "SELECT COUNT(*) FROM derivations WHERE conversation_id = ? AND from_seq = ?"
                    " AND to_seq = ? AND extractor = ?",
                    (q["conversation_id"], int(q["from"]), int(q["to"]), q["extractor"]),
                ).fetchone()[0]
                return self._send(200, {"count": n})
            if url.path.startswith("/notes/"):
                cid = url.path.split("/")[2]
                rows = db.execute(
                    "SELECT author, text FROM notes WHERE conversation_id = ? ORDER BY id", (cid,)
                ).fetchall()
                return self._send(200, {"notes": [t for _, t in rows], "authors": sorted({a for a, _ in rows})})
            return self._send(404, {"error": "not_found"})
        finally:
            db.close()

    def do_POST(self):
        if urlparse(self.path).path != "/derivations":
            return self._send(404, {"error": "not_found"})
        b = self._body()
        db = self._db()
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                did = db.execute(
                    "INSERT INTO derivations (conversation_id, from_seq, to_seq, extractor, author)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (b["conversation_id"], b["from_seq"], b["to_seq"], b["extractor"], b["author"]),
                ).lastrowid
            except sqlite3.IntegrityError:  # the unique index (--unique)
                db.execute("ROLLBACK")
                return self._send(409, {"result": "already_derived"})
            for text in b["notes"]:
                db.execute(
                    "INSERT INTO notes (user_id, conversation_id, from_seq, to_seq, extractor, author,"
                    " derivation_id, text) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        b["user_id"],
                        b["conversation_id"],
                        b["from_seq"],
                        b["to_seq"],
                        b["extractor"],
                        b["author"],
                        did,
                        text,
                    ),
                )
            db.execute("COMMIT")
            return self._send(201, {"result": "ok"})
        finally:
            db.close()

    def do_PUT(self):
        url = urlparse(self.path)
        if not url.path.startswith("/notes/"):
            return self._send(404, {"error": "not_found"})
        cid = url.path.split("/")[2]
        b = self._body()
        token = self.headers.get("X-Fencing-Token")
        db = self._db()
        try:
            db.execute("BEGIN IMMEDIATE")
            if self.fencing:
                row = db.execute("SELECT max_token FROM fence WHERE conversation_id = ?", (cid,)).fetchone()
                highest = row[0] if row else 0
                if token is None or int(token) < highest:
                    db.execute("ROLLBACK")
                    return self._send(409, {"result": "stale_token", "highest": highest})
                db.execute(
                    "INSERT INTO fence VALUES (?, ?) ON CONFLICT (conversation_id)"
                    " DO UPDATE SET max_token = excluded.max_token",
                    (cid, int(token)),
                )
            db.execute("DELETE FROM notes WHERE conversation_id = ?", (cid,))
            for text in b["notes"]:
                db.execute(
                    "INSERT INTO notes (user_id, conversation_id, from_seq, to_seq, extractor, author, text)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (b["user_id"], cid, b["from_seq"], b["to_seq"], b["extractor"], b["author"], text),
                )
            db.execute("COMMIT")
            return self._send(200, {"result": "ok"})
        finally:
            db.close()

    def do_DELETE(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path != "/notes" or not ({"user_id", "conversation_id"} & q.keys()):
            return self._send(404, {"error": "not_found"})
        db = self._db()
        try:
            column = "user_id" if "user_id" in q else "conversation_id"
            n = db.execute(f"DELETE FROM notes WHERE {column} = ?", (q[column],)).rowcount
            return self._send(200, {"deleted": n})
        finally:
            db.close()


def main():
    sdir, port = Path(sys.argv[1]), int(sys.argv[2])
    Handler.path_db = sdir / "memory.db"
    Handler.fencing = "--fencing" in sys.argv
    db = connect(Handler.path_db)
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript(SCHEMA)
    if "--unique" in sys.argv:
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS one_derivation"
            " ON derivations (conversation_id, from_seq, to_seq, extractor)"
        )
    db.close()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print("ready", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
