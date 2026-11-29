"""S1-S10 from PROTOCOL.md. Each scenario starts fresh processes and a fresh database, acts as the client, and
returns {"stable": ..., "timing": ..., "detail": ...}.

stable: statuses, counts, job states, hashes. Expected to be identical in every run.
timing: measured durations (time.monotonic(), one clock for every process on this machine). Ranges across runs.
detail: anything else worth keeping for the README (not compared).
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
from pipeline import expected_calls

PY = pathlib.Path(__file__).resolve().parent
HOST = CONFIG["host"]
PORTS = CONFIG["ports"]
SC = CONFIG["scenarios"]
TOL = CONFIG["tolerances"]
PROXY = service_url("proxy")
SYNC = service_url("sync_api")
JOBS = service_url("jobs_api")


class Stack:
    """The processes for one scenario: stand-in, sync API, jobs API, proxy, and (optionally) the worker."""

    def __init__(self, folder: pathlib.Path, executor: str = "worker"):
        self.folder, self.executor = folder, executor
        folder.mkdir(parents=True, exist_ok=True)
        self.db = str(folder / "jobs.db")
        self.procs: dict[str, subprocess.Popen] = {}

    def args(self, name: str) -> list[str]:
        f = self.folder
        return {"standin": ["standin.py", "--log", str(f / "standin.jsonl")],
                "sync_api": ["sync_api.py", "--log", str(f / "sync_api.jsonl")],
                "jobs_api": ["jobs_api.py", "--db", self.db, "--executor", self.executor],
                "proxy": ["proxy.py", "--log", str(f / "proxy.jsonl")],
                "worker": ["worker.py", "--db", self.db]}[name]

    def start(self, name: str) -> None:
        out = open(self.folder / f"{name}.out", "a")
        self.procs[name] = subprocess.Popen([sys.executable, *self.args(name)], cwd=PY, stdout=out,
                                            stderr=subprocess.STDOUT)
        if name in PORTS:
            wait_port(PORTS[name])

    def kill(self, name: str) -> None:
        self.procs[name].send_signal(signal.SIGKILL)
        self.procs[name].wait()

    def __enter__(self):
        store.connect(self.db).close()
        for name in ("standin", "sync_api", "jobs_api", "proxy"):
            self.start(name)
        if self.executor == "worker":
            self.start("worker")
        time.sleep(0.5)  # let the worker threads start polling
        return self

    def __exit__(self, *exc):
        for proc in self.procs.values():
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def wait_port(port: int, timeout: float = 10.0) -> None:
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        try:
            socket.create_connection((HOST, port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"port {port} never opened")


def standin_calls() -> dict:
    return http_json("GET", service_url("standin") + "/calls")[2]


def calls_for(snapshot: dict, run_id: str) -> list[dict]:
    return [c for c in snapshot["calls"] if c["run_id"] == run_id]


def timed(method: str, url: str, body=None, headers=None, timeout: float = 60.0):
    t0 = time.monotonic()
    status, hdrs, data = http_json(method, url, body, headers, timeout)
    return t0, time.monotonic() - t0, status, hdrs, data


def poll(url: str, give_up_s: float | None = None) -> tuple[list[dict], dict | None]:
    """Poll a job's status, waiting Retry-After between polls, until a terminal status or give_up_s."""
    give_up = time.monotonic() + (give_up_s or SC["poll_give_up_s"])
    polls: list[dict] = []
    while time.monotonic() < give_up:
        time.sleep(CONFIG["jobs"]["retry_after_s"])
        try:
            status, hdrs, body = http_json("GET", url)
        except OSError as err:
            polls.append({"t": time.monotonic(), "http": "connection_error", "error": type(err).__name__})
            continue
        polls.append({"t": time.monotonic(), "http": status, "status": (body or {}).get("status"),
                      "steps_done": (body or {}).get("progress", {}).get("steps_done")})
        if status != 200 or body["status"] in store.TERMINAL:
            return polls, body
    return polls, None


def job_row(stack: Stack, job_id: str) -> dict:
    conn = store.connect(stack.db)
    try:
        return store.get(conn, job_id)
    finally:
        conn.close()


def count_rows(stack: Stack, where: str = "1=1", args: tuple = ()) -> int:
    conn = store.connect(stack.db)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM jobs WHERE {where}", args).fetchone()[0]
    finally:
        conn.close()


