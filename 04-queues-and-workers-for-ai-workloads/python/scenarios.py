"""Q1-Q11 from PROTOCOL.md, Q12 from PROTOCOL-ADDENDUM-2.md. Each scenario (and each arm) starts fresh processes
and fresh jobs.db and queue.db, acts as the client, and returns {"stable": ..., "timing": ..., "detail": ...}.

stable: statuses, counts, transitions, delivery outcomes, which execution's result is stored, refusals. Expected to
        be identical in every run.
timing: measured durations (time.monotonic(), one clock for every process on this machine). Ranges across runs.
detail: anything else worth keeping for the README (not compared).

The observer threads poll faster than Retry-After (every 0.1-0.2 s) so that short windows (a result that is about
to be overwritten) are seen; that is the harness watching, not a client following the API's advice.
"""

import json
import pathlib
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import Counter

import store
from common import CONFIG, DOCUMENTS, canonical_hash, http_json, read_log, service_url
from pipeline import expected_calls, expected_work_s
from standin import sample_tag

PY = pathlib.Path(__file__).resolve().parent
HOST = CONFIG["host"]
PORTS = CONFIG["ports"]
SC = CONFIG["scenarios"]
TOL = CONFIG["tolerances"]
LEASE = CONFIG["broker"]["visibility_timeout_s"]
QUEUE, DLQ = CONFIG["broker"]["queue"], CONFIG["broker"]["dead_letter_queue"]
JOBS, BROKER, STANDIN = service_url("jobs_api"), service_url("broker"), service_url("standin")
N = {name: expected_calls(doc) for name, doc in DOCUMENTS.items() if "fault" not in doc}
T = {name: expected_work_s(doc) for name, doc in DOCUMENTS.items() if "fault" not in doc}


def r3(x):
    return None if x is None else round(x, 3)


