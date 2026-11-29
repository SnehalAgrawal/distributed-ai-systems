"""The broker: a deliberately simplified, SQS-like queue in its own process, with its own SQLite file. Not an SQS
emulator: PROTOCOL.md lists what it models, what it omits, and where it differs from SQS on purpose.

To the broker a message body is an opaque string. It knows nothing about jobs, their status, or whether work
succeeded. What it does:
- send stores a message (visible at once) and answers after the row is committed;
- receive hands the oldest visible message to one receiver with a new receipt, increments its receive count, and
  hides it for the visibility timeout. A message that has already been received max_receives times is moved to the
  dead-letter queue instead (on the receive attempt that finds it visible);
- visibility (a heartbeat, or a delay before a retry) sets the timeout counting from now, current receipt only;
- delete (the acknowledgement) removes the message, current receipt only.
The receipt issued by the latest receive is the only current one; an older one is refused (409), and a message
that is no longer in the queue gives 404. SQS behaves differently here (see PROTOCOL.md).

  POST /queues/{q}/send        {"body": str}                                     -> {"message_id"}
  POST /queues/{q}/receive     {"visibility_timeout_s": float?}                  -> {"message": {...} | null}
  POST /queues/{q}/visibility  {"message_id", "receipt", "visibility_timeout_s"} -> 200 | 404 | 409
  POST /queues/{q}/delete      {"message_id", "receipt"}                         -> 200 | 404 | 409
  GET  /queues/{q}/stats                                                         -> visible, in_flight, oldest_age_s

Times are time.monotonic(): one clock for every process on this machine (and the same clock the logs use).

    python broker.py --db PATH [--log PATH] [--max-receives N] [--visibility-timeout S] [--port N]
"""

import argparse
import pathlib
import sqlite3
import threading
import time
import uuid

from common import CONFIG, JsonHandler, JsonLog, Server

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  queue TEXT NOT NULL,
  body TEXT NOT NULL,
  sent_at REAL NOT NULL,
  visible_at REAL NOT NULL,      -- invisible while visible_at > now: that interval is the lease
  receive_count INTEGER NOT NULL DEFAULT 0,
  receipt TEXT,                  -- the receipt of the latest receive: the only current one
  source_receive_count INTEGER   -- set when the message was moved to a dead-letter queue
);
CREATE INDEX IF NOT EXISTS messages_by_queue ON messages (queue, visible_at, sent_at);
"""


class Broker:
    def __init__(
        self,
        db_path: str,
        log: JsonLog,
        *,
        visibility_timeout_s: float,
        max_receives: int,
        queue: str,
        dead_letter_queue: str,
    ):
        self.conn = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.lock = threading.Lock()  # one writer at a time; every operation is a short transaction
        self.log = log
        self.default_vt = visibility_timeout_s
        self.redrive = {queue: (dead_letter_queue, max_receives)} if max_receives > 0 else {}

    def _tx(self, fn):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                out = fn(time.monotonic())
                self.conn.execute("COMMIT")
                return out
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def send(self, queue: str, body: str) -> str:
        message_id = uuid.uuid4().hex[:12]

        def fn(now):
            self.conn.execute(
                "INSERT INTO messages (id, queue, body, sent_at, visible_at) VALUES (?, ?, ?, ?, ?)",
                (message_id, queue, body, now, now),
            )

        self._tx(fn)
        self.log.write(event="sent", queue=queue, message_id=message_id, body=body)
        return message_id

    def receive(self, queue: str, visibility_timeout_s: float | None = None) -> dict | None:
        vt = self.default_vt if visibility_timeout_s is None else visibility_timeout_s
        events = []

        def fn(now):
            while True:
                row = self.conn.execute(
                    "SELECT * FROM messages WHERE queue = ? AND visible_at <= ? ORDER BY sent_at, id LIMIT 1",
                    (queue, now),
                ).fetchone()
                if row is None:
                    return None
                dlq, max_receives = self.redrive.get(queue, (None, 0))
                if dlq is not None and row["receive_count"] >= max_receives:
                    self.conn.execute(
                        "UPDATE messages SET queue = ?, source_receive_count = receive_count, "
                        "receive_count = 0, receipt = NULL, visible_at = ? WHERE id = ?",
                        (dlq, now, row["id"]),
                    )
                    events.append(
                        {
                            "event": "dead_lettered",
                            "queue": queue,
                            "dead_letter_queue": dlq,
                            "message_id": row["id"],
                            "body": row["body"],
                            "receive_count": row["receive_count"],
                            "t": now,
                        }
                    )
                    continue
                receipt = uuid.uuid4().hex[:10]
                self.conn.execute(
                    "UPDATE messages SET receive_count = receive_count + 1, receipt = ?, visible_at = ? WHERE id = ?",
                    (receipt, now + vt, row["id"]),
                )
                message = {
                    "message_id": row["id"],
                    "body": row["body"],
                    "receipt": receipt,
                    "receive_count": row["receive_count"] + 1,
                    "source_receive_count": row["source_receive_count"],
                }
                events.append(
                    {
                        "event": "received",
                        "queue": queue,
                        "message_id": row["id"],
                        "body": row["body"],
                        "receipt": receipt,
                        "receive_count": row["receive_count"] + 1,
                        "visible_again_at": now + vt,
                        "t": now,
                    }
                )
                return message

        message = self._tx(fn)
        for e in events:
            self.log.write(**e)
        return message

    def _with_receipt(self, queue: str, message_id: str, receipt: str, action: str, apply, **fields):
        """Run apply(now) if receipt is the message's current one. Returns (status, error)."""
        result = {}

        def fn(now):
            row = self.conn.execute(
                "SELECT receipt FROM messages WHERE id = ? AND queue = ?", (message_id, queue)
            ).fetchone()
            if row is None:
                result.update(status=404, error="message_not_found")
            elif row["receipt"] != receipt:
                result.update(status=409, error="receipt_not_current")
            else:
                apply(now)
                result.update(status=200, error=None)
            result["t"] = now

        self._tx(fn)
        ok = result["status"] == 200
        self.log.write(
            event=action if ok else f"{action}_refused",
            queue=queue,
            message_id=message_id,
            receipt=receipt,
            error=result["error"],
            at=result["t"],
            **fields,
        )
        return result["status"], result["error"]

    def change_visibility(self, queue: str, message_id: str, receipt: str, timeout_s: float):
        return self._with_receipt(
            queue,
            message_id,
            receipt,
            "visibility",
            lambda now: self.conn.execute(
                "UPDATE messages SET visible_at = ? WHERE id = ?", (now + timeout_s, message_id)
            ),
            timeout_s=timeout_s,
        )

    def delete(self, queue: str, message_id: str, receipt: str):
        return self._with_receipt(
            queue,
            message_id,
            receipt,
            "deleted",
            lambda now: self.conn.execute("DELETE FROM messages WHERE id = ?", (message_id,)),
        )

    def stats(self, queue: str) -> dict:
        with self.lock:
            now = time.monotonic()
            visible = self.conn.execute(
                "SELECT COUNT(*) FROM messages WHERE queue = ? AND visible_at <= ?", (queue, now)
            ).fetchone()[0]
            total = self.conn.execute("SELECT COUNT(*) FROM messages WHERE queue = ?", (queue,)).fetchone()[0]
            oldest = self.conn.execute("SELECT MIN(sent_at) FROM messages WHERE queue = ?", (queue,)).fetchone()[0]
        return {
            "queue": queue,
            "visible": visible,
            "in_flight": total - visible,
            "total": total,
            "oldest_age_s": None if oldest is None else round(now - oldest, 3),
        }


