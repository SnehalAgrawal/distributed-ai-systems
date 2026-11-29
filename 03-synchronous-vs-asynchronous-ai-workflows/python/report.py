"""Check every prediction in PROTOCOL.md against one run's observations.

    python report.py ../runs/<UTC time>                      # writes report.txt next to observations.json
    python report.py ../runs/<UTC time> --negative-control   # two expectations changed on purpose: must FAIL, exit 1
"""

import argparse
import json
import pathlib
import sys

from common import CONFIG, DOCUMENTS
from pipeline import expected_calls, expected_work_s

TOL = CONFIG["tolerances"]
T = {name: expected_work_s(doc) for name, doc in DOCUMENTS.items()}
N = {name: expected_calls(doc) for name, doc in DOCUMENTS.items()}


class Checks:
    def __init__(self):
        self.rows: list[tuple[bool, str, str, object, object]] = []

    def eq(self, cid, what, observed, expected):
        self.rows.append((observed == expected, cid, what, observed, expected))

    def near(self, cid, what, observed, target, tol):
        ok = observed is not None and abs(observed - target) <= tol
        self.rows.append((ok, cid, what, observed, f"{target:.2f} ± {tol}"))

    def below(self, cid, what, observed, limit):
        self.rows.append((observed is not None and observed < limit, cid, what, observed, f"< {limit}"))

    def true(self, cid, what, observed):
        self.rows.append((observed is True, cid, what, observed, True))


