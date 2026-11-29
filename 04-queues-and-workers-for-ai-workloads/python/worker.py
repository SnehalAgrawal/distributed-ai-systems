"""The worker: a process whose threads receive messages from the broker and run the jobs they name.

Rewritten from 03-synchronous-vs-asynchronous-ai-workflows (code freeze v2), whose worker claimed jobs from the job
table with no lease. Here the broker leases the message, and the job record's lease_version decides which execution
may write. For each message (PROTOCOL.md, "The worker"):

 1. record the delivery (before anything else);
 2. --ack early: delete the message now (at-most-once; the contrast in Q4b);
 3. idempotent consumer: a terminal job -> acknowledge, no model call (outcome already_done); otherwise claim it.
    naive consumer: claim unconditionally;
 4. heartbeat: extend the message's visibility every heartbeat_every_s; a refused extend means the lease is lost;
 5. run the pipeline; the idempotent consumer checks before every model call that the lease is held, the version
    is its own and the job is still running;
 6. store the outcome (conditional on the version), then acknowledge. No separate check before the final write:
    the conditional write is the check. Transient failure -> back to queued, visibility set to the delay;
    permanent -> failed, acknowledge; unexpected -> back to queued, the message left to come back on its own.

--consumer naive, --ack early and --crash-after-store exist only to show failures.

    python worker.py --name W1 --db PATH [--threads N] [--ack late|early] [--consumer idempotent|naive]
                     [--heartbeat on|off] [--crash-after-store] [--log PATH] [--broker URL]
"""

import argparse
import json
import os
import pathlib
import threading

import store
from common import CONFIG, JsonLog, http_json, service_url
from pipeline import PermanentFailure, Stopped, TransientFailure, run_pipeline


