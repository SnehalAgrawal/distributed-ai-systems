"""The job API in front of the job record and the queue.

Copied from 03-synchronous-vs-asynchronous-ai-workflows (code freeze v2) and changed: a job is no longer picked up
from the table by a worker; the API inserts the job row (jobs.db) and then sends one message, {"job_id": ...}, to
the broker. 03's in-process executor and hybrid ?wait= are gone (they were #45's subject).

  POST   /jobs        202 + Location + Retry-After
                      Idempotency-Key header: same key + same body -> the existing job (nothing is sent again);
                      different body -> 422
                      queued + running jobs >= queue_cap -> 429 + Retry-After, nothing created
                      the send to the broker fails -> the job is marked failed (enqueue_failed), 503
  GET    /jobs/{id}   404 unknown, 410 past retention, else 200 with status, progress, deliveries, attempts, ...
  DELETE /jobs/{id}   queued -> cancelled; running -> cancel_requested; finished -> 409

The two writes (the job row, then the message) are not atomic. --crash-after-insert-once MARKER makes the process
exit between them, once, to show what that window leaves behind (PROTOCOL.md, Q11). Nothing else uses it.

    python jobs_api.py --db PATH [--port N] [--broker URL] [--crash-after-insert-once MARKER]
"""

import argparse
import json
import os
import pathlib
import threading
import time
from urllib.parse import urlparse

import store
from common import CONFIG, DOCUMENTS, JsonHandler, Server, canonical_hash, http_json, service_url
from pipeline import steps_for


def make_server(
    port: int, db_path: str, broker_url: str, *, crash_marker: str | None = None, jobs_cfg: dict | None = None
) -> Server:
    cfg = jobs_cfg or CONFIG["jobs"]
    queue = CONFIG["broker"]["queue"]
    local = threading.local()

    def conn():
        if not hasattr(local, "conn"):
            local.conn = store.connect(db_path)
        return local.conn

    def send(job_id: str) -> str | None:
        """Send the job's message. Returns None on success, or why it failed."""
        try:
            status, _, body = http_json(
                "POST", f"{broker_url}/queues/{queue}/send", {"body": json.dumps({"job_id": job_id})}, timeout=5
            )
        except OSError as err:
            return f"broker unreachable: {type(err).__name__}"
        return None if status == 200 else f"broker answered {status}"

    class Handler(JsonHandler):
        def do_POST(self):
            if urlparse(self.path).path != "/jobs":
                self.send_json(404, {"error": "not found"})
                return
            try:
                body = self.read_json()
            except ValueError:  # includes json.JSONDecodeError (addendum 2, D5)
                body = None
            if not isinstance(body, dict):
                self.send_json(400, {"error": "the body must be a JSON object"})
                return
            document_id = body.get("document_id")
            if document_id not in DOCUMENTS:
                self.send_json(404, {"error": "unknown document"})
                return
            outcome, job = store.submit(
                conn(),
                document_id=document_id,
                key=self.headers.get("Idempotency-Key"),
                body_hash=canonical_hash(body),
                steps_total=len(steps_for(DOCUMENTS[document_id])),
                cap=cfg["queue_cap"],
            )
            retry = {"Retry-After": cfg["retry_after_s"]}
            if outcome == "conflict":
                self.send_json(422, {"error": "idempotency key already used with a different request body"})
                return
            if outcome == "busy":
                self.send_json(429, {"error": "too many jobs in progress; try again later"}, retry)
                return
            never_queued = {
                "error": "the job was never queued; submit again with a new Idempotency-Key",
                "job_id": job["id"] if job else None,
                "status": "failed",
            }
            if outcome == "duplicate" and job["failure_kind"] == "enqueue_failed":
                self.send_json(409, never_queued)  # not 202: this job will never run (addendum 2, D3)
                return
            if outcome == "created":
                if crash_marker and not os.path.exists(crash_marker):
                    pathlib.Path(crash_marker).write_text(job["id"])
                    os._exit(3)  # the job row is committed; the message was never sent
                error = send(job["id"])
                # A failed or timed-out send: the job record decides. If a worker has already taken the job, the
                # message reached the broker and the job was accepted (addendum 2, D4).
                if error is not None and store.mark_enqueue_failed(conn(), job["id"], error):
                    self.send_json(503, never_queued)  # no Retry-After: retrying the same key can't help (D3)
                    return
            self.send_json(
                202,
                {
                    "job_id": job["id"],
                    "status": store.get(conn(), job["id"])["status"],
                    "duplicate": outcome == "duplicate",
                },
                {"Location": f"/jobs/{job['id']}", **retry},
            )

        def do_GET(self):
            job = self._job()
            if job is None:
                return
            if job["status"] in store.TERMINAL and time.monotonic() - job["finished_at"] > cfg["result_retention_s"]:
                self.send_json(410, {"error": "result expired", "job_id": job["id"]})
                return
            headers = {} if job["status"] in store.TERMINAL else {"Retry-After": cfg["retry_after_s"]}
            self.send_json(200, store.view(job), headers)

        def do_DELETE(self):
            job = self._job()
            if job is None:
                return
            before, after = store.request_cancel(conn(), job["id"])
            if before in store.TERMINAL or before == "cancel_requested":
                self.send_json(409, {"error": "job already finished or cancelling", "status": before})
                return
            self.send_json(202, {"job_id": job["id"], "status": after})

        def _job(self):
            parts = urlparse(self.path).path.strip("/").split("/")
            job = store.get(conn(), parts[1]) if len(parts) == 2 and parts[0] == "jobs" else None
            if job is None:
                self.send_json(404, {"error": "unknown job"})
            return job

    return Server((CONFIG["host"], port), Handler)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--port", type=int, default=CONFIG["ports"]["jobs_api"])
    ap.add_argument("--broker", default=service_url("broker"))
    ap.add_argument("--crash-after-insert-once", default=None, metavar="MARKER")
    args = ap.parse_args()
    store.connect(args.db).close()
    make_server(args.port, args.db, args.broker, crash_marker=args.crash_after_insert_once).serve_forever()
