"""The DLQ reconciler: the broker moves a message to the dead-letter queue without knowing what it was for, so
something has to record that on the job.

For each dead-lettered message: read the job id from the body; insert a dead_letters row keyed by message id (a
redelivered dead-letter message adds nothing) with the source receive count, the job's status at that moment, its
last error and its delivery history; if the job isn't terminal, mark it failed with failure_kind dead_lettered
(lease_version + 1, so a still-running execution stops before its next call); a terminal job is left as it is.
Then delete the dead-letter message: acknowledge after storing, again.

    python reconciler.py --db PATH [--log PATH] [--broker URL]
"""

import argparse
import json
import pathlib
import threading

import store
from common import CONFIG, JsonLog, http_json, service_url


class Reconciler:
    def __init__(self, db_path: str, broker_url: str, log: JsonLog | None = None, poll_s: float | None = None):
        self.db_path, self.broker_url = db_path, broker_url
        self.queue = CONFIG["broker"]["dead_letter_queue"]
        self.log = log or JsonLog(None)
        self.poll_s = poll_s if poll_s is not None else CONFIG["worker"]["poll_s"]

    def _post(self, action: str, payload: dict) -> tuple[int, dict]:
        try:
            status, _, body = http_json("POST", f"{self.broker_url}/queues/{self.queue}/{action}", payload, timeout=5)
        except OSError as err:
            return 0, {"error": type(err).__name__}
        return status, body or {}

    def handle(self, conn, msg: dict) -> str:
        job_id = json.loads(msg["body"])["job_id"]
        outcome = store.reconcile_dead_letter(conn, msg["message_id"], job_id, msg.get("source_receive_count"))
        status, _ = self._post("delete", {"message_id": msg["message_id"], "receipt": msg["receipt"]})
        self.log.write(
            event="reconciled",
            job_id=job_id,
            message_id=msg["message_id"],
            outcome=outcome,
            source_receive_count=msg.get("source_receive_count"),
            deleted=status == 200,
        )
        return outcome

    def loop(self, stop: threading.Event) -> None:
        conn = store.connect(self.db_path)
        self.log.write(event="ready", worker="reconciler")
        while not stop.is_set():
            status, body = self._post("receive", {})
            msg = body.get("message") if status == 200 else None
            if msg is None:
                stop.wait(self.poll_s)
                continue
            try:
                self.handle(conn, msg)
            except Exception as err:
                self.log.write(event="handler_error", worker="reconciler", error=repr(err))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--log", default=None)
    ap.add_argument("--broker", default=service_url("broker"))
    args = ap.parse_args()
    store.connect(args.db).close()
    Reconciler(args.db, args.broker, JsonLog(pathlib.Path(args.log) if args.log else None)).loop(threading.Event())
