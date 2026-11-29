"""Stand-in services: a scripted model, billing (the system of record for money) and comms.

One OS process serves three ports. Each service has its own SQLite file and commits its own
transactions. Nothing here runs inference or moves money.

    python standins.py --dir runs/<t>/<scenario>
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from common import CASE, CONFIG, port

HOLD_LIMIT_S = 60.0


class Store:
    """One SQLite file, one lock: every request is one transaction."""

    def __init__(self, path: Path, schema: str):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.db.executescript(schema)

    def rows(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args)]


class Service:
    name = "service"

    def __init__(self, directory: Path):
        self.directory = directory

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        raise NotImplementedError


class Model(Service):
    """Scripted text with the call number in it, so a repeated call is visible in the output."""

    name = "model"

    def __init__(self, directory: Path):
        super().__init__(directory)
        self.store = Store(
            directory / "model.db",
            "CREATE TABLE calls (n INTEGER PRIMARY KEY, task TEXT, case_id TEXT, chunk INTEGER, outcome TEXT, t REAL);",
        )
        self.script: dict[str, list[str]] = {}
        self.hold_at_call: int | None = None
        self.held = threading.Event()
        self.release = threading.Event()

    def text(self, task: str, n: int, body: dict) -> str:
        if task == "summary":
            return (
                f"Case summary (model call {n}, prompt {body.get('prompt_version')}): org-birch was charged twice"
                " for INV-1203 ($300.00) on 2026-11-02, as CH-7201 and CH-7202. Refund CH-7202."
            )
        if task == "summary_without_amount":
            return f"Case summary (model call {n}): org-birch was charged twice for INV-1203. Refund CH-7202."
        if task == "confirmation":
            return f"Confirmation draft (model call {n}): your refund of $300.00 for CH-7202 has settled."
        if task == "chunk":
            return f"notes for chunk {body.get('chunk')} (model call {n})"
        if task == "extract":
            return f"payments: CH-7201, CH-7202 (model call {n})"
        return f"{task} (model call {n})"

    def handle(self, method, path, body):
        if method == "POST" and path == "/generate":
            task = body.get("task", "")
            outcome = "ok"
            queue = self.script.get(task)
            if queue:
                outcome = queue.pop(0)
            with self.store.lock:
                cur = self.store.db.execute(
                    "INSERT INTO calls (task, case_id, chunk, outcome, t) VALUES (?, ?, ?, ?, ?)",
                    (task, body.get("case_id"), body.get("chunk"), outcome, time.time()),
                )
                n = cur.lastrowid
            if self.hold_at_call is not None and n == self.hold_at_call:
                self.held.set()
                self.release.wait(HOLD_LIMIT_S)
            time.sleep(CONFIG["model"]["chunk_latency_s" if task == "chunk" else "latency_s"])
            if outcome == "503":
                return 503, {"error": "overloaded", "call": n}
            if outcome == "invalid":
                task = "summary_without_amount"
            return 200, {"text": self.text(task, n, body), "call": n}
        if method == "POST" and path == "/admin/config":
            self.script = {k: list(v) for k, v in body.get("script", {}).items()}
            self.hold_at_call = body.get("hold_at_call")
            return 200, {}
        if method == "POST" and path == "/admin/release":
            self.release.set()
            return 200, {}
        if method == "GET" and path == "/admin/state":
            return 200, {"calls": self.store.rows("SELECT * FROM calls ORDER BY n"), "held": self.held.is_set()}
        return 404, {"error": "not found"}


class Billing(Service):
    """The system of record for money. A key is stored with the refund in the same transaction."""

    name = "billing"

    def __init__(self, directory: Path):
        super().__init__(directory)
        self.store = Store(
            directory / "billing.db",
            "CREATE TABLE charges (id TEXT PRIMARY KEY, invoice TEXT, customer TEXT, amount_cents INTEGER,"
            " status TEXT);"
            "CREATE TABLE refunds (id INTEGER PRIMARY KEY, case_id TEXT, charge_id TEXT, amount_cents INTEGER,"
            " key TEXT, t REAL);"
            "CREATE UNIQUE INDEX refunds_key ON refunds (key) WHERE key IS NOT NULL;"
            "CREATE TABLE calls (n INTEGER PRIMARY KEY, endpoint TEXT, body TEXT, outcome TEXT, t REAL);",
        )
        with self.store.lock:
            for c in CASE["charges"]:
                self.store.db.execute(
                    "INSERT INTO charges VALUES (?, ?, ?, ?, ?)",
                    (c["id"], c["invoice"], c["customer"], c["amount_cents"], c["status"]),
                )
        self.enforce_keys = True
        self.hold_next = 0
        self.held = threading.Event()
        self.release = threading.Event()

    def log(self, endpoint: str, body: dict, outcome: str) -> None:
        self.store.db.execute(
            "INSERT INTO calls (endpoint, body, outcome, t) VALUES (?, ?, ?, ?)",
            (endpoint, json.dumps(body, sort_keys=True), outcome, time.time()),
        )

    def refund(self, body: dict) -> tuple[int, dict]:
        key = body.get("key") if self.enforce_keys else None
        with self.store.lock:
            db = self.store.db
            db.execute("BEGIN IMMEDIATE")
            try:
                if key is not None:
                    row = db.execute("SELECT * FROM refunds WHERE key = ?", (key,)).fetchone()
                    if row is not None:
                        same = row["charge_id"] == body["charge_id"] and row["amount_cents"] == body["amount_cents"]
                        self.log("/refunds", body, "repeat" if same else "key_conflict")
                        db.execute("COMMIT")
                        if not same:
                            return 409, {"error": "key used with a different request"}
                        return 200, {"refund_id": row["id"], "repeat": True}
                cur = db.execute(
                    "INSERT INTO refunds (case_id, charge_id, amount_cents, key, t) VALUES (?, ?, ?, ?, ?)",
                    (body["case_id"], body["charge_id"], body["amount_cents"], key, time.time()),
                )
                refund_id = cur.lastrowid
                self.log("/refunds", body, "created")
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        if self.hold_next > 0:
            # The refund is committed. Hold the reply, so the caller can die before it learns that.
            self.hold_next -= 1
            self.held.set()
            self.release.wait(HOLD_LIMIT_S)
        return 200, {"refund_id": refund_id, "repeat": False}

    def handle(self, method, path, body):
        if method == "POST" and path == "/refunds":
            return self.refund(body)
        if method == "GET" and path.startswith("/charges/"):
            charge_id = path.rsplit("/", 1)[1]
            rows = self.store.rows("SELECT * FROM charges WHERE id = ?", (charge_id,))
            with self.store.lock:
                self.log(path, {}, "ok" if rows else "not_found")
            return (200, rows[0]) if rows else (404, {"error": "no such charge"})
        if method == "POST" and path == "/admin/config":
            self.enforce_keys = bool(body.get("enforce_keys", True))
            self.hold_next = int(body.get("hold_next", 0))
            return 200, {}
        if method == "POST" and path == "/admin/release":
            self.release.set()
            return 200, {}
        if method == "GET" and path == "/admin/state":
            return 200, {
                "refunds": self.store.rows("SELECT * FROM refunds ORDER BY id"),
                "calls": self.store.rows("SELECT * FROM calls ORDER BY n"),
                "held": self.held.is_set(),
            }
        return 404, {"error": "not found"}


class Comms(Service):
    """Messages to finance and to the customer. A repeated key is answered with the first message."""

    name = "comms"

    def __init__(self, directory: Path):
        super().__init__(directory)
        self.store = Store(
            directory / "comms.db",
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, case_id TEXT, kind TEXT, recipient TEXT,"
            " key TEXT UNIQUE, body TEXT, t REAL);"
            "CREATE TABLE calls (n INTEGER PRIMARY KEY, kind TEXT, key TEXT, outcome TEXT, t REAL);",
        )

    def handle(self, method, path, body):
        if method == "POST" and path == "/messages":
            with self.store.lock:
                db = self.store.db
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT id FROM messages WHERE key = ?", (body["key"],)).fetchone()
                if row is None:
                    cur = db.execute(
                        "INSERT INTO messages (case_id, kind, recipient, key, body, t) VALUES (?, ?, ?, ?, ?, ?)",
                        (body["case_id"], body["kind"], body["to"], body["key"], body.get("body", ""), time.time()),
                    )
                    message_id, outcome = cur.lastrowid, "created"
                else:
                    message_id, outcome = row["id"], "repeat"
                db.execute(
                    "INSERT INTO calls (kind, key, outcome, t) VALUES (?, ?, ?, ?)",
                    (body["kind"], body["key"], outcome, time.time()),
                )
                db.execute("COMMIT")
            return 200, {"message_id": message_id, "repeat": outcome == "repeat"}
        if method == "GET" and path == "/admin/state":
            return 200, {
                "messages": self.store.rows("SELECT * FROM messages ORDER BY id"),
                "calls": self.store.rows("SELECT * FROM calls ORDER BY n"),
            }
        return 404, {"error": "not found"}


def make_handler(service: Service):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *args):  # quiet: the stores are the record
            pass

        def _do(self, method: str):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            if method == "GET" and self.path == "/health":
                status, payload = 200, {"service": service.name}
            else:
                status, payload = service.handle(method, self.path, body)
            data = json.dumps(payload).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the caller died while we held the reply (W4, W5): expected

        def do_GET(self):
            self._do("GET")

        def do_POST(self):
            self._do("POST")

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", required=True)
    args = parser.parse_args()
    directory = Path(args.dir)
    directory.mkdir(parents=True, exist_ok=True)
    servers = []
    for service in (Model(directory), Billing(directory), Comms(directory)):
        server = ThreadingHTTPServer(("127.0.0.1", port(service.name)), make_handler(service))
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
    print("standins ready", flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