def check(obs: dict, negative_control: bool) -> Checks:
    c = Checks()
    tol = TOL["time_s"]
    if "S1" in obs:
        s, t = obs["S1"]["stable"], obs["S1"]["timing"]
        c.eq("S1a", "sync small: status", s["s1a_status"], 200)
        c.near("S1a", "sync small: response time (s)", t["s1a_response_s"], T["small"], tol)
        c.eq("S1a", "sync small: calls", s["s1a_calls"], N["small"])
        c.eq("S1b", "async small: status", s["s1b_status"], 202)
        c.below("S1b", "async small: time to 202 (s)", t["s1b_accept_s"], TOL["accept_s"])
        c.true("S1b", "async small: Location is /jobs/<id>", s["s1b_location"])
        c.eq("S1b", "async small: Retry-After", s["s1b_retry_after"], str(CONFIG["jobs"]["retry_after_s"]))
        c.eq("S1b", "async small: final status", s["s1b_final"], "succeeded")
        c.eq("S1b", "async small: calls", s["s1b_calls"], N["small"])
        c.eq("S1b", "async small: result identical to S1a (hash)", s["s1b_result_hash"], s["s1a_result_hash"])
        c.eq("S1c", "async large: status", s["s1c_status"], 202)
        c.below("S1c", "async large: time to 202 (s)", t["s1c_accept_s"], TOL["accept_s"])
        c.eq("S1c", "async large: final status", s["s1c_final"], "succeeded")
        c.near("S1c", "async large: job duration in the record (s)", t["s1c_job_s"], T["large"], tol)
        c.eq("S1c", "async large: calls", s["s1c_calls"], N["large"])
        c.eq("S1c", "async large: HTTP statuses of every poll through the proxy", s["s1c_poll_http_statuses"], [200])
    if "S2" in obs:
        s, t = obs["S2"]["stable"], obs["S2"]["timing"]
        c.eq("S2", "first attempt: status", s["s2_first_status"], 200 if negative_control else 504)
        c.eq("S2", "first attempt: 504 came from the proxy", s["s2_first_by"], "proxy")
        c.near("S2", "first attempt: time to 504 (s)", t["s2_first_504_s"], CONFIG["proxy"]["idle_timeout_s"], tol)
        c.true("S2", "server completed the pipeline anyway", s["s2_first_server_completed"])
        c.true("S2", "server completed after the client got its 504", s["s2_first_completed_after_client_504"])
        c.near("S2", "server completion time (s)", t["s2_first_server_done_s"], T["large"], tol)
        c.eq("S2", "first attempt: calls", s["s2_first_calls"], N["large"])
        c.eq("S2", "retry: status", s["s2_retry_status"], 504)
        c.eq("S2", "calls after the retry", s["s2_total_calls"], 2 * N["large"])
        c.eq("S2", "results the client received", s["s2_results_received_by_client"], 0)
    if "S3" in obs:
        s, t = obs["S3"]["stable"], obs["S3"]["timing"]
        deadline = CONFIG["sync"]["s3_deadline_s"]
        c.eq("S3", "status", s["s3_status"], 504)
        c.eq("S3", "the 504 came from the app", s["s3_by"], "app")
        c.eq("S3", "error", s["s3_error"], "deadline_exceeded")
        c.near("S3", "response time (s)", t["s3_response_s"], deadline, tol)
        c.below("S3", "response came before the proxy's limit (s)", t["s3_response_s"],
                CONFIG["proxy"]["idle_timeout_s"])
        c.eq("S3", "calls that started after the deadline", s["s3_calls_started_after_deadline"], 0)
        c.true("S3", "fewer calls than a full run (27)", s["s3_fewer_calls_than_full_run"])
    if "S4" in obs:
        s = obs["S4"]["stable"]
        c.eq("S4d", "sync large, direct: status", s["s4d_status"], 200)
        c.eq("S4a", "no disconnect check: server outcome", s["s4a_server_outcome"], "completed")
        c.eq("S4a", "no disconnect check: calls", s["s4a_calls"], N["large"])
        c.eq("S4b", "disconnect check: server outcome", s["s4b_server_outcome"], "stopped")
        c.eq("S4b", "disconnect check: reason", s["s4b_reason"], "client_gone")
        c.eq("S4b", "disconnect check: stopped before", s["s4b_stopped_before"], "classify")
        c.eq("S4b", "disconnect check: calls", s["s4b_calls"], 13)
        c.eq("S4c", "async: status", s["s4c_status"], 202)
        c.eq("S4c", "async: final status for a new client", s["s4c_final"], "succeeded")
        c.eq("S4c", "async: calls", s["s4c_calls"], N["large"])
        c.eq("S4c", "async: result identical to S4d (hash)", s["s4c_result_hash"], s["s4d_result_hash"])
    if "S5" in obs:
        s = obs["S5"]["stable"]
        c.eq("S5a", "no key: statuses", s["s5a_statuses"], [202, 202])
        c.eq("S5a", "no key: distinct jobs", s["s5a_distinct_jobs"], 2)
        c.eq("S5a", "no key: calls", s["s5a_calls"], 2 * N["medium"])
        c.eq("S5b", "same key: statuses", s["s5b_statuses"], [202, 202, 202])
        c.true("S5b", "same key: one Location for all three", s["s5b_same_location"])
        c.eq("S5b", "same key: job rows with the key", s["s5b_job_rows_with_key"], 2 if negative_control else 1)
        c.eq("S5b", "same key: calls", s["s5b_calls"], N["medium"])
        c.eq("S5c", "same key, different body: status", s["s5c_status"], 422)
        c.eq("S5c", "same key, different body: new job rows", s["s5c_new_rows"], 0)
        c.eq("S5d", "concurrent same key: statuses", s["s5d_statuses"], [202, 202])
        c.true("S5d", "concurrent same key: same job", s["s5d_same_job"])
        c.eq("S5d", "concurrent same key: job rows", s["s5d_job_rows_with_key"], 1)
        c.eq("S5d", "concurrent same key: calls", s["s5d_calls"], N["medium"])
    if "S6" in obs:
        s = obs["S6"]["stable"]
        c.eq("S6a", "sync: statuses", s["s6a_statuses"], [502, 502])
        c.eq("S6a", "sync: failed step", s["s6a_failed_step"], "entities")
        c.true("S6a", "sync: no step outputs in the response",
               set(s["s6a_body_keys"]) <= {"error", "by", "failed_step", "detail"})
        c.eq("S6a", "sync: calls, first request", s["s6a_calls_first"], 8)
        c.eq("S6a", "sync: calls after the retry", s["s6a_calls_total"], 16)
        c.eq("S6a", "sync: calls per step after the retry", s["s6a_calls_per_step"],
             {"classify": 2, "entities": 6, "extract": 2, "summarize": 6})
        c.eq("S6b", "async: status", s["s6b_status"], 202)
        c.eq("S6b", "async: final status", s["s6b_final"], "failed")
        c.eq("S6b", "async: failed step", s["s6b_failed_step"], "entities")
        c.eq("S6b", "async: partial results kept", s["s6b_partial_steps"], ["extract", "summarize", "classify"])
        c.eq("S6b", "async: progress", [s["s6b_progress"]["steps_done"], s["s6b_progress"]["steps_total"]], [3, 4])
        c.eq("S6b", "async: calls", s["s6b_calls"], 8)
    if "S7" in obs:
        s = obs["S7"]["stable"]
        c.eq("S7a", "in-process: status", s["s7a_status"], 202)
        c.eq("S7a", "in-process: job status after the restart", s["s7a_poll_statuses_after_restart"], ["running"])
        c.eq("S7a", "in-process: final row status", s["s7a_final_status"], "running")
        c.eq("S7a", "in-process: progress changed after the restart", s["s7a_steps_done_changed_after_restart"],
             False)
        c.eq("S7a", "in-process: calls that arrived after the kill", s["s7a_calls_arrived_after_kill"], 0)
        c.eq("S7a", "in-process: all 27 calls made", s["s7a_calls_complete"], False)
        c.eq("S7b", "worker: status", s["s7b_status"], 202)
        c.eq("S7b", "worker: final status", s["s7b_final_status"], "succeeded")
        c.true("S7b", "worker: all 27 calls made", s["s7b_calls_complete"])
        if "S4" in obs:
            c.eq("S7b", "worker: result identical to S4d (hash)", s["s7b_result_hash"],
                 obs["S4"]["stable"]["s4d_result_hash"])
    if "S8" in obs:
        s = obs["S8"]["stable"]
        cap = CONFIG["jobs"]["queue_cap"]
        n = s["s8a_requests"]
        c.true("S8a", "sync: at least 13 of 24 got the proxy's 504", s["s8a_504_at_least_13"])
        c.true("S8a", "sync: every answer was 200 or 504", s["s8a_only_200_or_504"])
        c.true("S8a", "sync: every request's work completed on the server", s["s8a_all_completed_server_side"])
        c.true("S8a", "sync: including every request that got a 504", s["s8a_completed_after_504"])
        c.eq("S8a", "sync: calls", s["s8a_calls"], n * N["medium"])
        c.true("S8a", "sync: calls waited for a slot in the stand-in", s["s8a_calls_waited"])
        c.eq("S8b", "async: 202 (A) and 429 (R) in order", s["s8b_statuses"], "A" * cap + "R" * (n - cap))
        c.eq("S8b", "async: Retry-After on every 429", s["s8b_429_retry_after"], [str(CONFIG["jobs"]["retry_after_s"])])
        c.eq("S8b", "async: job rows", s["s8b_job_rows"], cap)
        c.eq("S8b", "async: final statuses", s["s8b_final_statuses"], ["succeeded"])
        c.eq("S8b", "async: calls", s["s8b_calls"], cap * N["medium"])
        c.true("S8b", "async: at most 4 calls at once", s["s8b_max_in_flight"] <= CONFIG["model"]["concurrency_cap"])
        c.eq("S8b", "async: calls that waited for a slot", s["s8b_max_waiting"], 0)
    if "S9" in obs:
        s = obs["S9"]["stable"]
        c.eq("S9", "status", s["s9_status"], 202)
        c.eq("S9", "DELETE: status", s["s9_delete_status"], 202)
        c.eq("S9", "DELETE: job status", s["s9_delete_body_status"], "cancel_requested")
        c.eq("S9", "final status", s["s9_final"], "cancelled")
        c.eq("S9", "calls", s["s9_calls"], 13)
        c.eq("S9", "calls per step", s["s9_calls_per_step"], {"extract": 1, "summarize": 12})
        c.eq("S9", "progress", [s["s9_progress"]["steps_done"], s["s9_progress"]["steps_total"]], [2, 5])
    if "S10" in obs:
        s, t = obs["S10"]["stable"], obs["S10"]["timing"]
        c.eq("S10a", "small: status", s["s10a_status"], 200)
        c.eq("S10a", "small: job status in the body", s["s10a_job_status"], "succeeded")
        if "S1" in obs:
            c.eq("S10a", "small: result identical to S1a (hash)", s["s10a_result_hash"],
                 obs["S1"]["stable"]["s1a_result_hash"])
        c.near("S10a", "small: response time (s)", t["s10a_response_s"], T["small"],
               tol + CONFIG["jobs"]["worker_poll_s"])
        c.eq("S10b", "large: status", s["s10b_status"], 202)
        c.true("S10b", "large: Location header", s["s10b_has_location"])
        c.near("S10b", "large: response time (s)", t["s10b_response_s"], CONFIG["jobs"]["hybrid_wait_s"], tol)
        c.eq("S10b", "large: final status", s["s10b_final"], "succeeded")
        c.eq("S10b", "large: calls", s["s10b_calls"], N["large"])
    return c