class Worker:
    def __init__(
        self,
        name: str,
        db_path: str,
        broker_url: str,
        *,
        ack: str = "late",
        consumer: str = "idempotent",
        heartbeat: bool = True,
        crash_marker: str | None = None,
        log: JsonLog | None = None,
        cfg: dict | None = None,
        crash=None,
    ):
        self.name, self.db_path, self.broker_url = name, db_path, broker_url
        self.ack, self.idempotent, self.heartbeat = ack, consumer == "idempotent", heartbeat
        self.crash_marker = crash_marker
        self.log = log or JsonLog(None)
        self.cfg = cfg or CONFIG["worker"]
        self.queue = CONFIG["broker"]["queue"]
        self.crash = crash or (lambda: os._exit(3))

    # --- broker calls -------------------------------------------------------------------------------------------

    def _broker(self, action: str, payload: dict) -> tuple[int, dict]:
        try:
            status, _, body = http_json("POST", f"{self.broker_url}/queues/{self.queue}/{action}", payload, timeout=5)
        except OSError as err:
            return 0, {"error": f"broker unreachable: {type(err).__name__}"}
        return status, body or {}

    def receive(self) -> dict | None:
        status, body = self._broker("receive", {})
        return body.get("message") if status == 200 else None

    def delete(self, msg: dict, job_id: str) -> bool:
        status, body = self._broker("delete", {"message_id": msg["message_id"], "receipt": msg["receipt"]})
        self.log.write(event="delete", worker=self.name, job_id=job_id, accepted=status == 200, error=body.get("error"))
        return status == 200

    def set_visibility(self, msg: dict, timeout_s: float) -> tuple[int, str | None]:
        status, body = self._broker(
            "visibility",
            {"message_id": msg["message_id"], "receipt": msg["receipt"], "visibility_timeout_s": timeout_s},
        )
        return status, body.get("error")

    def _beat(self, msg: dict, job_id: str, stop: threading.Event, lost: threading.Event) -> None:
        while not stop.wait(self.cfg["heartbeat_every_s"]):
            status, error = self.set_visibility(msg, self.cfg["heartbeat_extend_to_s"])
            if status != 200:
                lost.set()
                self.log.write(event="heartbeat_refused", worker=self.name, job_id=job_id, error=error)
                return

    # --- one message --------------------------------------------------------------------------------------------

    def handle(self, conn, msg: dict) -> str:
        job_id = json.loads(msg["body"])["job_id"]
        delivery = store.record_delivery(conn, job_id, self.name, msg)
        self.log.write(
            event="delivery",
            worker=self.name,
            job_id=job_id,
            message_id=msg["message_id"],
            receipt=msg["receipt"],
            receive_count=msg["receive_count"],
        )
        late = self.ack == "late"
        if not late:
            self.delete(msg, job_id)

        def outcome(name: str, execution: int | None = None) -> str:
            store.delivery_outcome(conn, delivery, name, execution)
            self.log.write(event="outcome", worker=self.name, job_id=job_id, outcome=name, execution=execution)
            return name

        if self.idempotent:
            job = store.get(conn, job_id)
            if job is None or job["status"] in store.TERMINAL:
                if late:
                    self.delete(msg, job_id)
                return outcome("already_done" if job else "unknown_job")
        claimed = store.claim(conn, job_id, self.name, conditional=self.idempotent)
        if claimed is None:  # cancel requested, or finished since the read above
            # A cancel requested while another worker ran the job, and that worker is gone (its message came back):
            # finish the cancel here, or nothing ever will (addendum 2, D1).
            cancelled = store.finish_cancel(conn, job_id, actor=self.name)
            if late:
                self.delete(msg, job_id)
            return outcome("cancelled" if cancelled else "already_done")
        execution, version = claimed
        self.log.write(event="claimed", worker=self.name, job_id=job_id, execution=execution, lease_version=version)

        stop, lost = threading.Event(), threading.Event()
        beat = None
        if self.heartbeat:
            beat = threading.Thread(target=self._beat, args=(msg, job_id, stop, lost), daemon=True)
            beat.start()

        def end_heartbeat():
            stop.set()
            if beat is not None:
                beat.join()

        cond = self.idempotent
        guard = {"version": version, "conditional": cond}
        who = {"actor": self.name, "execution": execution, "version": version, "conditional": cond}

        def before_call():
            if not cond:
                return None
            if lost.is_set():
                return "lease_lost"
            state = store.lease_state(conn, job_id)
            if state["lease_version"] != version:
                return "superseded"
            if state["status"] == "cancel_requested":
                return "cancelled"
            if state["status"] != "running":
                return "superseded"
            return None

        doc = store.get(conn, job_id)["document_id"]
        try:
            result = run_pipeline(
                doc,
                f"{job_id}.e{execution}",
                before_call=before_call,
                on_start=lambda step: store.set_current(conn, job_id, step, **guard),
                on_step=lambda step, out: store.record_step(conn, job_id, step, out, **guard),
            )
        except Stopped as stopped:
            end_heartbeat()
            self.log.write(
                event="stopped",
                worker=self.name,
                job_id=job_id,
                execution=execution,
                reason=stopped.reason,
                before_step=stopped.step,
            )
            if stopped.reason == "cancelled" and store.cancel_running(
                conn, job_id, actor=self.name, execution=execution, version=version
            ):
                if late:
                    self.delete(msg, job_id)
                return outcome("cancelled", execution)
            return outcome(stopped.reason, execution)
        except TransientFailure as failure:
            end_heartbeat()
            written = store.requeue(conn, job_id, str(failure), "transient", **who)
            if written is None:
                return outcome("write_refused", execution)
            if written == "cancelled":  # the cancel arrived during the failed call (addendum 2, D2)
                if late:
                    self.delete(msg, job_id)
                return outcome("cancelled", execution)
            delay = (
                failure.retry_after_s if failure.retry_after_s is not None else self.cfg["transient_default_delay_s"]
            )
            status, error = self.set_visibility(msg, delay)
            self.log.write(
                event="retry_delayed",
                worker=self.name,
                job_id=job_id,
                delay_s=delay,
                accepted=status == 200,
                error=error,
            )
            return outcome("retry_delayed", execution)
        except PermanentFailure as failure:
            end_heartbeat()
            if not store.fail_permanent(conn, job_id, str(failure), **who):
                return outcome("write_refused", execution)
            if late:
                self.delete(msg, job_id)
            return outcome("failed_permanent", execution)
        except Exception as err:  # unexpected: recorded on the job; the message comes back when its lease expires
            end_heartbeat()
            written = store.requeue(conn, job_id, f"{type(err).__name__}: {err}", "unexpected", **who)
            if written is None:
                return outcome("write_refused", execution)
            if written == "cancelled":  # the cancel arrived during the failed call (addendum 2, D2)
                if late:
                    self.delete(msg, job_id)
                return outcome("cancelled", execution)
            return outcome("failed_unexpected", execution)

        end_heartbeat()
        accepted = store.complete(conn, job_id, result, **who)
        self.log.write(event="write", worker=self.name, job_id=job_id, execution=execution, accepted=accepted)
        if not accepted:
            return outcome("write_refused", execution)
        if self.crash_marker and not os.path.exists(self.crash_marker):
            pathlib.Path(self.crash_marker).write_text(job_id)
            self.log.write(event="crashing_after_store", worker=self.name, job_id=job_id)
            self.crash()  # stored, never acknowledged
        if late:
            self.delete(msg, job_id)
        return outcome("executed", execution)

    # --- the loop -----------------------------------------------------------------------------------------------

    def loop(self, stop: threading.Event) -> None:
        conn = store.connect(self.db_path)
        self.log.write(event="ready", worker=self.name)
        while not stop.is_set():
            msg = self.receive()
            if msg is None:
                stop.wait(self.cfg["poll_s"])
                continue
            try:
                self.handle(conn, msg)
            except Exception as err:  # a bug in the worker itself: logged, and the message comes back on its own
                self.log.write(event="handler_error", worker=self.name, error=repr(err))


def start(workers: list[Worker]) -> threading.Event:
    stop = threading.Event()
    for w in workers:
        threading.Thread(target=w.loop, args=(stop,), daemon=True).start()
    return stop


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--db", required=True)
    ap.add_argument("--threads", type=int, default=CONFIG["worker"]["threads"])
    ap.add_argument("--ack", choices=["late", "early"], default="late")
    ap.add_argument("--consumer", choices=["idempotent", "naive"], default="idempotent")
    ap.add_argument("--heartbeat", choices=["on", "off"], default="on")
    ap.add_argument("--crash-after-store", action="store_true")
    ap.add_argument("--log", default=None)
    ap.add_argument("--broker", default=service_url("broker"))
    args = ap.parse_args()
    store.connect(args.db).close()
    log = JsonLog(pathlib.Path(args.log) if args.log else None)
    marker = f"{args.log or args.db}.{args.name}.crashed" if args.crash_after_store else None
    names = [args.name] if args.threads == 1 else [f"{args.name}.{i}" for i in range(1, args.threads + 1)]
    start(
        [
            Worker(
                n,
                args.db,
                args.broker,
                ack=args.ack,
                consumer=args.consumer,
                heartbeat=args.heartbeat == "on",
                crash_marker=marker,
                log=log,
            )
            for n in names
        ]
    )
    threading.Event().wait()
