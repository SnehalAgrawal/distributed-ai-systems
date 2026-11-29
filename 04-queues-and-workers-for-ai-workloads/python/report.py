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
SC = CONFIG["scenarios"]
T = {name: expected_work_s(doc) for name, doc in DOCUMENTS.items() if "fault" not in doc}
N = {name: expected_calls(doc) for name, doc in DOCUMENTS.items() if "fault" not in doc}
ONE = ["queued", "running", "succeeded"]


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


def one_each(c: Checks, cid: str, pj: dict, calls: int, final: str = "succeeded") -> None:
    c.eq(cid, "each job: broker receives", pj["receives"], [1])
    c.eq(cid, "each job: deliveries", pj["deliveries"], [1])
    c.eq(cid, "each job: executions", pj["executions"], [1])
    c.eq(cid, "each job: model calls", pj["calls"], [calls])
    c.eq(cid, "each job: final status", pj["final"], [final])
    c.eq(cid, "each job: transitions", pj["paths"], [" > ".join(ONE)])


def is_subsequence(needle: list, hay: list) -> bool:
    it = iter(hay)
    return all(any(x == y for y in it) for x in needle)


def check(obs: dict, negative_control: bool) -> Checks:
    c = Checks()
    tol = TOL["time_s"]
    lease = CONFIG["broker"]["visibility_timeout_s"]

    if "Q1" in obs:
        s, t = obs["Q1"]["stable"], obs["Q1"]["timing"]
        c.eq("Q1", "every submit: status", s["statuses"], [202])
        c.true("Q1", f"every submit answered within {TOL['accept_s']} s", s["accepted_under_limit"])
        c.true("Q1", "every Location is /jobs/<id>", s["locations_ok"])
        c.eq("Q1", "Retry-After", s["retry_after"], [str(CONFIG["jobs"]["retry_after_s"])])
        one_each(c, "Q1", s["per_job"], N["medium"])
        c.eq("Q1", "total model calls", s["total_calls"], SC["q1_jobs"] * N["medium"])
        c.true("Q1", "never more than 2 jobs running at once", s["max_running_at_once"] <= 2)
        c.eq("Q1", "polled job: statuses seen, in order", s["polled_statuses"], ONE)
        c.eq("Q1", "source queue at the end [visible, in flight]", s["end_queue"], [0, 0])
        c.eq("Q1", "dead-letter queue at the end", s["end_dlq_total"], 0)

    if "Q2" in obs:
        s = obs["Q2"]["stable"]
        for arm in ("q2a", "q2b"):
            one_each(c, arm.upper(), s[arm]["per_job"], N["medium"])
            c.eq(arm.upper(), "total model calls", s[arm]["total_calls"], SC["q2_jobs"] * N["medium"])
        c.eq("Q2a", "workers that executed at least one job", s["q2a"]["workers_that_executed"], ["W1", "W2", "W3"])
        c.true("Q2a", "stand-in never held more than 3 calls", s["q2a"]["standin_max_in_flight_le_3"])
        c.eq("Q2a", "a call waited for a stand-in slot", s["q2a"]["standin_calls_waited"], False)
        c.true("Q2", "Q2a's completion time under half of Q2b's", s["q2a_under_half_of_q2b"])

    if "Q3" in obs:
        s, t = obs["Q3"]["stable"], obs["Q3"]["timing"]
        a, b, d = s["q3a"], s["q3b"], s["q3c"]
        c.eq("Q3a", "broker receives", a["broker_receives"], 3)
        c.eq("Q3a", "deliveries", a["deliveries"], 3)
        c.eq("Q3a", "executions", a["executions"], 3)
        c.eq("Q3a", "model calls", a["calls"], 3 * N["large"])
        c.eq("Q3a", "dead-letter moves", a["dead_letter_moves"], 1)
        c.near("Q3a", "first execution's write (s after submit)", t["q3a_first_write_s"], T["large"], tol)
        c.true("Q3a", "first write before the dead-letter move", a["first_write_before_move"])
        c.eq("Q3a", "reconciler found the job", a["reconciler_saw_status"], "succeeded")
        c.eq("Q3a", "accepted result writes", a["accepted_result_writes"], 3)
        c.eq("Q3a", "final status", a["final"], "succeeded")
        c.eq("Q3a", "stored result from execution", a["result_execution"], 3)
        c.true("Q3a", "stored result's sample tag matches execution 3", a["result_tag_matches"])
        c.true(
            "Q3a", "client saw succeeded with at least 2 different results", a["distinct_results_seen_by_client_ge_2"]
        )
        c.eq("Q3a", "acknowledgements accepted", a["acks"]["accepted"], 0)
        c.eq(
            "Q3a",
            "acknowledgements refused",
            a["acks"]["refused"],
            ["message_not_found", "message_not_found", "receipt_not_current"],
        )
        c.eq("Q3b", "broker receives", b["broker_receives"], 3)
        c.eq("Q3b", "deliveries", b["deliveries"], 3)
        c.eq("Q3b", "executions", b["executions"], 3)
        c.eq("Q3b", "dead-letter moves", b["dead_letter_moves"], 1)
        c.eq("Q3b", "calls started after their execution was superseded", b["calls_after_superseded"], 0)
        c.true("Q3b", "each execution made fewer than 27 calls", b["each_execution_under_27"])
        c.true("Q3b", "all executions together made fewer than 27 calls", b["total_calls_under_27"])
        c.eq("Q3b", "accepted result writes", b["accepted_result_writes"], 0)
        c.eq("Q3b", "final status / failure kind", [b["final"], b["failure_kind"]], ["failed", "dead_lettered"])
        c.eq("Q3b", "stored result", b["result_execution"], None)
        c.eq("Q3c", "broker receives", d["broker_receives"], 1)
        c.eq("Q3c", "deliveries", d["deliveries"], 1)
        c.eq("Q3c", "executions", d["executions"], 1)
        c.eq("Q3c", "model calls", d["calls"], N["large"])
        c.near("Q3c", "job succeeded (s after submit)", t["q3c_job_s"], T["large"], tol)
        c.eq("Q3c", "final status", d["final"], "succeeded")
        c.eq("Q3c", "acknowledgements accepted", d["acks"]["accepted"], 1)
        c.eq("Q3c", "dead-letter queue", [d["dead_letter_moves"], d["dlq_total"]], [0, 0])

    if "Q4" in obs:
        s, t = obs["Q4"]["stable"], obs["Q4"]["timing"]
        a, b = s["q4a"], s["q4b"]
        c.eq("Q4a", "W1 calls after the kill", a["w1_calls_after_kill"], 0)
        c.true("Q4a", "W1 made fewer than 27 calls", a["w1_calls_under_27"])
        c.eq("Q4a", "polls between the kill and W2's claim", a["polls_between_kill_and_w2_claim"], ["running"])
        c.true("Q4a", "progress unchanged between the kill and W2's claim", a["progress_frozen_between"])
        c.near("Q4a", "W2's receive minus W1's lease expiry (s)", t["q4a_w2_receive_minus_expiry_s"], 0.0, tol)
        c.eq("Q4a", "execution 2's calls", a["w2_execution_calls"], N["large"])
        c.true("Q4a", "total calls = W1's calls + 27", a["total_is_w1_plus_27"])
        c.eq("Q4a", "final status / result from execution", [a["final"], a["result_execution"]], ["succeeded", 2])
        c.near("Q4a", "succeeded after W2's claim (s)", t["q4a_done_minus_w2_claim_s"], T["large"], tol)
        c.eq(
            "Q4a",
            "[receives, deliveries, executions]",
            [a["broker_receives"], a["deliveries"], a["executions"]],
            [2, 2, 2],
        )
        c.eq("Q4a", "acknowledgements accepted", a["acks"]["accepted"], 1)
        c.eq("Q4a", "dead-letter queue", a["dlq_total"], 0)
        c.eq("Q4b", "acknowledged on receipt", b["acks"]["accepted"], 1)
        c.eq("Q4b", "queue after the kill [visible, in flight, total]", b["queue_after"], [0, 0, 0])
        c.eq("Q4b", "W2 deliveries", b["w2_deliveries"], 0)
        c.eq("Q4b", "[receives, executions]", [b["broker_receives"], b["executions"]], [1, 1])
        c.true("Q4b", "W1 made fewer than 27 calls", b["w1_calls_under_27"])
        c.eq("Q4b", "polls after the kill, until 15 s", b["polls_after_kill"], ["running"])
        c.eq("Q4b", "progress changed after the kill", b["steps_done_changed_after_kill"], False)
        c.eq("Q4b", "status at 15 s", b["final"], "succeeded" if negative_control else "running")

    if "Q5" in obs:
        s, t = obs["Q5"]["stable"], obs["Q5"]["timing"]
        a, b = s["q5a"], s["q5b"]
        for cid, row in (("Q5a", a), ("Q5b", b)):
            c.eq(cid, "W1 exited after storing (injected crash)", row["w1_exit_code"], 3)
            c.near(
                cid,
                "W2's receive minus W1's lease expiry (s)",
                t[f"{cid.lower()}_w2_receive_minus_w1_expiry_s"],
                0.0,
                tol,
            )
            c.eq(cid, "[receives, deliveries]", [row["broker_receives"], row["deliveries"]], [2, 2])
        c.eq("Q5a", "W2's outcome", a["w2_outcome"], "already_done")
        c.eq("Q5a", "W2's model calls", a["w2_calls"], 0)
        c.eq("Q5a", "acknowledgements accepted (W2's)", a["acks"]["accepted"], 1)
        c.eq("Q5a", "executions", a["executions"], 1)
        c.eq("Q5a", "model calls", a["calls"], 2 * N["medium"] if negative_control else N["medium"])
        c.eq("Q5a", "transitions", a["path"], ONE)
        c.eq("Q5a", "stored result from execution", a["result_execution"], 1)
        c.true("Q5a", "stored result's sample tag matches execution 1", a["result_tag_matches"])
        c.eq("Q5a", "different results seen while succeeded", a["distinct_results_seen"], 1)
        c.eq("Q5b", "executions", b["executions"], 2)
        c.eq("Q5b", "model calls", b["calls"], 2 * N["medium"])
        c.eq("Q5b", "transitions", b["path"], ["queued", "running", "succeeded", "running", "succeeded"])
        c.eq("Q5b", "stored result from execution", b["result_execution"], 2)
        c.true(
            "Q5b",
            "client saw succeeded, running, succeeded",
            is_subsequence(["succeeded", "running", "succeeded"], b["polled_statuses"]),
        )

    if "Q6" in obs:
        s, t = obs["Q6"]["stable"], obs["Q6"]["timing"]
        for cid in ("Q6a", "Q6b", "Q6c"):
            row = s[cid.lower()]
            c.true(cid, "W2 claimed before W1 resumed", row["w2_claimed_before_resume"])
            c.near(
                cid,
                "W2's receive minus W1's lease expiry (s)",
                t[f"{cid.lower()}_w2_receive_minus_w1_expiry_s"],
                0.0,
                tol,
            )
            if cid == "Q6a":  # predicted for Q6a only; recorded (not checked) for Q6b and Q6c
                c.eq(cid, "W1's heartbeat after resuming", row["w1_heartbeat_refused"], ["receipt_not_current"])
            c.eq(cid, "W1's calls started after resuming", row["w1_calls_started_after_resume"], 0)
            c.eq(cid, "final status / result from execution", [row["final"], row["result_execution"]], ["succeeded", 2])
            c.true(cid, "stored result's sample tag matches execution 2", row["result_tag_matches"])
            c.eq(cid, "[deliveries, executions]", [row["deliveries"], row["executions"]], [2, 2])
        a, b, d = s["q6a"], s["q6b"], s["q6c"]
        c.true("Q6a", "W1 stopped (superseded or lease_lost)", a["w1_outcome_is_stop"])
        c.eq("Q6a", "W1's writes to the job record after resuming", a["w1_job_writes_after_resume"], 0)
        c.eq("Q6a", "W1's deletes", a["w1_deletes"], 0)
        c.eq("Q6a", "execution 2's calls", a["execution_2_calls"], N["large"])
        c.true("Q6a", "execution 1 made fewer than 27 calls", a["execution_1_under_27"])
        c.eq("Q6b", "W1's outcome", b["w1_outcome"], "write_refused")
        c.eq("Q6b", "result writes (actor, accepted)", b["result_writes"], [["W1", False], ["W2", True]])
        c.eq("Q6b", "acknowledgements (W1 deletes nothing)", b["acks"], {"accepted": 1, "refused": []})
        c.eq(
            "Q6b",
            "[execution 1 calls, execution 2 calls]",
            [b["execution_1_calls"], b["execution_2_calls"]],
            [N["medium"], N["medium"]],
        )
        c.eq("Q6c", "result writes (actor, accepted)", d["result_writes"], [["W1", True], ["W2", True]])
        c.eq("Q6c", "acknowledgements", d["acks"], {"accepted": 1, "refused": ["receipt_not_current"]})
        c.eq("Q6c", "results seen while succeeded, in order (execution)", d["results_seen_in_order"], [1, 2])
        c.eq(
            "Q6c",
            "[execution 1 calls, execution 2 calls]",
            [d["execution_1_calls"], d["execution_2_calls"]],
            [N["medium"], N["medium"]],
        )

    if "Q7" in obs:
        s, t = obs["Q7"]["stable"], obs["Q7"]["timing"]
        c.eq(
            "Q7",
            "[receives, deliveries, executions]",
            [s["broker_receives"], s["deliveries"], s["executions"]],
            [2, 2, 2],
        )
        c.eq("Q7", "model calls", s["calls"], 1 + N["medium"])
        c.eq("Q7", "call statuses", s["call_statuses"], {"200": N["medium"], "429": 1})
        c.eq("Q7", "transitions", s["path"], ["queued", "running", "queued", "running", "succeeded"])
        c.eq("Q7", "delivery outcomes", s["outcomes"], ["retry_delayed", "executed"])
        c.near("Q7", "second receive after the failure (s)", t["q7_second_receive_minus_failure_s"], 1.0, tol)
        c.eq("Q7", "final status", s["final"], "succeeded")
        c.eq("Q7", "view: attempts", s["view_attempts"], 2)
        c.true("Q7", "view: last error names the 429", s["last_error_names_429"])
        c.eq("Q7", "dead-letter queue", s["dlq_total"], 0)

    if "Q8" in obs:
        s = obs["Q8"]["stable"]
        c.eq(
            "Q8",
            "[receives, deliveries, executions, calls] after a 5 s watch",
            [s["broker_receives"], s["deliveries"], s["executions"], s["calls"]],
            [1, 1, 1, 1],
        )
        c.eq("Q8", "call status", s["call_statuses"], [400])
        c.eq("Q8", "final status / failure kind", [s["final"], s["failure_kind"]], ["failed", "permanent"])
        c.true("Q8", "failed within 1 s of the submit", s["failed_within_1s"])
        c.eq("Q8", "delivery outcome", s["outcomes"], ["failed_permanent"])
        c.eq("Q8", "acknowledgements accepted", s["acks"]["accepted"], 1)
        c.eq("Q8", "transitions", s["path"], ["queued", "running", "failed"])
        c.eq("Q8", "dead-letter queue", s["dlq_total"], 0)

    if "Q9" in obs:
        s, t = obs["Q9"]["stable"], obs["Q9"]["timing"]
        a, b = s["q9a"], s["q9b"]
        c.eq(
            "Q9a",
            "[receives, deliveries, executions]",
            [a["broker_receives"], a["deliveries"], a["executions"]],
            [3, 3, 3],
        )
        c.eq("Q9a", "model calls", a["calls"], 9)
        c.eq("Q9a", "delivery outcomes", a["outcomes"], ["failed_unexpected"] * 3)
        c.eq("Q9a", "dead-letter moves", a["dead_letter_moves"], 1)
        c.near("Q9a", "dead-letter move (s after submit)", t["q9a_dead_letter_move_s"], 3 * lease, tol)
        c.eq("Q9a", "final status / failure kind", [a["final"], a["failure_kind"]], ["failed", "dead_lettered"])
        c.true("Q9a", "last error kept (the validation error)", a["last_error_is_validation"])
        c.eq(
            "Q9a",
            "dead-letter record",
            a["dead_letter_record"],
            {"source_receive_count": 3, "deliveries": 3, "executions": 3, "status_at_reconcile": "queued"},
        )
        c.eq("Q9a", "queues at the end [source, dead-letter]", a["queues_empty_at_end"], [0, 0])
        c.eq(
            "Q9b",
            "[receives, executions, calls] in 13.5 s",
            [b["broker_receives"], b["executions"], b["calls"]],
            [5, 5, 15],
        )
        c.eq("Q9b", "status at 13.5 s", b["status_at_end"], "queued")
        c.eq("Q9b", "dead-letter moves", b["dead_letter_moves"], 0)

    if "Q10" in obs:
        s = obs["Q10"]["stable"]
        cap = CONFIG["jobs"]["queue_cap"]
        c.eq("Q10", "submits (A = 202, R = 429)", s["submit_statuses"], "A" * cap + "R" * (SC["q10_submissions"] - cap))
        c.eq("Q10", "Retry-After on 429", s["retry_after_on_429"], ["1"])
        c.eq("Q10", "[job rows, messages sent]", [s["job_rows"], s["messages_sent"]], [cap, cap])
        a5 = s["at_5s"]
        c.eq("Q10", "at 5 s: [visible, in flight]", [a5["visible"], a5["in_flight"]], [cap, 0])
        c.eq("Q10", "at 5 s: job statuses", a5["job_statuses"], ["queued"])
        c.eq("Q10", "at 5 s: model calls", a5["calls"], 0)
        c.true("Q10", "at 5 s: oldest message at least 5 - tol s old", a5["oldest_age_ok"])
        c.eq(
            "Q10",
            "status poll while no worker runs [HTTP, status, Retry-After]",
            s["status_poll_while_absent"],
            [200, "queued", "1"],
        )
        one_each(c, "Q10", s["per_job"], N["small"])
        c.eq("Q10", "total model calls", s["total_calls"], cap * N["small"])

    if "Q11" in obs:
        s = obs["Q11"]["stable"]
        c.eq("Q11", "first submit (the API exits between insert and send)", s["first_submit"], "connection_error")
        c.eq("Q11", "API exit code (injected)", s["api_exit_code"], 3)
        c.eq("Q11", "retry with the same key [status, duplicate]", s["retry"], [202, True])
        c.eq("Q11", "job rows with the key", s["rows_with_key"], 1)
        c.eq("Q11", "orphan: statuses polled for 6 s", s["orphan_polls"], ["queued"])
        c.eq(
            "Q11",
            "orphan: [broker events, calls, deliveries]",
            [s["orphan_broker_events"], s["orphan_calls"], s["orphan_deliveries"]],
            [0, 0, 0],
        )
        c.eq("Q11", "new job without a key [submit, final, calls]", s["fresh"], [202, "succeeded", N["small"]])
        c.eq("Q11", "active jobs after the new job finished (the orphan)", s["active_jobs_after"], 1)

    if "Q12" in obs:  # PROTOCOL-ADDENDUM-2.md
        s, t = obs["Q12"]["stable"], obs["Q12"]["timing"]
        cancel_path = ["queued", "running", "cancel_requested", "cancelled"]
        expected_outcomes = {
            "q12a": [["W1", "cancelled"]],
            "q12b": [["W1", None], ["W2", "cancelled"]],
            "q12c": [["W2", "cancelled"]],  # W1's outcome is checked as "a stop" below
        }
        for arm in ("q12a", "q12b", "q12c"):
            cid, row = arm.capitalize(), s[arm]
            c.eq(cid, "DELETE answers [status, job status]", row["delete"], [202, "cancel_requested"])
            c.eq(cid, "final status", row["final"], "cancelled")
            c.eq(cid, "transitions", row["path"], cancel_path)
            c.eq(cid, "cancelled written by", row["cancelled_by"], "W1" if arm == "q12a" else "W2")
            c.eq(cid, "executions", row["executions"], 1)
            c.true(cid, "model calls fewer than 27", row["calls_under_27"])
            c.eq(cid, "deliveries", row["deliveries"], 1 if arm == "q12a" else 2)
            c.eq(cid, "delivery outcomes [worker, outcome]", row["outcomes"], expected_outcomes[arm])
            c.eq(cid, "[queue, dead-letter queue] messages left", [row["queue_total"], row["dlq_total"]], [0, 0])
            c.eq(cid, "active jobs afterwards", row["active_jobs_after"], 0)
            if arm != "q12a":
                c.eq(cid, "W2's model calls", row["w2_calls"], 0)
                c.near(
                    cid, "W2's receive minus W1's lease expiry (s)", t[f"{arm}_w2_receive_minus_w1_expiry_s"], 0.0, tol
                )
        c12 = s["q12c"]
        c.true("Q12c", "W1 stopped (superseded or lease_lost)", c12["w1_outcome_is_stop"])
        c.eq("Q12c", "calls W1 started after resuming", c12["w1_calls_started_after_resume"], 0)
        c.eq("Q12c", "W1's job writes after resuming", c12["w1_job_writes_after_resume"], 0)
        c.eq("Q12c", "W1's step writes after resuming", c12["w1_step_writes_after_resume"], 0)
    return c


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--negative-control", action="store_true")
    args = ap.parse_args()
    run_dir = pathlib.Path(args.run_dir)
    data = json.loads((run_dir / "observations.json").read_text())
    env = data["environment"]
    c = check(data["observations"], args.negative_control)
    lines = [
        f"Run {env['started_utc']} .. {env['finished_utc']}",
        f"Python {env['python']}, SQLite {env['sqlite']}, {env['platform']} ({env['machine']})",
        f"Load average (1 min) at start {env['load_average_1m_at_start']}; median sleep overshoot "
        f"{env['sleep_overshoot_median_ms']} ms; inputs frozen {env['inputs_frozen_at']}; "
        f"code frozen {env['code_frozen']}; development run {env['dev_run']}",
        f"Process tracebacks: {env['process_tracebacks'] or 'none'}",
        "NEGATIVE CONTROL: Q5a expects 16 calls and Q4b expects succeeded, on purpose" if args.negative_control else "",
        "",
    ]
    for ok, cid, what, observed, expected in c.rows:
        lines.append(
            f"{'PASS' if ok else 'FAIL'}  {cid:5} {what}: {json.dumps(observed)}"
            + ("" if ok else f"   (expected {expected})")
        )
    passed = sum(1 for r in c.rows if r[0])
    valid = not env["process_tracebacks"]
    lines += ["", f"{passed}/{len(c.rows)} checks passed" + ("" if valid else "; INVALID RUN: a process traceback")]
    text = "\n".join(lines) + "\n"
    out = run_dir / ("negative-control.txt" if args.negative_control else "report.txt")
    out.write_text(text)
    print(text)
    sys.exit(0 if passed == len(c.rows) and valid else 1)
