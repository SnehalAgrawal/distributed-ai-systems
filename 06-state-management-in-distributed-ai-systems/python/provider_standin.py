"""The provider stand-in: a provider-side conversation store, in its own process with provider.db.

    python provider_standin.py <dir> <port>

Its rules are its own, chosen to match OpenAI's documented Conversations API (read 2026-11-29):
deleting a conversation leaves its items ("Delete a conversation. Items in the conversation will
not be deleted."), and items have their own list and delete endpoints. It is not that API.

POST /admin/faults {"drop_next_add": 1}: the next item add commits, then the connection is closed
without a reply (E10).
"""

import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import connect  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS items (n INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT, turn_seq INTEGER,
    content TEXT);
"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    path_db = None
    faults = {"drop_next_add": 0}
    lock = threading.Lock()

    def log_message(self, *args):  # no request log: bodies never reach a log
        pass

    def _send(self, status, obj):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _parts(self):
        return [p for p in urlparse(self.path).path.split("/") if p]

    def do_GET(self):
        p = self._parts()
        db = connect(self.path_db)
        try:
            if p == ["health"]:
                return self._send(200, {"ok": True})
            if len(p) >= 2 and p[0] == "conversations":
                if not db.execute("SELECT 1 FROM conversations WHERE id = ?", (p[1],)).fetchone():
                    return self._send(404, {"error": "conversation_not_found"})
                if len(p) == 2:
                    return self._send(200, {"id": p[1]})
                if len(p) == 3 and p[2] == "items":
                    rows = db.execute(
                        "SELECT n, turn_seq, content FROM items WHERE conversation_id = ? ORDER BY n", (p[1],)
                    ).fetchall()
                    return self._send(
                        200, {"data": [{"id": f"item_{n}", "turn_seq": s, "content": c} for n, s, c in rows]}
                    )
            return self._send(404, {"error": "not_found"})
        finally:
            db.close()

    def do_POST(self):
        p = self._parts()
        b = self._body()
        if p == ["admin", "faults"]:
            with self.lock:
                self.faults.update(b)
            return self._send(200, dict(self.faults))
        db = connect(self.path_db)
        try:
            if p == ["conversations"]:
                db.execute("BEGIN IMMEDIATE")
                db.execute("INSERT INTO conversations VALUES (?)", (b["id"],))
                for item in b.get("items", []):
                    db.execute(
                        "INSERT INTO items (conversation_id, turn_seq, content) VALUES (?, ?, ?)",
                        (b["id"], item["turn_seq"], item["content"]),
                    )
                db.execute("COMMIT")
                return self._send(201, {"id": b["id"]})
            if len(p) == 3 and p[0] == "conversations" and p[2] == "items":
                if not db.execute("SELECT 1 FROM conversations WHERE id = ?", (p[1],)).fetchone():
                    return self._send(404, {"error": "conversation_not_found"})
                n = db.execute(
                    "INSERT INTO items (conversation_id, turn_seq, content) VALUES (?, ?, ?)",
                    (p[1], b["turn_seq"], b["content"]),
                ).lastrowid
                with self.lock:
                    drop = self.faults["drop_next_add"] > 0
                    if drop:
                        self.faults["drop_next_add"] -= 1
                if drop:  # committed above (autocommit); now lose the reply
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return None
                return self._send(201, {"id": f"item_{n}"})
            return self._send(404, {"error": "not_found"})
        finally:
            db.close()

    def do_DELETE(self):
        p = self._parts()
        db = connect(self.path_db)
        try:
            if len(p) == 2 and p[0] == "conversations":
                n = db.execute("DELETE FROM conversations WHERE id = ?", (p[1],)).rowcount  # items stay
                return self._send(200 if n else 404, {"id": p[1], "deleted": bool(n)})
            if len(p) == 4 and p[0] == "conversations" and p[2] == "items":
                n = db.execute(
                    "DELETE FROM items WHERE conversation_id = ? AND n = ?", (p[1], int(p[3].removeprefix("item_")))
                ).rowcount
                return self._send(200 if n else 404, {"id": p[1]})
            return self._send(404, {"error": "not_found"})
        finally:
            db.close()


def main():
    sdir, port = Path(sys.argv[1]), int(sys.argv[2])
    Handler.path_db = sdir / "provider.db"
    db = connect(Handler.path_db)
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript(SCHEMA)
    db.close()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print("ready", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