def wait_port(port: int, timeout: float = 10.0) -> None:
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        try:
            socket.create_connection((HOST, port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.02)
    raise RuntimeError(f"port {port} never opened")


def wait_until(fn, timeout: float, interval: float = 0.02):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    return None


class Stack:
    """The processes for one arm: stand-in, broker, jobs API, reconciler, and the workers the arm starts."""

    def __init__(self, folder: pathlib.Path, *, max_receives: int | None = None, api_args: tuple = ()):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.db, self.qdb = str(folder / "jobs.db"), str(folder / "queue.db")
        self.max_receives, self.api_args = max_receives, api_args
        self.procs: dict[str, subprocess.Popen] = {}

    def _spawn(self, name: str, args: list[str]) -> subprocess.Popen:
        out = open(self.folder / f"{name}.out", "a")
        proc = subprocess.Popen([sys.executable, *args], cwd=PY, stdout=out, stderr=subprocess.STDOUT)
        self.procs[name] = proc
        return proc

    def start_api(self, *extra: str) -> None:
        self._spawn("jobs_api", ["jobs_api.py", "--db", self.db, *extra])
        wait_port(PORTS["jobs_api"])

    def start_worker(self, name: str, *flags: str) -> None:
        log = self.folder / f"worker-{name}.jsonl"
        self._spawn(name, ["worker.py", "--name", name, "--db", self.db, "--log", str(log), *flags])
        threads = int(flags[flags.index("--threads") + 1]) if "--threads" in flags else 1
        if not wait_until(lambda: sum(1 for e in read_log(log) if e["event"] == "ready") >= threads, 10):
            raise RuntimeError(f"worker {name} never became ready")

    def signal(self, name: str, sig) -> None:
        self.procs[name].send_signal(sig)

    def kill(self, name: str) -> None:
        self.procs[name].send_signal(signal.SIGKILL)
        self.procs[name].wait()

    def __enter__(self):
        store.connect(self.db).close()
        self._spawn("standin", ["standin.py", "--log", str(self.folder / "standin.jsonl")])
        broker = ["broker.py", "--db", self.qdb, "--log", str(self.folder / "broker.jsonl")]
        if self.max_receives is not None:
            broker += ["--max-receives", str(self.max_receives)]
        self._spawn("broker", broker)
        wait_port(PORTS["standin"])
        wait_port(PORTS["broker"])
        self.start_api(*self.api_args)
        rec_log = self.folder / "reconciler.jsonl"
        self._spawn("reconciler", ["reconciler.py", "--db", self.db, "--log", str(rec_log)])
        wait_until(lambda: read_log(rec_log), 10)
        return self

    def __exit__(self, *exc):
        for proc in self.procs.values():
            if proc.poll() is None:
                proc.send_signal(signal.SIGCONT)
                proc.kill()
                proc.wait()

    # --- reading the records ------------------------------------------------------------------------------------

    def q(self, sql: str, args: tuple = ()) -> list[dict]:
        conn = store.connect(self.db)
        try:
            return [dict(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()

    def job(self, job_id: str) -> dict:
        conn = store.connect(self.db)
        try:
            return store.get(conn, job_id)
        finally:
            conn.close()

    def transitions(self, job_id: str) -> list[dict]:
        return self.q("SELECT * FROM transitions WHERE job_id = ? ORDER BY t", (job_id,))

    def deliveries(self, job_id: str) -> list[dict]:
        return self.q("SELECT * FROM deliveries WHERE job_id = ? ORDER BY id", (job_id,))

    def writes(self, job_id: str, kind: str | None = None) -> list[dict]:
        rows = self.q("SELECT * FROM writes WHERE job_id = ? ORDER BY t", (job_id,))
        return [w for w in rows if kind is None or w["kind"] == kind]

    def broker_events(self, job_id: str | None = None) -> list[dict]:
        events = read_log(self.folder / "broker.jsonl")
        if job_id is None:
            return events
        ids = {e["message_id"] for e in events if e["event"] == "sent" and json.loads(e["body"])["job_id"] == job_id}
        return [e for e in events if e.get("message_id") in ids]

    def receives(self, job_id: str, queue: str = QUEUE) -> list[dict]:
        return [e for e in self.broker_events(job_id) if e["event"] == "received" and e["queue"] == queue]

    def worker_events(self, worker: str | None = None) -> list[dict]:
        events = []
        for path in sorted(self.folder.glob("worker-*.jsonl")):
            events += read_log(path)
        events.sort(key=lambda e: e["t"])
        return [e for e in events if worker is None or e.get("worker") == worker]

    def lease_expiry(self, job_id: str, receipt: str) -> float:
        """When the holder of `receipt` lost its lease: its last accepted extension (or its receive) + timeout."""
        last = None
        for e in self.broker_events(job_id):
            if e.get("receipt") != receipt:
                continue
            if e["event"] == "received":
                last = e["visible_again_at"]
            elif e["event"] == "visibility":
                last = e["at"] + e["timeout_s"]
        return last

    def stats(self, queue: str = QUEUE) -> dict:
        return http_json("GET", f"{BROKER}/queues/{queue}/stats")[2]


def standin_snapshot() -> dict:
    return http_json("GET", STANDIN + "/calls")[2]


def calls_by_execution(snap: dict, job_id: str) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    for c in snap["calls"]:
        if c["run_id"].startswith(job_id + ".e"):
            out.setdefault(int(c["run_id"].rsplit(".e", 1)[1]), []).append(c)
    return out


def n_calls(snap: dict, job_id: str) -> int:
    return sum(len(v) for v in calls_by_execution(snap, job_id).values())


def submit(document_id: str, key: str | None = None) -> dict:
    headers = {"Idempotency-Key": key} if key else None
    t0 = time.monotonic()
    try:
        status, hdrs, body = http_json("POST", JOBS + "/jobs", {"document_id": document_id}, headers, timeout=10)
    except OSError as err:
        return {"t0": t0, "status": "connection_error", "error": type(err).__name__, "elapsed": time.monotonic() - t0}
    return {
        "t0": t0,
        "status": status,
        "headers": hdrs,
        "body": body or {},
        "elapsed": time.monotonic() - t0,
        "job_id": (body or {}).get("job_id"),
    }


def get_job(job_id: str) -> tuple[int, dict, dict]:
    status, hdrs, body = http_json("GET", f"{JOBS}/jobs/{job_id}")
    return status, hdrs, body


class Observer:
    """Polls one job's status in a thread and keeps every answer."""

    def __init__(self, job_id: str, interval: float):
        self.job_id, self.interval = job_id, interval
        self.polls: list[dict] = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stop.wait(self.interval):
            try:
                status, _, body = get_job(self.job_id)
            except OSError as err:
                self.polls.append({"t": time.monotonic(), "http": "connection_error", "error": type(err).__name__})
                continue
            self.polls.append(
                {
                    "t": time.monotonic(),
                    "http": status,
                    "status": body.get("status"),
                    "steps_done": body.get("progress", {}).get("steps_done"),
                    "result_execution": body.get("result_execution"),
                    "result_hash": canonical_hash(body["result"]) if body.get("result") else None,
                }
            )

    def finish(self) -> list[dict]:
        self.stop.set()
        self.thread.join()
        return self.polls


def dedup(values: list) -> list:
    out = []
    for v in values:
        if not out or out[-1] != v:
            out.append(v)
    return out


def path(transitions: list[dict]) -> list[str]:
    """The job's statuses in order: queued, running, ..."""
    return [t["to_status"] for t in transitions]


def is_terminal(stack: Stack, job_id: str) -> bool:
    return stack.job(job_id)["status"] in store.TERMINAL


def summary_tag_ok(job: dict) -> bool:
    """The stored result's sample tag matches the execution recorded as having produced it."""
    if not job["result"]:
        return False
    return f"(sample {sample_tag(job['id'] + '.e' + str(job['result_execution']))})" in job["result"]["summary"]


def max_concurrent_running(stack: Stack, job_ids: list[str]) -> int:
    events = []
    for j in job_ids:
        for t in stack.transitions(j):
            if t["to_status"] == "running" and t["from_status"] != "running":
                events.append((t["t"], 1))
            elif t["from_status"] == "running" and t["to_status"] != "running":
                events.append((t["t"], -1))
    level = peak = 0
    for _, d in sorted(events):
        level += d
        peak = max(peak, level)
    return peak


def per_job(stack: Stack, snap: dict, ids: list[str]) -> dict:
    return {
        "receives": sorted({len(stack.receives(j)) for j in ids}),
        "deliveries": sorted({len(stack.deliveries(j)) for j in ids}),
        "executions": sorted({stack.job(j)["attempts"] for j in ids}),
        "calls": sorted({n_calls(snap, j) for j in ids}),
        "final": sorted({stack.job(j)["status"] for j in ids}),
        "paths": sorted({" > ".join(path(stack.transitions(j))) for j in ids}),
    }


def deletes(stack: Stack, job_id: str) -> dict:
    ev = [
        e for e in stack.broker_events(job_id) if e["event"] in ("deleted", "deleted_refused") and e["queue"] == QUEUE
    ]
    return {
        "accepted": sum(1 for e in ev if e["event"] == "deleted"),
        "refused": sorted(e["error"] for e in ev if e["event"] == "deleted_refused"),
    }


def calls_after(calls: list[dict], t: float | None) -> int:
    if t is None:
        return 0
    return sum(1 for c in calls if c["arrived"] > t + TOL["clock_s"])


def superseded_at(stack: Stack, job_id: str, execution: int) -> float | None:
    """When execution k stopped being the owner: the first transition that set lease_version above k."""
    for t in stack.transitions(job_id):
        if t["lease_version"] is not None and t["lease_version"] > execution:
            return t["t"]
    return None


# --------------------------------------------------------------------------------------------------- Q1 and Q2


def run_batch(stack: Stack, document_id: str, n: int) -> tuple[list[dict], list[str]]:
    subs = [submit(document_id) for _ in range(n)]
    return subs, [s["job_id"] for s in subs]


def q1(folder: pathlib.Path) -> dict:
    with Stack(folder) as st:
        st.start_worker("W1", "--threads", "2")
        subs, ids = run_batch(st, "medium", SC["q1_jobs"])
        observer = Observer(ids[-1], CONFIG["jobs"]["retry_after_s"])
        depth = []
        done = wait_until(
            lambda: (depth.append(st.stats()["visible"]) or True) and all(is_terminal(st, j) for j in ids),
            SC["poll_give_up_s"],
            0.25,
        )
        time.sleep(CONFIG["jobs"]["retry_after_s"] + 0.2)  # let the observer see the final status
        polls = observer.finish()
        snap = standin_snapshot()
        jobs = [st.job(j) for j in ids]
        end_q, end_dlq = st.stats(), st.stats(DLQ)
        pj = per_job(st, snap, ids)
        peak = max_concurrent_running(st, ids)
    t0 = subs[0]["t0"]
    return {
        "stable": {
            "statuses": sorted({s["status"] for s in subs}),
            "accepted_under_limit": all(s["elapsed"] < TOL["accept_s"] for s in subs),
            "locations_ok": all(s["headers"].get("Location") == f"/jobs/{s['job_id']}" for s in subs),
            "retry_after": sorted({s["headers"].get("Retry-After") for s in subs}),
            "per_job": pj,
            "total_calls": sum(n_calls(snap, j) for j in ids),
            "max_running_at_once": peak,
            "polled_statuses": dedup([p["status"] for p in polls if p["http"] == 200]),
            "end_queue": [end_q["visible"], end_q["in_flight"]],
            "end_dlq_total": end_dlq["total"],
            "all_done": bool(done),
        },
        "timing": {
            "last_succeeded_s": r3(max(j["finished_at"] for j in jobs) - t0),
            "max_visible_depth": max(depth) if depth else None,
            "slowest_accept_s": r3(max(s["elapsed"] for s in subs)),
        },
        "detail": {"derived_last_succeeded_s": round(SC["q1_jobs"] / 2 * T["medium"], 2)},
    }


def q2(folder: pathlib.Path) -> dict:
    stable, timing = {}, {}
    for arm, workers in (("q2a", ["W1", "W2", "W3"]), ("q2b", ["W1"])):
        with Stack(folder / arm) as st:
            for w in workers:
                st.start_worker(w)
            subs, ids = run_batch(st, "medium", SC["q2_jobs"])
            wait_until(lambda ids=ids: all(is_terminal(st, j) for j in ids), 40, 0.1)
            snap = standin_snapshot()
            jobs = [st.job(j) for j in ids]
            per_worker = Counter(d["worker"] for j in ids for d in st.deliveries(j) if d["outcome"] == "executed")
            stable[arm] = {
                "per_job": per_job(st, snap, ids),
                "total_calls": sum(n_calls(snap, j) for j in ids),
                "workers_that_executed": sorted(per_worker),
                "standin_max_in_flight_le_3": snap["max_in_flight"] <= 3,
                "standin_calls_waited": snap["max_waiting"] > 0,
            }
            timing[f"{arm}_all_done_s"] = r3(max(j["finished_at"] for j in jobs) - subs[0]["t0"])
            timing[f"{arm}_jobs_per_worker"] = dict(sorted(per_worker.items()))
    stable["q2a_under_half_of_q2b"] = timing["q2a_all_done_s"] < timing["q2b_all_done_s"] / 2
    return {
        "stable": stable,
        "timing": timing,
        "detail": {"derived_s": {"q2a": round(3 * T["medium"], 2), "q2b": round(9 * T["medium"], 2)}},
    }


# ------------------------------------------------------------------------------------------------------------ Q3


def q3(folder: pathlib.Path) -> dict:
    stable, timing, detail = {}, {}, {}
    arms = (("q3a", ("--consumer", "naive", "--heartbeat", "off")), ("q3b", ("--heartbeat", "off")), ("q3c", ()))
    for arm, flags in arms:
        with Stack(folder / arm) as st:
            for w in ("A", "B", "C"):
                st.start_worker(w, *flags)
            s = submit("large")
            j, t0 = s["job_id"], s["t0"]
            observer = Observer(j, 0.2)
            if arm == "q3a":  # every execution runs to its end: wait for three complete writes
                wait_until(lambda j=j: len(st.writes(j, "complete")) >= 3, 20, 0.1)
                wait_until(lambda t0=t0: time.monotonic() > t0 + 15.2, 20, 0.1)
            else:
                wait_until(lambda j=j: is_terminal(st, j), 20, 0.05)
                wait_until(lambda j=j: all(d["outcome"] for d in st.deliveries(j)), 15, 0.05)
            time.sleep(0.3)
            polls = observer.finish()
            snap = standin_snapshot()
            job = st.job(j)
            by_exec = calls_by_execution(snap, j)
            rec = st.q("SELECT * FROM dead_letters WHERE job_id = ?", (j,))
            moves = [e for e in st.broker_events(j) if e["event"] == "dead_lettered"]
            completes = st.writes(j, "complete")
            outcomes = [d["outcome"] for d in st.deliveries(j)]
            receives = st.receives(j)
            row = {
                "broker_receives": len(receives),
                "deliveries": len(st.deliveries(j)),
                "executions": job["attempts"],
                "dead_letter_moves": len(moves),
                "final": job["status"],
                "failure_kind": job["failure_kind"],
                "accepted_result_writes": sum(w["accepted"] for w in completes),
                "result_execution": job["result_execution"],
                "acks": deletes(st, j),
                "outcomes": sorted(o or "none" for o in outcomes),
                "reconciler_saw_status": rec[0]["status_at_reconcile"] if rec else None,
            }
            if arm == "q3a":
                seen = dedup([p["result_execution"] for p in polls if p.get("status") == "succeeded"])
                row.update(
                    {
                        "calls": n_calls(snap, j),
                        "first_write_before_move": bool(completes and moves and completes[0]["t"] < moves[0]["t"]),
                        "distinct_results_seen_by_client_ge_2": len(seen) >= 2,
                        "result_tag_matches": summary_tag_ok(job),
                    }
                )
                timing["q3a_first_write_s"] = r3(completes[0]["t"] - t0) if completes else None
                detail["q3a_results_seen"] = seen
            if arm == "q3b":
                row.update(
                    {
                        "each_execution_under_27": all(len(v) < N["large"] for v in by_exec.values()),
                        "total_calls_under_27": n_calls(snap, j) < N["large"],
                        "calls_after_superseded": sum(
                            calls_after(by_exec.get(k, []), superseded_at(st, j, k)) for k in (1, 2, 3)
                        ),
                    }
                )
                timing["q3b_calls_per_execution"] = [len(by_exec.get(k, [])) for k in (1, 2, 3)]
            if arm == "q3c":
                row.update({"calls": n_calls(snap, j), "dlq_total": st.stats(DLQ)["total"]})
                timing["q3c_job_s"] = r3(job["finished_at"] - t0)
                timing["q3c_extensions"] = sum(1 for e in st.broker_events(j) if e["event"] == "visibility")
            if moves:
                timing[f"{arm}_dead_letter_move_s"] = r3(moves[0]["t"] - t0)
            timing[f"{arm}_receives_s"] = [r3(e["t"] - t0) for e in receives]
            stable[arm] = row
    return {"stable": stable, "timing": timing, "detail": detail}


# ------------------------------------------------------------------------------------------------- Q4, Q5, Q6


def first_claimed(st: Stack, j: str, worker: str = "W1") -> None:
    if not wait_until(lambda: st.job(j)["attempts"] >= 1 and st.job(j)["owner"] == worker, 10, 0.01):
        raise RuntimeError("W1 never claimed the job")


def second_receive(st: Stack, j: str) -> dict | None:
    r = st.receives(j)
    return r[1] if len(r) > 1 else None


def q4(folder: pathlib.Path) -> dict:
    stable, timing, detail = {}, {}, {}
    for arm, w1_flags in (("q4a", ()), ("q4b", ("--ack", "early", "--heartbeat", "off"))):
        with Stack(folder / arm) as st:
            st.start_worker("W1", *w1_flags)
            s = submit("large")
            j, t0 = s["job_id"], s["t0"]
            first_claimed(st, j)
            st.start_worker("W2")
            observer = Observer(j, 0.2)
            time.sleep(max(0.0, t0 + SC["q4_kill_at_s"] - time.monotonic()))
            steps_at_kill = len(st.job(j)["steps"])
            t_kill = time.monotonic()
            st.kill("W1")
            if arm == "q4a":
                wait_until(lambda j=j: is_terminal(st, j), SC["poll_give_up_s"], 0.05)
                time.sleep(0.3)
            else:
                time.sleep(max(0.0, t0 + SC["q4_watch_until_s"] - time.monotonic()))
            polls = observer.finish()
            snap = standin_snapshot()
            job = st.job(j)
            by_exec = calls_by_execution(snap, j)
            receives = st.receives(j)
            w1_calls = by_exec.get(1, [])
            claims = [t for t in st.transitions(j) if t["to_status"] == "running"]
            w2_claim_t = claims[1]["t"] if len(claims) > 1 else None
            between = [
                p for p in polls if p["t"] > t_kill and (w2_claim_t is None or p["t"] < w2_claim_t) and p["http"] == 200
            ]
            row = {
                "broker_receives": len(receives),
                "deliveries": len(st.deliveries(j)),
                "executions": job["attempts"],
                "w1_calls_under_27": len(w1_calls) < N["large"],
                "w1_calls_after_kill": calls_after(w1_calls, t_kill),
                "polls_between_kill_and_w2_claim": sorted({p["status"] for p in between}),
                "progress_frozen_between": len({p["steps_done"] for p in between}) <= 1,
                "final": job["status"],
                "result_execution": job["result_execution"],
                "acks": deletes(st, j),
                "dlq_total": st.stats(DLQ)["total"],
            }
            if arm == "q4a":
                expiry = st.lease_expiry(j, receives[0]["receipt"])
                row.update(
                    {
                        "w2_execution_calls": len(by_exec.get(2, [])),
                        "total_is_w1_plus_27": n_calls(snap, j) == len(w1_calls) + N["large"],
                    }
                )
                timing.update(
                    {
                        "q4a_w1_calls": len(w1_calls),
                        "q4a_w1_lease_expiry_s": r3(expiry - t0),
                        "q4a_w2_receive_minus_expiry_s": r3(receives[1]["t"] - expiry) if len(receives) > 1 else None,
                        "q4a_done_minus_w2_claim_s": r3(job["finished_at"] - w2_claim_t) if w2_claim_t else None,
                    }
                )
            else:
                stats = st.stats()
                row.update(
                    {
                        "queue_after": [stats["visible"], stats["in_flight"], stats["total"]],
                        "w2_deliveries": sum(1 for d in st.deliveries(j) if d["worker"] == "W2"),
                        "polls_after_kill": sorted(
                            {p["status"] for p in polls if p["t"] > t_kill and p["http"] == 200}
                        ),
                        "steps_done_changed_after_kill": len(
                            {p["steps_done"] for p in polls if p["t"] > t_kill and p["http"] == 200}
                        )
                        > 1,
                    }
                )
                timing["q4b_w1_calls"] = len(w1_calls)
            detail[f"{arm}_steps_at_kill"] = steps_at_kill
            stable[arm] = row
    return {"stable": stable, "timing": timing, "detail": detail}


def q5(folder: pathlib.Path) -> dict:
    stable, timing = {}, {}
    for arm, consumer in (("q5a", "idempotent"), ("q5b", "naive")):
        with Stack(folder / arm) as st:
            st.start_worker("W1", "--consumer", consumer, "--crash-after-store")
            s = submit("medium")
            j = s["job_id"]
            first_claimed(st, j)
            st.start_worker("W2", "--consumer", consumer)
            observer = Observer(j, 0.2)
            wait_until(lambda j=j: any(d["worker"] == "W2" and d["outcome"] for d in st.deliveries(j)), 15, 0.05)
            time.sleep(0.5)
            polls = observer.finish()
            snap = standin_snapshot()
            job = st.job(j)
            receives = st.receives(j)
            w2 = [d for d in st.deliveries(j) if d["worker"] == "W2"]
            succeeded_hashes = dedup([p["result_hash"] for p in polls if p.get("status") == "succeeded"])
            row = {
                "w1_exit_code": st.procs["W1"].poll(),
                "broker_receives": len(receives),
                "deliveries": len(st.deliveries(j)),
                "executions": job["attempts"],
                "calls": n_calls(snap, j),
                "w2_outcome": w2[0]["outcome"] if w2 else None,
                "w2_calls": len(calls_by_execution(snap, j).get(2, [])),
                "path": path(st.transitions(j)),
                "final": job["status"],
                "result_execution": job["result_execution"],
                "result_tag_matches": summary_tag_ok(job),
                "acks": deletes(st, j),
                "distinct_results_seen": len(succeeded_hashes),
                "polled_statuses": dedup([p["status"] for p in polls if p["http"] == 200]),
            }
            expiry = st.lease_expiry(j, receives[0]["receipt"])
            timing[f"{arm}_w2_receive_minus_w1_expiry_s"] = r3(receives[1]["t"] - expiry) if len(receives) > 1 else None
            w1_write = next((w["t"] for w in st.writes(j, "complete") if w["actor"] == "W1" and w["accepted"]), None)
            timing[f"{arm}_w1_expiry_minus_w1_write_s"] = r3(expiry - w1_write) if w1_write else None  # addendum 2
            stable[arm] = row
    return {"stable": stable, "timing": timing, "detail": {}}


def q6(folder: pathlib.Path) -> dict:
    stable, timing, detail = {}, {}, {}
    arms = (("q6a", "idempotent", "large"), ("q6b", "idempotent", "medium"), ("q6c", "naive", "medium"))
    for arm, consumer, doc in arms:
        with Stack(folder / arm) as st:
            st.start_worker("W1", "--consumer", consumer)
            s = submit(doc)
            j, t0 = s["job_id"], s["t0"]
            first_claimed(st, j)
            st.start_worker("W2", "--consumer", consumer)
            observer = Observer(j, 0.1)
            if arm == "q6a":
                time.sleep(max(0.0, t0 + SC["q6a_stop_at_s"] - time.monotonic()))
            else:  # pause as soon as the stand-in has received W1's last call, so it is in flight
                wait_until(
                    lambda j=j: any(
                        a["run_id"] == f"{j}.e1" and a["step"] == "entities" and a["chunk"] == 3
                        for a in standin_snapshot()["arrivals"]
                    ),
                    10,
                    0.005,
                )
            t_stop = time.monotonic()
            st.signal("W1", signal.SIGSTOP)
            claimed = wait_until(lambda j=j: st.job(j)["lease_version"] >= 2, 10, 0.01)
            t_claim = time.monotonic()
            time.sleep(1.0)
            t_resume = time.monotonic()
            st.signal("W1", signal.SIGCONT)
            wait_until(lambda j=j: is_terminal(st, j) and all(d["outcome"] for d in st.deliveries(j)), 20, 0.05)
            time.sleep(0.5)
            polls = observer.finish()
            snap = standin_snapshot()
            job = st.job(j)
            by_exec = calls_by_execution(snap, j)
            w1_events = [e for e in st.worker_events("W1") if e["t"] > t_resume]
            w1_delivery = [d for d in st.deliveries(j) if d["worker"] == "W1"][0]
            completes = st.writes(j, "complete")
            row = {
                "w2_claimed_before_resume": bool(claimed) and t_claim < t_resume,
                "w1_heartbeat_refused": sorted({e["error"] for e in w1_events if e["event"] == "heartbeat_refused"}),
                "w1_calls_started_after_resume": calls_after(by_exec.get(1, []), t_resume),
                "w1_outcome": w1_delivery["outcome"],
                "result_writes": [(w["actor"], bool(w["accepted"])) for w in completes],
                "w1_job_writes_after_resume": sum(1 for w in st.writes(j) if w["actor"] == "W1" and w["t"] > t_resume),
                "acks": deletes(st, j),
                "final": job["status"],
                "result_execution": job["result_execution"],
                "result_tag_matches": summary_tag_ok(job),
                "deliveries": len(st.deliveries(j)),
                "executions": job["attempts"],
                "execution_2_calls": len(by_exec.get(2, [])),
            }
            if arm == "q6a":
                row["execution_1_under_27"] = len(by_exec.get(1, [])) < N["large"]
                row["w1_deletes"] = sum(1 for e in st.worker_events("W1") if e["event"] == "delete")
                row["w1_outcome_is_stop"] = w1_delivery["outcome"] in ("superseded", "lease_lost")
                del row["w1_outcome"]  # which check fires first is measured, not predicted
                timing["q6a_w1_stop_reason"] = w1_delivery["outcome"]
            else:
                row["execution_1_calls"] = len(by_exec.get(1, []))
            if arm == "q6c":
                row["results_seen_in_order"] = dedup(
                    [p["result_execution"] for p in polls if p.get("status") == "succeeded"]
                )
                row["w1_delete_refused"] = [e.get("error") for e in st.worker_events("W1") if e["event"] == "delete"]
                accepted = sorted(w["t"] for w in completes if w["accepted"])
                timing["q6c_second_write_minus_first_s"] = (  # addendum 2
                    r3(accepted[1] - accepted[0]) if len(accepted) > 1 else None
                )
            receives = st.receives(j)
            expiry = st.lease_expiry(j, receives[0]["receipt"])
            timing[f"{arm}_paused_at_s"] = r3(t_stop - t0)
            timing[f"{arm}_w2_receive_minus_w1_expiry_s"] = r3(receives[1]["t"] - expiry) if len(receives) > 1 else None
            timing[f"{arm}_execution_1_calls"] = len(by_exec.get(1, []))
            stable[arm] = row
    return {"stable": stable, "timing": timing, "detail": detail}


# ------------------------------------------------------------------------------------------------- Q7, Q8, Q9


def q7(folder: pathlib.Path) -> dict:
    with Stack(folder) as st:
        st.start_worker("W1")
        s = submit("rate-limited")
        j, t0 = s["job_id"], s["t0"]
        wait_until(lambda: is_terminal(st, j), 15, 0.05)
        time.sleep(0.3)
        snap = standin_snapshot()
        job = st.job(j)
        _, _, view = get_job(j)
        trans = st.transitions(j)
        receives = st.receives(j)
        requeued = next((t["t"] for t in trans if t["to_status"] == "queued" and t["from_status"] == "running"), None)
        calls = [c for v in calls_by_execution(snap, j).values() for c in v]
        dlq_total = st.stats(DLQ)["total"]
    return {
        "stable": {
            "broker_receives": len(receives),
            "deliveries": len(st.deliveries(j)),
            "executions": job["attempts"],
            "calls": len(calls),
            "call_statuses": dict(sorted(Counter(c["status"] for c in calls).items())),
            "path": path(trans),
            "outcomes": [d["outcome"] for d in st.deliveries(j)],
            "final": job["status"],
            "view_attempts": view.get("attempts"),
            "last_error_names_429": "429" in (view.get("last_error") or ""),
            "last_error_kind": view.get("last_error_kind"),
            "dlq_total": dlq_total,
        },
        "timing": {
            "q7_second_receive_minus_failure_s": r3(receives[1]["t"] - requeued)
            if len(receives) > 1 and requeued
            else None,
            "q7_job_s": r3(job["finished_at"] - t0),
        },
        "detail": {},
    }


def q8(folder: pathlib.Path) -> dict:
    with Stack(folder) as st:
        st.start_worker("W1")
        s = submit("oversized")
        j, t0 = s["job_id"], s["t0"]
        wait_until(lambda: is_terminal(st, j), 10, 0.02)
        finished = st.job(j)["finished_at"]
        time.sleep(SC["q8_watch_s"])
        snap = standin_snapshot()
        job = st.job(j)
        calls = [c for v in calls_by_execution(snap, j).values() for c in v]
        dlq_total = st.stats(DLQ)["total"]
    return {
        "stable": {
            "broker_receives": len(st.receives(j)),
            "deliveries": len(st.deliveries(j)),
            "executions": job["attempts"],
            "calls": len(calls),
            "call_statuses": sorted(c["status"] for c in calls),
            "final": job["status"],
            "failure_kind": job["failure_kind"],
            "outcomes": [d["outcome"] for d in st.deliveries(j)],
            "acks": deletes(st, j),
            "path": path(st.transitions(j)),
            "dlq_total": dlq_total,
            "failed_within_1s": finished - t0 < 1.0,
        },
        "timing": {"q8_failed_after_s": r3(finished - t0)},
        "detail": {"last_error": job["last_error"]},
    }


def q9(folder: pathlib.Path) -> dict:
    stable, timing = {}, {}
    with Stack(folder / "q9a") as st:
        st.start_worker("W1")
        s = submit("poison")
        j, t0 = s["job_id"], s["t0"]
        wait_until(lambda: is_terminal(st, j), 20, 0.05)
        time.sleep(0.5)
        snap = standin_snapshot()
        job = st.job(j)
        rec = st.q("SELECT * FROM dead_letters WHERE job_id = ?", (j,))
        moves = [e for e in st.broker_events(j) if e["event"] == "dead_lettered"]
        receives = st.receives(j)
        stable["q9a"] = {
            "broker_receives": len(receives),
            "deliveries": len(st.deliveries(j)),
            "executions": job["attempts"],
            "calls": n_calls(snap, j),
            "outcomes": [d["outcome"] for d in st.deliveries(j)],
            "dead_letter_moves": len(moves),
            "final": job["status"],
            "failure_kind": job["failure_kind"],
            "last_error_is_validation": (job["last_error"] or "").startswith("OutputInvalid"),
            "dead_letter_record": {
                k: rec[0][k] for k in ("source_receive_count", "deliveries", "executions", "status_at_reconcile")
            }
            if rec
            else None,
            "queues_empty_at_end": [st.stats()["total"], st.stats(DLQ)["total"]],
        }
        timing["q9a_receives_s"] = [r3(e["t"] - t0) for e in receives]
        timing["q9a_dead_letter_move_s"] = r3(moves[0]["t"] - t0) if moves else None
    with Stack(folder / "q9b", max_receives=0) as st:
        st.start_worker("W1")
        s = submit("poison")
        j, t0 = s["job_id"], s["t0"]
        time.sleep(max(0.0, t0 + SC["q9b_window_s"] - time.monotonic()))
        snap = standin_snapshot()
        job = st.job(j)
        receives = st.receives(j)
        stable["q9b"] = {
            "broker_receives": len(receives),
            "executions": job["attempts"],
            "calls": n_calls(snap, j),
            "status_at_end": job["status"],
            "dead_letter_moves": sum(1 for e in st.broker_events(j) if e["event"] == "dead_lettered"),
        }
        timing["q9b_receives_s"] = [r3(e["t"] - t0) for e in receives]
    return {"stable": stable, "timing": timing, "detail": {}}


# -------------------------------------------------------------------------------------------------- Q10, Q11


def q10(folder: pathlib.Path) -> dict:
    with Stack(folder) as st:
        subs = [submit("small") for _ in range(SC["q10_submissions"])]
        t0 = subs[0]["t0"]
        ids = [s["job_id"] for s in subs if s["status"] == 202]
        time.sleep(max(0.0, t0 + SC["q10_workers_absent_s"] - time.monotonic()))
        at5 = {
            "stats": st.stats(),
            "statuses": sorted({st.job(j)["status"] for j in ids}),
            "calls": len(standin_snapshot()["calls"]),
        }
        code, hdrs, body = get_job(ids[0])
        t_start = time.monotonic()
        st.start_worker("W1")
        st.start_worker("W2")
        wait_until(lambda: all(is_terminal(st, j) for j in ids), 20, 0.05)
        snap = standin_snapshot()
        jobs = [st.job(j) for j in ids]
        sends = sum(1 for e in st.broker_events() if e["event"] == "sent")
        rows = st.q("SELECT COUNT(*) AS n FROM jobs")[0]["n"]
        pj = per_job(st, snap, ids)
    return {
        "stable": {
            "submit_statuses": "".join("A" if s["status"] == 202 else "R" if s["status"] == 429 else "?" for s in subs),
            "retry_after_on_429": sorted({s["headers"].get("Retry-After") for s in subs if s["status"] == 429}),
            "job_rows": rows,
            "messages_sent": sends,
            "at_5s": {
                "visible": at5["stats"]["visible"],
                "in_flight": at5["stats"]["in_flight"],
                "job_statuses": at5["statuses"],
                "calls": at5["calls"],
                "oldest_age_ok": at5["stats"]["oldest_age_s"] >= SC["q10_workers_absent_s"] - TOL["time_s"],
            },
            "status_poll_while_absent": [code, body.get("status"), hdrs.get("Retry-After")],
            "per_job": pj,
            "total_calls": sum(n_calls(snap, j) for j in ids),
        },
        "timing": {
            "q10_oldest_age_at_5s": at5["stats"]["oldest_age_s"],
            "q10_longest_queue_wait_s": r3(max(j["started_at"] - j["created_at"] for j in jobs)),
            "q10_drain_s": r3(max(j["finished_at"] for j in jobs) - t_start),
        },
        "detail": {"derived_drain_s": round(6 * T["small"], 2)},
    }


def q11(folder: pathlib.Path) -> dict:
    marker = folder / "api-crash.marker"
    with Stack(folder, api_args=("--crash-after-insert-once", str(marker))) as st:
        st.start_worker("W1")
        first = submit("small", key="ticket-5120-analyze-1")
        api_exit = st.procs["jobs_api"].wait(5)
        st.start_api()
        retry = submit("small", key="ticket-5120-analyze-1")
        orphan = retry.get("job_id")
        polls = []
        for _ in range(int(SC["q11_watch_s"])):
            time.sleep(1.0)
            polls.append(get_job(orphan)[2].get("status"))
        snap = standin_snapshot()
        broker_for_orphan = st.broker_events(orphan)
        fresh = submit("small")
        wait_until(lambda: is_terminal(st, fresh["job_id"]), 10, 0.05)
        time.sleep(0.2)
        snap2 = standin_snapshot()
        active = st.q(f"SELECT COUNT(*) AS n FROM jobs WHERE status IN {store.ACTIVE}")[0]["n"]
        rows_with_key = st.q("SELECT COUNT(*) AS n FROM jobs WHERE idem_key = ?", ("ticket-5120-analyze-1",))[0]["n"]
    return {
        "stable": {
            "first_submit": first["status"],
            "api_exit_code": api_exit,
            "marker_names_orphan": marker.read_text() == orphan,
            "retry": [retry["status"], retry["body"].get("duplicate")],
            "rows_with_key": rows_with_key,
            "orphan_polls": sorted(set(polls)),
            "orphan_broker_events": len(broker_for_orphan),
            "orphan_calls": n_calls(snap, orphan),
            "orphan_deliveries": len(st.deliveries(orphan)),
            "fresh": [fresh["status"], st.job(fresh["job_id"])["status"], n_calls(snap2, fresh["job_id"])],
            "active_jobs_after": active,
            "orphan_final": st.job(orphan)["status"],
        },
        "timing": {},
        "detail": {"first_submit_error": first.get("error")},
    }


# ------------------------------------------------------------------------------------------- Q12 (addendum 2)

Q12_ACT_AFTER_CLAIM_S = 1.0  # PROTOCOL-ADDENDUM-2.md: each arm acts 1.0 s after W1's claim
Q12_AFTER_RESUME_S = 1.0


def q12(folder: pathlib.Path) -> dict:
    """Cancelling a running job: at the next call boundary (a), then the owner dies (b), owner paused (c)."""
    stable, timing, detail = {}, {}, {}
    for arm in ("q12a", "q12b", "q12c"):
        with Stack(folder / arm) as st:
            st.start_worker("W1")
            s = submit("large")
            j = s["job_id"]
            first_claimed(st, j)
            t_claim = next(t["t"] for t in st.transitions(j) if t["to_status"] == "running")
            st.start_worker("W2")
            time.sleep(max(0.0, t_claim + Q12_ACT_AFTER_CLAIM_S - time.monotonic()))
            if arm != "q12a":
                st.signal("W1", signal.SIGSTOP)
            status, _, body = http_json("DELETE", f"{JOBS}/jobs/{j}")
            t_resume = None
            if arm == "q12b":
                st.kill("W1")
            if arm == "q12c":
                wait_until(lambda j=j: any(d["worker"] == "W2" and d["outcome"] for d in st.deliveries(j)), 15, 0.05)
                t_resume = time.monotonic()
                st.signal("W1", signal.SIGCONT)
                time.sleep(Q12_AFTER_RESUME_S)
            dead = {"W1"} if arm == "q12b" else set()  # W1 died: its delivery row never gets an outcome
            wait_until(
                lambda j=j, dead=dead, arm=arm: (
                    is_terminal(st, j)
                    and all(d["outcome"] for d in st.deliveries(j) if d["worker"] not in dead)
                    and (arm == "q12a" or any(d["worker"] == "W2" for d in st.deliveries(j)))
                ),
                15,
                0.05,
            )
            time.sleep(0.3)
            snap = standin_snapshot()
            job = st.job(j)
            trans = st.transitions(j)
            by_exec = calls_by_execution(snap, j)
            dels = st.deliveries(j)
            receives = st.receives(j)
            active = st.q(f"SELECT COUNT(*) AS n FROM jobs WHERE status IN {store.ACTIVE}")[0]["n"]
            row = {
                "delete": [status, body.get("status")],
                "final": job["status"],
                "path": path(trans),
                "cancelled_by": next((t["actor"] for t in trans if t["to_status"] == "cancelled"), None),
                "executions": job["attempts"],
                "calls_under_27": n_calls(snap, j) < N["large"],
                "deliveries": len(dels),
                "outcomes": [[d["worker"], d["outcome"]] for d in dels],
                "queue_total": st.stats(QUEUE)["total"],
                "dlq_total": st.stats(DLQ)["total"],
                "active_jobs_after": active,
            }
            if arm != "q12a":
                row["w2_calls"] = sum(len(v) for k, v in by_exec.items() if k != 1)
                expiry = st.lease_expiry(j, receives[0]["receipt"])
                timing[f"{arm}_w2_receive_minus_w1_expiry_s"] = (
                    r3(receives[1]["t"] - expiry) if len(receives) > 1 and expiry else None
                )
            if arm == "q12c":
                w1 = next(d for d in dels if d["worker"] == "W1")
                row["w1_outcome_is_stop"] = w1["outcome"] in ("superseded", "lease_lost")
                row["outcomes"] = [o for o in row["outcomes"] if o[0] != "W1"]  # which check fires first is measured
                timing["q12c_w1_stop_reason"] = w1["outcome"]
                row["w1_calls_started_after_resume"] = calls_after(by_exec.get(1, []), t_resume)
                row["w1_job_writes_after_resume"] = sum(
                    1 for w in st.writes(j) if w["actor"] == "W1" and w["t"] > t_resume
                )
                row["w1_step_writes_after_resume"] = st.q(
                    "SELECT COUNT(*) AS n FROM steps WHERE job_id = ? AND finished_at > ?", (j, t_resume)
                )[0]["n"]
            timing[f"{arm}_calls"] = n_calls(snap, j)
            detail[arm] = {"transitions": [[t["from_status"], t["to_status"], t["actor"]] for t in trans]}
            stable[arm] = row
    return {"stable": stable, "timing": timing, "detail": detail}


SCENARIOS = {
    "Q1": q1,
    "Q2": q2,
    "Q3": q3,
    "Q4": q4,
    "Q5": q5,
    "Q6": q6,
    "Q7": q7,
    "Q8": q8,
    "Q9": q9,
    "Q10": q10,
    "Q11": q11,
    "Q12": q12,
}
