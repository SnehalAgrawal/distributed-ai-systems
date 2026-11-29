"""The worker: a separate process whose threads claim queued jobs from the job table and run them.

No lease, no heartbeat, no redelivery: if this process dies, its jobs stay `running`. Leases and redelivery are the
subject of "Queues and Workers for AI Workloads" (#46), not this demo.

    python worker.py --db PATH [--threads N]
"""

import argparse
import threading
import time

import store
from common import CONFIG
from pipeline import StepFailed, Stopped, run_pipeline


def run_job(conn, job: dict, max_runtime_s: float) -> None:
    """Run one job and record every outcome in its row. Used by the worker and by the in-process executor."""
    job_id = job["id"]
    try:
        result = run_pipeline(
            job["document_id"], job_id,
            should_stop=lambda: store.stop_reason(conn, job_id, max_runtime_s),
            on_start=lambda step: store.set_current(conn, job_id, step),
            on_step=lambda step, output: store.record_step(conn, job_id, step, output))
    except Stopped as stop:
        if stop.reason == "cancelled":
            store.finish(conn, job_id, "cancelled")
        else:
            store.finish(conn, job_id, "failed", error=stop.reason, failed_step=stop.step)
    except StepFailed as fail:
        store.finish(conn, job_id, "failed", error=fail.detail, failed_step=fail.step)
    except Exception as err:  # anything else is recorded too, not lost with a thread
        store.finish(conn, job_id, "failed", error=repr(err))
    else:
        store.finish(conn, job_id, "succeeded", result=result)


def worker_loop(db_path: str, stop: threading.Event) -> None:
    conn = store.connect(db_path)
    jobs = CONFIG["jobs"]
    while not stop.is_set():
        job = store.claim(conn)
        if job is None:
            time.sleep(jobs["worker_poll_s"])
            continue
        run_job(conn, job, jobs["max_runtime_s"])


def start(db_path: str, threads: int) -> threading.Event:
    stop = threading.Event()
    for _ in range(threads):
        threading.Thread(target=worker_loop, args=(db_path, stop), daemon=True).start()
    return stop


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--threads", type=int, default=CONFIG["jobs"]["worker_threads"])
    args = ap.parse_args()
    store.connect(args.db).close()  # create the tables before the threads start
    start(args.db, args.threads)
    threading.Event().wait()