def wait_log(stack: Stack, run_id: str, events: set[str], timeout: float = 20.0) -> dict | None:
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        for e in read_log(stack.folder / "sync_api.jsonl"):
            if e.get("run_id") == run_id and e["event"] in events:
                return e
        time.sleep(0.05)
    return None


def log_event(stack: Stack, run_id: str, event: str) -> dict | None:
    return next((e for e in read_log(stack.folder / "sync_api.jsonl")
                 if e.get("run_id") == run_id and e["event"] == event), None)


def r3(x):
    return None if x is None else round(x, 3)


# ---------------------------------------------------------------------------------------------------- scenarios


def s1(folder: pathlib.Path) -> dict:
    with Stack(folder) as st:
        _, a_el, a_st, _, a_body = timed("POST", PROXY + "/analyze", {"document_id": "small"}, {"X-Request-Id": "s1a"})
        _, b_acc, b_st, b_h, b_body = timed("POST", PROXY + "/jobs", {"document_id": "small"})
        b_polls, b_final = poll(PROXY + b_h["Location"])
        b_row = job_row(st, b_body["job_id"])
        _, c_acc, c_st, c_h, c_body = timed("POST", PROXY + "/jobs", {"document_id": "large"})
        c_polls, c_final = poll(PROXY + c_h["Location"])
        c_row = job_row(st, c_body["job_id"])
        snap = standin_calls()
    a_hash = canonical_hash(a_body["result"])
    return {
        "stable": {
            "s1a_status": a_st, "s1a_calls": len(calls_for(snap, "s1a")), "s1a_result_hash": a_hash,
            "s1b_status": b_st, "s1b_location": b_h.get("Location") == f"/jobs/{b_body['job_id']}",
            "s1b_retry_after": b_h.get("Retry-After"), "s1b_final": b_final["status"],
            "s1b_calls": len(calls_for(snap, b_body["job_id"])),
            "s1b_result_hash": canonical_hash(b_final["result"]),
            "s1c_status": c_st, "s1c_final": c_final["status"], "s1c_calls": len(calls_for(snap, c_body["job_id"])),
            "s1c_poll_http_statuses": sorted({p["http"] for p in c_polls}, key=str),
            "s1c_result_hash": canonical_hash(c_final["result"]),
        },
        "timing": {"s1a_response_s": r3(a_el), "s1b_accept_s": r3(b_acc),
                   "s1b_job_s": r3(b_row["finished_at"] - b_row["created_at"]), "s1b_polls": len(b_polls),
                   "s1c_accept_s": r3(c_acc), "s1c_job_s": r3(c_row["finished_at"] - c_row["created_at"]),
                   "s1c_polls": len(c_polls)},
        "detail": {"s1a_body_keys": sorted(a_body), "s1b_202_body": b_body, "s1c_last_poll": c_final["progress"]},
    }


def s2(folder: pathlib.Path) -> dict:
    with Stack(folder) as st:
        t1, el1, st1, _, body1 = timed("POST", PROXY + "/analyze", {"document_id": "large"}, {"X-Request-Id": "s2-1"})
        done1 = wait_log(st, "s2-1", {"completed"})
        wait_log(st, "s2-1", {"response_written"})
        t2, el2, st2, _, body2 = timed("POST", PROXY + "/analyze", {"document_id": "large"}, {"X-Request-Id": "s2-2"})
        done2 = wait_log(st, "s2-2", {"completed"})
        wait_log(st, "s2-2", {"response_written"})
        snap = standin_calls()
        written = [e for e in read_log(st.folder / "sync_api.jsonl") if e["event"] == "response_written"]
    return {
        "stable": {
            "s2_first_status": st1, "s2_first_by": (body1 or {}).get("by"),
            "s2_first_server_completed": done1 is not None,
            "s2_first_completed_after_client_504": done1 is not None and done1["t"] > t1 + el1,
            "s2_first_calls": len(calls_for(snap, "s2-1")),
            "s2_retry_status": st2, "s2_retry_by": (body2 or {}).get("by"),
            "s2_retry_server_completed": done2 is not None,
            "s2_total_calls": len(snap["calls"]),
            "s2_results_received_by_client": sum(1 for s in (st1, st2) if s == 200),
        },
        "timing": {"s2_first_504_s": r3(el1), "s2_first_server_done_s": r3(done1["t"] - t1 if done1 else None),
                   "s2_retry_504_s": r3(el2), "s2_retry_server_done_s": r3(done2["t"] - t2 if done2 else None)},
        "detail": {"server_write_results": [{"run_id": e["run_id"], "ok": e["ok"]} for e in written]},
    }