def render(run: dict, c: Checks, negative_control: bool) -> str:
    env = run["environment"]
    lines = [f"Report for the run started {env['started_utc']} ({', '.join(env['scenarios'])})",
             f"Python {env['python']}, SQLite {env['sqlite']}, {env['platform']}; load average {env['load_average_1m_at_start']}; "
             f"median sleep overshoot {env['sleep_overshoot_median_ms']} ms; code frozen: {env['code_frozen']}",
             "DEVELOPMENT RUN: not reportable" if env.get("dev_run") else "",
             "NEGATIVE CONTROL: two expectations changed on purpose (S2 status, S5b rows)" if negative_control else "",
             ""]
    for ok, cid, what, observed, expected in c.rows:
        lines.append(f"{'PASS' if ok else 'FAIL'}  {cid:<5} {what}: observed {json.dumps(observed)}, "
                     f"expected {json.dumps(expected) if not isinstance(expected, str) else expected}")
    passed = sum(1 for r in c.rows if r[0])
    lines += ["", f"{passed}/{len(c.rows)} checks passed", "", "Measured, not predicted:"]
    for name, o in run["observations"].items():
        if o["timing"]:
            lines.append(f"  {name}: " + ", ".join(f"{k}={v}" for k, v in o["timing"].items()))
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--negative-control", action="store_true")
    args = ap.parse_args()
    run_dir = pathlib.Path(args.run_dir)
    run = json.loads((run_dir / "observations.json").read_text())
    checks = check(run["observations"], args.negative_control)
    text = render(run, checks, args.negative_control)
    (run_dir / ("negative-control.txt" if args.negative_control else "report.txt")).write_text(text)
    print(text)
    sys.exit(0 if all(r[0] for r in checks.rows) else 1)