def make_server(port: int, broker: Broker) -> Server:
    class Handler(JsonHandler):
        def _route(self):
            parts = self.path.strip("/").split("/")
            if len(parts) == 3 and parts[0] == "queues":
                return parts[1], parts[2]
            return None, None

        def do_POST(self):
            queue, action = self._route()
            body = self.read_json()
            if action == "send":
                self.send_json(200, {"message_id": broker.send(queue, body["body"])})
            elif action == "receive":
                self.send_json(200, {"message": broker.receive(queue, body.get("visibility_timeout_s"))})
            elif action in ("visibility", "delete"):
                if action == "visibility":
                    status, error = broker.change_visibility(
                        queue, body["message_id"], body["receipt"], float(body["visibility_timeout_s"])
                    )
                else:
                    status, error = broker.delete(queue, body["message_id"], body["receipt"])
                self.send_json(status, {"ok": status == 200, "error": error})
            else:
                self.send_json(404, {"error": "not found"})

        def do_GET(self):
            queue, action = self._route()
            if action == "stats":
                self.send_json(200, broker.stats(queue))
            else:
                self.send_json(404, {"error": "not found"})

    return Server((CONFIG["host"], port), Handler)


if __name__ == "__main__":
    b = CONFIG["broker"]
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--log", default=None)
    ap.add_argument("--port", type=int, default=CONFIG["ports"]["broker"])
    ap.add_argument("--visibility-timeout", type=float, default=b["visibility_timeout_s"])
    ap.add_argument("--max-receives", type=int, default=b["max_receives"], help="0: no dead-letter queue")
    args = ap.parse_args()
    broker = Broker(
        args.db,
        JsonLog(pathlib.Path(args.log) if args.log else None),
        visibility_timeout_s=args.visibility_timeout,
        max_receives=args.max_receives,
        queue=b["queue"],
        dead_letter_queue=b["dead_letter_queue"],
    )
    make_server(args.port, broker).serve_forever()
