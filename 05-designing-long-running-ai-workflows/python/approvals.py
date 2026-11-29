"""The application's approval API: it checks the reviewer, stores the approval, and only then signals.

The workflow engine accepts any well-formed signal from any client that can reach it. Deciding who
may approve which refund is this service's job (W9b).

    python approvals.py --dir runs/<t>/<scenario>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from temporalio.client import Client

from common import CASE, NAMESPACE, port, temporal_address
from standins import Store

REVIEWERS = {r["id"]: r for r in CASE["reviewers"]}
APPROVER_ROLES = {"finance", "finance_lead"}


class Approvals:
    def __init__(self, directory: Path):
        self.store = Store(
            directory / "approvals.db",
            "CREATE TABLE approvals (id TEXT PRIMARY KEY, case_id TEXT, reviewer TEXT, approved INTEGER,"
            " charge_id TEXT, amount_cents INTEGER, t REAL);"
            "CREATE TABLE calls (n INTEGER PRIMARY KEY, path TEXT, reviewer TEXT, outcome TEXT, t REAL);",
        )
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.client: Client | None = None

    def signal(self, case_id: str, decision: dict) -> None:
        async def send():
            if self.client is None:
                self.client = await Client.connect(temporal_address(), namespace=NAMESPACE)
            await self.client.get_workflow_handle(case_id).signal("finance_decided", decision)

        asyncio.run_coroutine_threadsafe(send(), self.loop).result(timeout=30)

    def log(self, path: str, reviewer: str | None, outcome: str) -> None:
        with self.store.lock:
            self.store.db.execute(
                "INSERT INTO calls (path, reviewer, outcome, t) VALUES (?, ?, ?, ?)",
                (path, reviewer, outcome, time.time()),
            )

    def decide(self, case_id: str, body: dict) -> tuple[int, dict]:
        path = f"/cases/{case_id}/decisions"
        reviewer = REVIEWERS.get(body.get("reviewer", ""))
        amount = int(body.get("amount_cents", 0))
        if reviewer is None or reviewer["role"] not in APPROVER_ROLES or amount > reviewer["refund_limit_cents"]:
            self.log(path, body.get("reviewer"), "not_authorized")
            return 403, {"error": "not_authorized"}
        with self.store.lock:
            n = self.store.db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] + 1
            approval_id = f"appr-{n}"
            self.store.db.execute(
                "INSERT INTO approvals VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    approval_id,
                    case_id,
                    reviewer["id"],
                    int(bool(body.get("approved"))),
                    body.get("charge_id"),
                    amount,
                    time.time(),
                ),
            )
        self.signal(
            case_id, {"approval_id": approval_id, "approved": bool(body.get("approved")), "reviewer": reviewer["id"]}
        )
        self.log(path, reviewer["id"], "signalled")
        return 200, {"approval_id": approval_id}

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        parts = path.strip("/").split("/")
        if method == "POST" and len(parts) == 3 and parts[0] == "cases" and parts[2] == "decisions":
            return self.decide(parts[1], body)
        if method == "GET" and len(parts) == 2 and parts[0] == "approvals":
            rows = self.store.rows("SELECT * FROM approvals WHERE id = ?", (parts[1],))
            self.log(path, None, "found" if rows else "not_found")
            return (200, rows[0]) if rows else (404, {"error": "no such approval"})
        if method == "GET" and path == "/admin/state":
            return 200, {
                "approvals": self.store.rows("SELECT * FROM approvals"),
                "calls": self.store.rows("SELECT * FROM calls ORDER BY n"),
            }
        return 404, {"error": "not found"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", required=True)
    args = parser.parse_args()
    directory = Path(args.dir)
    directory.mkdir(parents=True, exist_ok=True)
    service = Approvals(directory)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *a):
            pass

        def _do(self, method):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            status, payload = (
                (200, {"service": "approvals"}) if self.path == "/health" else service.handle(method, self.path, body)
            )
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._do("GET")

        def do_POST(self):
            self._do("POST")

    server = ThreadingHTTPServer(("127.0.0.1", port("approvals")), Handler)
    server.daemon_threads = True
    print("approvals ready", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