def s3(folder: pathlib.Path) -> dict:
    deadline = CONFIG["sync"]["s3_deadline_s"]
    with Stack(folder) as st:
        t0, el, status, _, body = timed("POST", PROXY + f"/analyze?deadline={deadline}", {"document_id": "large"},
                                        {"X-Request-Id": "s3"})
        time.sleep(1.0)  # let the call that was in flight at the deadline finish at the stand-in
        snap = standin_calls()
        stopped = log_event(st, "s3", "stopped")
    calls = calls_for(snap, "s3")
    late = [c for c in calls if c["arrived"] > t0 + deadline + TOL["clock_s"]]
    return {
        "stable": {"s3_status": status, "s3_by": body.get("by"), "s3_error": body.get("error"),
                   "s3_completed_steps": body.get("completed_steps"), "s3_stopped_in": body.get("stopped_in"),
                   "s3_fewer_calls_than_full_run": len(calls) < EXPECTED_CALLS["large"],
                   "s3_calls_started_after_deadline": len(late),
                   "s3_server_logged_stop": (stopped or {}).get("reason")},
        "timing": {"s3_response_s": r3(el), "s3_calls": len(calls),
                   "s3_last_call_arrived_s": r3(max(c["arrived"] for c in calls) - t0),
                   "s3_last_call_ended_s": r3(max(c["ended"] for c in calls) - t0)},
        "detail": {},
    }


def raw_post_then_close(port: int, path: str, body: dict, headers: dict, close_after_s: float) -> float:
    """A client that sends a request and hangs up before the answer, like a closed browser tab."""
    payload = json.dumps(body).encode()
    head = (f"POST {path} HTTP/1.0\r\nHost: {HOST}:{port}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(payload)}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n")
    sock = socket.create_connection((HOST, port))
    t0 = time.monotonic()
    sock.sendall(head.encode() + payload)
    time.sleep(close_after_s)
    sock.close()
    return t0


def s4(folder: pathlib.Path) -> dict:
    gone = SC["s4_disconnect_at_s"]
    with Stack(folder) as st:
        _, d_el, d_st, _, d_body = timed("POST", SYNC + "/analyze", {"document_id": "large"}, {"X-Request-Id": "s4d"})
        ta = raw_post_then_close(PORTS["sync_api"], "/analyze", {"document_id": "large"}, {"X-Request-Id": "s4a"}, gone)
        a_done = wait_log(st, "s4a", {"completed", "stopped", "failed"})
        a_written = wait_log(st, "s4a", {"response_written"})
        tb = raw_post_then_close(PORTS["sync_api"], "/analyze?check_disconnect=1", {"document_id": "large"},
                                 {"X-Request-Id": "s4b"}, gone)
        b_done = wait_log(st, "s4b", {"completed", "stopped", "failed"})
        time.sleep(0.5)  # nothing else should arrive for s4b
        _, c_acc, c_st, c_h, c_body = timed("POST", JOBS + "/jobs", {"document_id": "large"})
        # The submitting client's connection closed with the 202. A new client comes back with only the Location.
        _, c_final = poll(JOBS + c_h["Location"])
        snap = standin_calls()
    b_calls = calls_for(snap, "s4b")
    return {
        "stable": {
            "s4d_status": d_st, "s4d_result_hash": canonical_hash(d_body["result"]),
            "s4a_server_outcome": (a_done or {}).get("event"), "s4a_calls": len(calls_for(snap, "s4a")),
            "s4b_server_outcome": (b_done or {}).get("event"), "s4b_reason": (b_done or {}).get("reason"),
            "s4b_stopped_before": (b_done or {}).get("step"), "s4b_completed": (b_done or {}).get("completed"),
            "s4b_calls": len(b_calls), "s4b_calls_per_step": dict(Counter(c["step"] for c in b_calls)),
            "s4c_status": c_st, "s4c_final": (c_final or {}).get("status"),
            "s4c_calls": len(calls_for(snap, c_body["job_id"])),
            "s4c_result_hash": canonical_hash((c_final or {}).get("result")),
        },
        "timing": {"s4d_response_s": r3(d_el), "s4a_server_done_s": r3(a_done["t"] - ta if a_done else None),
                   "s4b_server_stopped_s": r3(b_done["t"] - tb if b_done else None), "s4c_accept_s": r3(c_acc)},
        "detail": {"s4a_response_write_ok": (a_written or {}).get("ok")},
    }


