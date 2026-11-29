"""Implementation B, asynchronous: a job API in front of the job table.

  POST   /jobs[?wait=<s>]   202 + Location + Retry-After (or, with wait, 200 if the job finished within it)
                            Idempotency-Key header: same key + same body -> the existing job; different body -> 422
                            queued + running jobs >= queue_cap -> 429 + Retry-After, nothing created
  GET    /jobs/{id}         404 unknown, 410 past retention, else 200 with status, progress, result/error/partial
  DELETE /jobs/{id}         queued -> cancelled; running -> cancel_requested; finished -> 409

--executor worker     the job waits for a separate worker process (worker.py)
--executor inprocess  this process starts a thread per job (the job row is still in SQLite)

    python jobs_api.py --db PATH [--executor worker|inprocess] [--port N]
"""

import argparse
import threading
import time
from urllib.parse import parse_qs, urlparse

import store
from common import CONFIG, DOCUMENTS, JsonHandler, Server, canonical_hash
from pipeline import steps_for
from worker import run_job


def start_inprocess(db_path: str, job: dict) -> None:
    """The background-task version: the work lives in this process's memory and dies with it."""
    def target():
        conn = store.connect(db_path)
        if store.mark_running(conn, job["id"]):  # not if it was cancelled while still queued
            run_job(conn, store.get(conn, job["id"]), CONFIG["jobs"]["max_runtime_s"])
    threading.Thread(target=target, daemon=True).start()


def make_server(port: int, db_path: str, executor: str, jobs_cfg: dict | None = None) -> Server:
    cfg = jobs_cfg or CONFIG["jobs"]
    local = threading.local()

    def conn():
        if not hasattr(local, "conn"):
            local.conn = store.connect(db_path)
        return local.conn

    class Handler(JsonHandler):
        def do_POST(self):
            url = urlparse(self.path)
            if url.path != "/jobs":
                self.send_json(404, {"error": "not found"})
                return
            try:  # checked before anything is stored
                wait = float(parse_qs(url.query).get("wait", ["0"])[0])
                if not 0 <= wait <= cfg["max_runtime_s"]:  # also rejects nan and inf
                    raise ValueError
            except ValueError:
                self.send_json(400, {"error": f"wait must be a number of seconds from 0 to {cfg['max_runtime_s']}"})
                return
            body = self.read_json()
            document_id = body.get("document_id")
            if document_id not in DOCUMENTS:
                self.send_json(404, {"error": "unknown document"})
                return
            outcome, job = store.submit(conn(), document_id=document_id, key=self.headers.get("Idempotency-Key"),
                                        body_hash=canonical_hash(body),
                                        steps_total=len(steps_for(DOCUMENTS[document_id])),
                                        cap=cfg["queue_cap"], executor=executor)
            retry = {"Retry-After": cfg["retry_after_s"]}
            if outcome == "conflict":
                self.send_json(422, {"error": "idempotency key already used with a different request body"})
                return
            if outcome == "busy":
                self.send_json(429, {"error": "too many jobs in progress; try again later"}, retry)
                return
            if outcome == "created" and executor == "inprocess":
                start_inprocess(db_path, job)
            if wait > 0:  # the hybrid: answer inline if the job finishes within the wait
                until = time.monotonic() + wait
                while time.monotonic() < until:
                    current = store.get(conn(), job["id"])
                    if current["status"] in store.TERMINAL:
                        self.send_json(200, store.view(current))
                        return
                    time.sleep(cfg["worker_poll_s"])
            current = store.get(conn(), job["id"])
            if wait > 0 and current["status"] in store.TERMINAL:
                self.send_json(200, store.view(current))
                return
            self.send_json(202, {"job_id": job["id"], "status": current["status"],
                                 "duplicate": outcome == "duplicate"},
                           {"Location": f"/jobs/{job['id']}", **retry})

        def do_GET(self):
            job = self._job()
            if job is None:
                return
            if job["status"] in store.TERMINAL and time.time() - job["finished_at"] > cfg["result_retention_s"]:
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
    ap.add_argument("--executor", choices=["worker", "inprocess"], default="worker")
    ap.add_argument("--port", type=int, default=CONFIG["ports"]["jobs_api"])
    args = ap.parse_args()
    store.connect(args.db).close()
    make_server(args.port, args.db, args.executor).serve_forever()