def s5(folder: pathlib.Path) -> dict:
    medium = {"document_id": "medium"}
    with Stack(folder) as st:
        a1 = http_json("POST", PROXY + "/jobs", medium)
        a2 = http_json("POST", PROXY + "/jobs", medium)
        poll(PROXY + a1[1]["Location"])
        poll(PROXY + a2[1]["Location"])
        key = {"Idempotency-Key": "ticket-4471-analyze-1"}
        b1 = http_json("POST", PROXY + "/jobs", medium, key)
        b2 = http_json("POST", PROXY + "/jobs", medium, key)
        poll(PROXY + b1[1]["Location"])
        b3 = http_json("POST", PROXY + "/jobs", medium, key)
        rows_before_c = count_rows(st)
        c = http_json("POST", PROXY + "/jobs", {"document_id": "small"}, key)
        rows_after_c = count_rows(st)
        key2 = {"Idempotency-Key": "ticket-4471-analyze-2"}
        barrier, d = threading.Barrier(2), [None, None]

        def submit(i):
            barrier.wait()
            d[i] = http_json("POST", PROXY + "/jobs", medium, key2)
        threads = [threading.Thread(target=submit, args=(i,)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        poll(PROXY + d[0][1]["Location"])
        snap = standin_calls()
        rows_k = count_rows(st, "idem_key = ?", (key["Idempotency-Key"],))
        rows_k2 = count_rows(st, "idem_key = ?", (key2["Idempotency-Key"],))
    a_ids = [a1[2]["job_id"], a2[2]["job_id"]]
    return {
        "stable": {
            "s5a_statuses": [a1[0], a2[0]], "s5a_distinct_jobs": len(set(a_ids)),
            "s5a_calls": sum(len(calls_for(snap, j)) for j in a_ids),
            "s5b_statuses": [b1[0], b2[0], b3[0]],
            "s5b_same_location": len({b1[1]["Location"], b2[1]["Location"], b3[1]["Location"]}) == 1,
            "s5b_second_marked_duplicate": b2[2]["duplicate"], "s5b_status_at_third_submit": b3[2]["status"],
            "s5b_job_rows_with_key": rows_k, "s5b_calls": len(calls_for(snap, b1[2]["job_id"])),
            "s5c_status": c[0], "s5c_new_rows": rows_after_c - rows_before_c,
            "s5d_statuses": sorted([d[0][0], d[1][0]]), "s5d_same_job": d[0][2]["job_id"] == d[1][2]["job_id"],
            "s5d_job_rows_with_key": rows_k2, "s5d_calls": len(calls_for(snap, d[0][2]["job_id"])),
        },
        "timing": {},
        "detail": {"s5b_status_at_second_submit": b2[2]["status"], "s5c_body": c[2], "s5d_duplicate_flags": sorted([d[0][2]["duplicate"], d[1][2]["duplicate"]])},
    }


def s6(folder: pathlib.Path) -> dict:
    doc = {"document_id": "medium-fault"}
    with Stack(folder) as st:
        a1 = http_json("POST", PROXY + "/analyze", doc, {"X-Request-Id": "s6a-1"})
        a2 = http_json("POST", PROXY + "/analyze", doc, {"X-Request-Id": "s6a-2"})
        b = http_json("POST", PROXY + "/jobs", doc)
        _, b_final = poll(PROXY + b[1]["Location"])
        snap = standin_calls()
        row = job_row(st, b[2]["job_id"])
    sync_calls = calls_for(snap, "s6a-1") + calls_for(snap, "s6a-2")
    return {
        "stable": {
            "s6a_statuses": [a1[0], a2[0]], "s6a_failed_step": a1[2].get("failed_step"),
            "s6a_body_keys": sorted(a1[2]), "s6a_calls_first": len(calls_for(snap, "s6a-1")),
            "s6a_calls_total": len(sync_calls),
            "s6a_calls_per_step": dict(sorted(Counter(c["step"] for c in sync_calls).items())),
            "s6b_status": b[0], "s6b_final": b_final["status"], "s6b_failed_step": b_final.get("failed_step"),
            "s6b_partial_steps": list(b_final.get("partial", {})), "s6b_progress": b_final["progress"],
            "s6b_calls": len(calls_for(snap, b[2]["job_id"])),
        },
        "timing": {"s6b_job_s": r3(row["finished_at"] - row["created_at"])},
        "detail": {"s6a_body": a1[2], "s6b_error": b_final.get("error"), "s6b_partial": b_final.get("partial")},
    }


def s7(folder: pathlib.Path) -> dict:
    stable, timing, detail = {}, {}, {}
    for arm, executor in (("s7a", "inprocess"), ("s7b", "worker")):
        with Stack(folder / executor, executor=executor) as st:
            t0, _, status, hdrs, body = timed("POST", JOBS + "/jobs", {"document_id": "large"})
            time.sleep(max(0.0, t0 + SC["s7_kill_at_s"] - time.monotonic()))
            before = job_row(st, body["job_id"])
            t_kill = time.monotonic()
            st.kill("jobs_api")
            st.start("jobs_api")
            t_up = time.monotonic()
            polls = []
            while time.monotonic() < t0 + SC["s7_poll_until_s"]:
                time.sleep(CONFIG["jobs"]["retry_after_s"])
                try:
                    code, _, pbody = http_json("GET", JOBS + hdrs["Location"])
                    polls.append({"t": r3(time.monotonic() - t0), "http": code, "status": pbody.get("status"),
                                  "steps_done": pbody.get("progress", {}).get("steps_done")})
                except OSError as err:
                    polls.append({"t": r3(time.monotonic() - t0), "http": "connection_error",
                                  "error": type(err).__name__})
            snap = standin_calls()
            row = job_row(st, body["job_id"])
        calls = calls_for(snap, body["job_id"])
        after_kill = [c for c in calls if c["arrived"] > t_kill + TOL["clock_s"]]
        ok_polls = [p for p in polls if p["http"] == 200]
        stable.update({
            f"{arm}_status": status, f"{arm}_final_status": row["status"],
            f"{arm}_poll_statuses_after_restart": sorted({p["status"] for p in ok_polls}),
            f"{arm}_steps_done_changed_after_restart": len({p["steps_done"] for p in ok_polls}) > 1,
            f"{arm}_calls_complete": len(calls) == EXPECTED_CALLS["large"],
            f"{arm}_calls_arrived_after_kill": len(after_kill),
            f"{arm}_result_hash": canonical_hash(row["result"]) if row["result"] else None,
        })
        timing.update({f"{arm}_calls": len(calls), f"{arm}_restart_s": r3(t_up - t_kill),
                       f"{arm}_connection_errors": sum(1 for p in polls if p["http"] == "connection_error")})
        detail.update({f"{arm}_at_kill": {"status": before["status"], "steps_done": len(before["steps"])},
                       f"{arm}_polls": polls})
    return {"stable": stable, "timing": timing, "detail": detail}


def s8(folder: pathlib.Path) -> dict:
    n = SC["s8_requests"]
    with Stack(folder / "sync") as st:
        barrier, results = threading.Barrier(n), [None] * n

        def one(i):
            barrier.wait()
            results[i] = timed("POST", PROXY + "/analyze", {"document_id": "medium"}, {"X-Request-Id": f"s8a-{i}"})
        threads = [threading.Thread(target=one, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        until = time.monotonic() + 30
        while time.monotonic() < until:
            done = [e for e in read_log(st.folder / "sync_api.jsonl") if e["event"] == "completed"]
            if len(done) == n:
                break
            time.sleep(0.1)
        snap_a = standin_calls()
    codes = Counter(r[2] for r in results)
    gave_up = {f"s8a-{i}" for i, r in enumerate(results) if r[2] == 504}
    done_ids = {e["run_id"] for e in done}

    with Stack(folder / "async") as st:
        subs = []
        t_burst = time.monotonic()
        for _ in range(n):
            subs.append(http_json("POST", PROXY + "/jobs", {"document_id": "medium"}))
        burst_s = time.monotonic() - t_burst
        until = time.monotonic() + 30
        accepted = [s[2]["job_id"] for s in subs if s[0] == 202]
        while time.monotonic() < until:
            if count_rows(st, "status IN ('succeeded','failed','cancelled')") == len(accepted):
                break
            time.sleep(0.1)
        rows = [job_row(st, j) for j in accepted]
        snap_b = standin_calls()
        total_rows = count_rows(st)
    return {
        "stable": {
            "s8a_requests": n, "s8a_504_at_least_13": codes.get(504, 0) >= 13,
            "s8a_only_200_or_504": set(codes) <= {200, 504}, "s8a_all_completed_server_side": len(done_ids) == n,
            "s8a_completed_after_504": len(gave_up & done_ids) == len(gave_up),
            "s8a_calls": len(snap_a["calls"]), "s8a_max_in_flight": snap_a["max_in_flight"],
            "s8a_calls_waited": snap_a["max_waiting"] > 0,
            "s8b_statuses": "".join("A" if s[0] == 202 else "R" if s[0] == 429 else "?" for s in subs),
            "s8b_429_retry_after": sorted({s[1].get("Retry-After") for s in subs if s[0] == 429}),
            "s8b_job_rows": total_rows, "s8b_final_statuses": sorted({r["status"] for r in rows}),
            "s8b_calls": len(snap_b["calls"]), "s8b_max_in_flight": snap_b["max_in_flight"],
            "s8b_max_waiting": snap_b["max_waiting"],
        },
        "timing": {
            "s8a_200": codes.get(200, 0), "s8a_504": codes.get(504, 0),
            "s8a_fastest_s": r3(min(r[1] for r in results)), "s8a_slowest_s": r3(max(r[1] for r in results)),
            "s8a_max_waiting_calls": snap_a["max_waiting"], "s8b_burst_s": r3(burst_s),
            "s8b_all_done_s": r3(max(r["finished_at"] for r in rows) - min(r["created_at"] for r in rows)),
            "s8b_longest_queue_wait_s": r3(max(r["started_at"] - r["created_at"] for r in rows)),
        },
        "detail": {},
    }


def s9(folder: pathlib.Path) -> dict:
    with Stack(folder) as st:
        t0, _, status, hdrs, body = timed("POST", PROXY + "/jobs", {"document_id": "large"})
        time.sleep(max(0.0, t0 + SC["s9_cancel_at_s"] - time.monotonic()))
        t_del, del_el, del_status, _, del_body = timed("DELETE", PROXY + hdrs["Location"])
        _, final = poll(PROXY + hdrs["Location"])
        time.sleep(0.3)
        snap = standin_calls()
        row = job_row(st, body["job_id"])
    calls = calls_for(snap, body["job_id"])
    return {
        "stable": {"s9_status": status, "s9_delete_status": del_status, "s9_delete_body_status": del_body["status"],
                   "s9_final": final["status"], "s9_calls": len(calls),
                   "s9_calls_per_step": dict(Counter(c["step"] for c in calls)),
                   "s9_progress": final["progress"], "s9_partial_steps": list(final.get("partial", {}))},
        "timing": {"s9_calls_arrived_after_delete": sum(1 for c in calls if c["arrived"] > t_del),
                   "s9_cancelled_at_s": r3(row["finished_at"] - row["created_at"])},
        "detail": {},
    }


def s10(folder: pathlib.Path) -> dict:
    wait = CONFIG["jobs"]["hybrid_wait_s"]
    with Stack(folder):
        _, a_el, a_st, a_h, a_body = timed("POST", PROXY + f"/jobs?wait={wait}", {"document_id": "small"})
        _, b_el, b_st, b_h, b_body = timed("POST", PROXY + f"/jobs?wait={wait}", {"document_id": "large"})
        _, b_final = poll(PROXY + b_h["Location"])
        snap = standin_calls()
    return {
        "stable": {"s10a_status": a_st, "s10a_job_status": a_body.get("status"),
                   "s10a_result_hash": canonical_hash(a_body.get("result")),
                   "s10b_status": b_st, "s10b_has_location": "Location" in b_h, "s10b_final": b_final["status"],
                   "s10b_calls": len(calls_for(snap, b_body["job_id"]))},
        "timing": {"s10a_response_s": r3(a_el), "s10b_response_s": r3(b_el)},
        "detail": {},
    }


SCENARIOS = {"S1": s1, "S2": s2, "S3": s3, "S4": s4, "S5": s5, "S6": s6, "S7": s7, "S8": s8, "S9": s9, "S10": s10}
EXPECTED_CALLS = {name: expected_calls(doc) for name, doc in DOCUMENTS.items() if "fault" not in doc}
