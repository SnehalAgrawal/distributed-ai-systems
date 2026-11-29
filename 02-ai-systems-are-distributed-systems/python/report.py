"""Check one run against PROTOCOL.md's predictions: python report.py ../runs/<stamp> [--negative-control]

Prints and saves runs/<stamp>/report.txt in three parts:
- validity: both freezes, the calibration, the environment;
- a stable section: the PASS/FAIL line of every prediction, and counts that don't depend on timing (states,
  attempts, error categories, refunds held, generations served). Compared across runs by SHA-256 (compare.py);
- measurements, which vary from run to run: reply times, queue waits, E9's counts.
Exits 1 if any prediction fails, 2 if every prediction passes but the run is invalid (freeze, calibration, a
traceback), and 0 for a valid run where everything passed.

--negative-control changes two expectations on purpose (E8a expects 1 refund held; E7b expects 2 generations).
Both must then FAIL and the exit status must be 1.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from shared.config import load_config

CONFIG = load_config()
TOL = CONFIG["tolerances"]["timing_s"]
CAL = CONFIG["calibration"]


def cats(calls):
    return ",".join(calls) if calls else "none"


def evaluate(obs, negative=False):
    E = obs["experiments"]
    stable, meas = [], []

    def check(pid, title, ok, detail=""):
        stable.append(f"{'PASS' if ok else 'FAIL'} {pid} {title}" + (f" | {detail}" if detail else ""))

    def p0(name, p):
        check(
            "P0",
            f"{name}: every service exited 0 after SIGTERM, no question text in any log",
            p["all_exit_0"] and not p["question_text_in_logs"],
            f"exits {[c for _, c in p['exits']]}, leaks {len(p['question_text_in_logs'])}",
        )

    if "E1" in E:
        e = E["E1"]
        a, r = e["ask"], e["refund"]
        check(
            "P1.1",
            "E1 ask answered with '5 to 10 business days'; its request id in app, model, retrieval logs only",
            a["state"] == "answered" and a["has_answer_text"] and a["services"] == ["app", "model", "retrieval"],
            f"state {a['state']}, services {a['services']}",
        )
        check(
            "P1.2",
            "E1 refund refunded on PAY-5006; its request id in app, model, payments logs; payments holds 1",
            r["state"] == "refunded"
            and r["charge"] == "PAY-5006"
            and r["services"] == ["app", "model", "payments"]
            and r["payments_holds"] == 1,
            f"state {r['state']}, charge {r['charge']}, services {r['services']}, holds {r['payments_holds']}",
        )
        check(
            "P1.3",
            "E1 no model reply client_gone; one attempt per dependency call",
            e["model_client_gone"] == 0 and e["max_attempt"] == 1,
            f"client_gone {e['model_client_gone']}, max attempt {e['max_attempt']}, calls {e['dependency_calls']}",
        )
        p0("E1", e["p0"])
        meas.append(f"E1 reply s: ask {a['client_s']:.4f}, refund {r['client_s']:.4f}")

    if "E2" in E:
        e = E["E2"]
        a = e["ask"]
        check(
            "P2",
            "E2 model stopped: degraded, lists 'Duplicate charges', model 3 x refused, retrieval 1 ok",
            a["state"] == "degraded"
            and "Duplicate charges" in a["source_titles"]
            and e["model_calls"] == ["connection_refused"] * 3
            and e["retrieval_calls"] == ["ok"],
            f"state {a['state']}, model {cats(e['model_calls'])}, retrieval {cats(e['retrieval_calls'])}",
        )
        check("P2t", "E2 reply in under 1.0 s (a refused connection fails fast)", a["client_s"] < 1.0)
        p0("E2", e["p0"])
        meas.append(f"E2 reply s: {a['client_s']:.4f}")

    if "E3" in E:
        e = E["E3"]
        check(
            "P3.1",
            "E3 retrieval stopped: handed_over, retrieval 2 x refused, model served 0 generations",
            e["ask"]["state"] == "handed_over"
            and e["retrieval_calls"] == ["connection_refused"] * 2
            and e["model_generate_served"] == 0,
            f"state {e['ask']['state']}, retrieval {cats(e['retrieval_calls'])}, "
            f"generations {e['model_generate_served']}",
        )
        check(
            "P3.2",
            "E3 refund refunded while retrieval is down; payments holds 1",
            e["refund_state"] == "refunded" and e["payments_holds"] == 1,
            f"state {e['refund_state']}, holds {e['payments_holds']}",
        )
        p0("E3", e["p0"])
        meas.append(f"E3 reply s: {e['ask']['client_s']:.4f}")

    if "E4" in E:
        e = E["E4"]
        a, gens = e["ask"], e["generations"]
        last_ok = (bool(e["model_calls"]) and e["model_calls"][-1] == "timeout") or bool(e["skipped_by_deadline"])
        check(
            "P4.1",
            "E4 model slow 3.0 s: degraded, 3 model attempts, none ok, the last timeout or deadline",
            a["state"] == "degraded" and len(e["model_calls"]) == 3 and "ok" not in e["model_calls"] and last_ok,
            f"state {a['state']}, model {cats(e['model_calls'])}, skipped {e['skipped_by_deadline']}",
        )
        check("P4.1t", f"E4 reply within 2.5 s +/- {TOL} s (the deadline)", abs(a["client_s"] - 2.5) <= TOL)
        check(
            "P4.2",
            "E4 model served 3 generations, all client_gone, all finished after the app replied",
            len(gens) == 3 and all(g["client_gone"] for g in gens) and all(g["after_reply_s"] > 0 for g in gens),
            f"generations {len(gens)}, client_gone {sum(1 for g in gens if g['client_gone'])}",
        )
        third = [g for g in gens if g["attempt"] == 3]
        check(
            "P4.3",
            "E4 the third attempt waited at least 0.4 s for a slot held by abandoned generations",
            bool(third) and third[0]["queue_wait_ms"] >= 400,
        )
        p0("E4", e["p0"])
        meas.append(f"E4 reply s: {a['client_s']:.4f}; attempt timeouts s: {e['model_timeouts_s']}")
        meas.append(
            "E4 generations finished after the reply, s: " + ", ".join(f"{g['after_reply_s']:.3f}" for g in gens)
        )
        meas.append(f"E4 third attempt's queue wait ms: {third[0]['queue_wait_ms'] if third else 'none'}")

    if "E5" in E:
        e = E["E5"]
        check(
            "P5",
            "E5 two 503s then ok: answered, model 5xx,5xx,ok, backoffs 100 and 200 ms",
            e["ask"]["state"] == "answered"
            and e["model_calls"] == ["http_5xx", "http_5xx", "ok"]
            and e["backoffs_ms"] == [100.0, 200.0],
            f"state {e['ask']['state']}, model {cats(e['model_calls'])}, backoffs {e['backoffs_ms']}",
        )
        check("P5t", "E5 reply in under 1.0 s", e["ask"]["client_s"] < 1.0)
        p0("E5", e["p0"])
        meas.append(f"E5 reply s: {e['ask']['client_s']:.4f}")

    if "E6" in E:
        e = E["E6"]
        check(
            "P6",
            "E6 503 every time: degraded, model 3 x 5xx, the model served exactly 3",
            e["ask"]["state"] == "degraded"
            and e["model_calls"] == ["http_5xx"] * 3
            and e["model_generate_served"] == 3,
            f"state {e['ask']['state']}, model {cats(e['model_calls'])}, served {e['model_generate_served']}",
        )
        check("P6t", "E6 reply in under 1.0 s", e["ask"]["client_s"] < 1.0)
        p0("E6", e["p0"])
        meas.append(f"E6 reply s: {e['ask']['client_s']:.4f}")

    if "E7" in E:
        a, b, c = E["E7"]["E7a"], E["E7"]["E7b"], E["E7"]["E7c"]
        check(
            "P7a",
            "E7a no key: 2 requests held, both answered, 2 generations, wordings differ, "
            "the first answered although its client timed out",
            a["requests_held"] == 2
            and a["states"] == ["answered", "answered"]
            and a["model_generate_served"] == 2
            and a["answers_differ"]
            and a["sends"][0]["category"] == "timeout",
            f"held {a['requests_held']}, states {a['states']}, generations {a['model_generate_served']}, "
            f"first send {a['sends'][0]['category']}",
        )
        expected_generations = 2 if negative else 1
        n409 = sum(1 for s in b["sends"] if s["status"] == 409)
        check(
            "P7b",
            f"E7b key: >=1 409, final 200 replayed with the first request id, 1 request held, "
            f"{expected_generations} generation(s)",
            n409 >= 1
            and b["final_status"] == 200
            and b["final_replayed"] == "true"
            and b["final_request_id"] == "e7b-send-1"
            and b["requests_held"] == 1
            and b["model_generate_served"] == expected_generations,
            f"409s {n409}, final {b['final_status']} replayed {b['final_replayed']} id {b['final_request_id']}, "
            f"held {b['requests_held']}, generations {b['model_generate_served']}",
        )
        check(
            "P7c",
            "E7c same key, other question: 422 idempotency_key_reused, no new generation",
            c["status"] == 422 and c["error"] == "idempotency_key_reused" and c["new_model_calls"] == 0,
            f"{c['status']} {c['error']}, new generations {c['new_model_calls']}",
        )
        p0("E7a", a["p0"])
        p0("E7b/c", c["p0"])
        meas.append(f"E7a send s: {a['sends'][0]['client_s']:.4f}, {a['sends'][1]['client_s']:.4f}")
        meas.append(f"E7b sends: {len(b['sends'])}")

    if "E8" in E:
        rows = E["E8"]

        def outcomes(r):
            return [a["category"] or a["outcome"] for a in r["attempts"]]

        expect_a = 1 if negative else 2
        expectations = {
            "E8a": (
                f"naive, no check, reset: attempts reset,ok; refunded; payments holds {expect_a} on PAY-5006",
                lambda r: (
                    outcomes(r) == ["connection_reset", "ok"]
                    and r["state"] == "refunded"
                    and r["payments_holds"] == expect_a
                    and set(r["refund_charges"]) == {"PAY-5006"}
                ),
            ),
            "E8b": (
                "naive, check on, reset: attempts reset,409 exceeds_refundable; app rejected; payments holds 1",
                lambda r: (
                    outcomes(r) == ["connection_reset", "http_4xx"]
                    and r["attempts"][1]["status"] == 409
                    and r["attempts"][1]["error"] == "exceeds_refundable"
                    and r["state"] == "rejected"
                    and r["payments_holds"] == 1
                ),
            ),
            "E8c": (
                "key per attempt, no check, reset: 2 attempts, 2 different keys; refunded; payments holds 2",
                lambda r: (
                    len(r["attempts"]) == 2
                    and None not in {a["key"] for a in r["attempts"]}
                    and len({a["key"] for a in r["attempts"]}) == 2
                    and r["state"] == "refunded"
                    and r["payments_holds"] == 2
                ),
            ),
            "E8d": (
                "safe, reset: attempts reset,ok replayed; refunded; payments holds 1",
                lambda r: (
                    outcomes(r) == ["connection_reset", "ok"]
                    and r["attempts"][1]["replayed"] is True
                    and r["state"] == "refunded"
                    and r["payments_holds"] == 1
                ),
            ),
            "E8e": (
                "safe, commit then delay: attempts timeout,ok replayed; refunded; payments holds 1",
                lambda r: (
                    outcomes(r) == ["timeout", "ok"]
                    and r["attempts"][1]["replayed"] is True
                    and r["state"] == "refunded"
                    and r["payments_holds"] == 1
                ),
            ),
            "E8f": (
                "lookup only, reset: 1 attempt; the lookup finds it; refunded; payments holds 1",
                lambda r: (
                    outcomes(r) == ["connection_reset"]
                    and r["lookups"] == [1]
                    and r["resolved_by"] == "lookup"
                    and r["state"] == "refunded"
                    and r["payments_holds"] == 1
                ),
            ),
            "E8g": (
                "redecide, reset: 2 attempts, 2 decisions; payments holds 2, on PAY-5006 and PAY-5007",
                lambda r: (
                    len(r["attempts"]) == 2
                    and r["decisions"] == 2
                    and r["payments_holds"] == 2
                    and sorted(r["refund_charges"]) == ["PAY-5006", "PAY-5007"]
                ),
            ),
            "E8h": (
                "safe, same script: 1 decision; payments holds 1, on PAY-5006",
                lambda r: (
                    r["decisions"] == 1
                    and r["payments_holds"] == 1
                    and r["refund_charges"] == ["PAY-5006"]
                    and r["state"] == "refunded"
                ),
            ),
            "E8i": (
                "safe, payments stopped: 3 x refused; not_sent; payments holds 0",
                lambda r: (
                    outcomes(r) == ["connection_refused"] * 3 and r["state"] == "not_sent" and r["payments_holds"] == 0
                ),
            ),
            "E8j": (
                "lookup only, delay before commit: timeout; lookup finds 0; outcome_unknown; "
                "reconcile -> refunded; payments holds 1",
                lambda r: (
                    outcomes(r) == ["timeout"]
                    and r["lookups"][:1] == [0]
                    and r["state"] == "outcome_unknown"
                    and (r["reconcile"] or {}).get("state") == "refunded"
                    and r["payments_holds"] == 1
                ),
            ),
            "E8k": (
                "safe, delay before commit: timeout, ok (not replayed); the first request replays later; "
                "refunded; payments holds 1",
                lambda r: (
                    outcomes(r) == ["timeout", "ok"]
                    and r["attempts"][1]["replayed"] is False
                    and any(p["replayed"] is True and p["client_gone"] for p in r["payments_served"])
                    and r["state"] == "refunded"
                    and r["payments_holds"] == 1
                ),
            ),
            "N1": (
                "naive, no check, NO fault: 1 attempt, ok; payments holds 1",
                lambda r: outcomes(r) == ["ok"] and r["payments_holds"] == 1,
            ),
        }
        for rid, (title, fn) in expectations.items():
            r = rows[rid]
            check(
                "P8" if rid != "N1" else "N1",
                f"{rid} {title}",
                fn(r),
                f"attempts {cats(outcomes(r))}, state {r['state']}, decisions {r['decisions']}, "
                f"holds {r['payments_holds']} {r['refund_charges']}, lookups {r['lookups']}",
            )
            p0(rid, r["p0"])
            meas.append(f"{rid} reply s: {r['client_s']:.4f}")
        one = all(rows[k]["payments_holds"] == 1 for k in ("E8d", "E8e", "E8k", "E8f", "E8j"))
        two = all(rows[k]["payments_holds"] == 2 for k in ("E8a", "E8c", "E8g"))
        check(
            "P8.x",
            "a stable key or a lookup left 1 refund (E8d,e,f,j,k); no key, a key per attempt or a new "
            "decision left 2 (E8a,c,g)",
            one and two,
        )

    if "E9" in E:
        n2, n16 = E["E9"]["n2"], E["E9"]["n16"]
        check(
            "P9.1",
            "E9 n=2: all answered, longest model queue wait under 0.1 s",
            n2["answered"] == 2 and n2["max_queue_wait_ms"] < 100,
        )
        check(
            "P9.2",
            "E9 n=16: queue wait >= 1.0 s, >=1 degraded, more generations than questions, "
            ">=1 client_gone, longest retrieval call under 0.1 s",
            n16["max_queue_wait_ms"] >= 1000
            and n16["degraded"] >= 1
            and n16["model_generate_served"] > 16
            and n16["client_gone"] >= 1
            and n16["max_search_ms"] < 100,
        )
        for key in ("n2", "n16"):
            e = E["E9"][key]
            p0(f"E9 {key}", e["p0"])
            meas.append(
                f"E9 {key}: answered {e['answered']}, degraded {e['degraded']}, generations "
                f"{e['model_generate_served']}, client_gone {e['client_gone']}, max queue wait ms "
                f"{e['max_queue_wait_ms']}, max search ms {e['max_search_ms']}"
            )
            s = e["client_s"]
            meas.append(f"E9 {key} reply s: min {s[0]:.3f}, median {s[len(s) // 2]:.3f}, max {s[-1]:.3f}")

    if "E10" in E:
        a = E["E10"]["E10a"]
        stale_before = [(s["article_id"], s["indexed_version"], s["source_version"]) for s in a["before"]["stale"]]
        check(
            "P10a",
            "E10a before the rebuild: '$25' from hc-pro-plan v1, status lists it (1 vs 2); "
            "after: '$30' from v2, nothing stale",
            "$25" in (a["before"]["answer"] or "")
            and a["before"]["cited"] == {"article_id": "hc-pro-plan", "version": 1}
            and stale_before == [("hc-pro-plan", 1, 2)]
            and "$30" in (a["after"]["answer"] or "")
            and a["after"]["cited"] == {"article_id": "hc-pro-plan", "version": 2}
            and a["after"]["stale"] == [],
            f"before cited {a['before']['cited']}, stale {stale_before}; after cited {a['after']['cited']}",
        )
        arr, ver = E["E10"]["E10b-arrival"], E["E10"]["E10b-versioned"]
        check(
            "P10b",
            "E10b arrival order brings the deleted article back (v2, quoted); versioned ignores the "
            "older edit (logged), keeps a tombstone at v3, and cites no hc-holiday-discount",
            [x["applied"] for x in arr["applied"]] == [True, True]
            and arr["index_holds"] == {"article_id": "hc-holiday-discount", "version": 2, "tombstone": 0}
            and arr["cited"] == {"article_id": "hc-holiday-discount", "version": 2}
            and [x["applied"] for x in ver["applied"]] == [True, False]
            and ver["ignored_logged"] == 1
            and ver["index_holds"] == {"article_id": "hc-holiday-discount", "version": 3, "tombstone": 1}
            and "hc-holiday-discount" not in ver["sources"],
            f"arrival holds {arr['index_holds']}, cited {arr['cited']}; versioned holds {ver['index_holds']}, "
            f"state {ver['state']}, sources {ver['sources']}",
        )
        for key in ("E10a", "E10b-arrival", "E10b-versioned"):
            p0(key, E["E10"][key]["p0"])
    return stable, meas


def evaluate_addendum(obs):
    """P11-P14 and their P0 lines (PROTOCOL-ADDENDUM-1), kept apart so the original 60 lines keep their digest."""
    E = obs["experiments"]
    stable, meas = [], []

    def check(pid, title, ok, detail=""):
        stable.append(f"{'PASS' if ok else 'FAIL'} {pid} {title}" + (f" | {detail}" if detail else ""))

    def p0(name, p):
        check(
            "P0",
            f"{name}: every service exited 0 after SIGTERM, no question text in any log",
            p["all_exit_0"] and not p["question_text_in_logs"],
            f"exits {[c for _, c in p['exits']]}, leaks {len(p['question_text_in_logs'])}",
        )

    if "E9" in E:
        meas.append(
            f"E9 longest app-side retrieval call ms: n2 {E['E9']['n2']['max_search_call_ms']}, "
            f"n16 {E['E9']['n16']['max_search_call_ms']}"
        )
    if "E11" in E:
        e = E["E11"]
        check(
            "P11",
            "E11 reply dripped one byte per 0.04 s: degraded, 3 model attempts all timeout",
            e["ask"]["state"] == "degraded" and e["model_calls"] == ["timeout"] * 3,
            f"state {e['ask']['state']}, model {cats(e['model_calls'])}",
        )
        check(
            "P11t",
            f"E11 reply within 2.5 s +/- {TOL} s; no attempt longer than its timeout + 0.1 s",
            abs(e["ask"]["client_s"] - 2.5) <= TOL
            and all(a["duration_ms"] <= (a["timeout_s"] + 0.1) * 1000 for a in e["attempts"]),
        )
        p0("E11", e["p0"])
        meas.append(
            f"E11 reply s: {e['ask']['client_s']:.4f}; attempts (timeout s, ms): "
            + ", ".join(f"{a['timeout_s']} {a['duration_ms']}" for a in e["attempts"])
        )
    if "E12" in E:
        for i, t in enumerate(E["E12"]["trials"], 1):
            check(
                "P12",
                f"E12 trial {i}: 2 concurrent safe refunds: 2 decide calls, 1 recorded decision, both "
                "refunded on it, payments holds 1 on it, >=1 decision.discarded",
                t["model_decide_served"] == 2
                and len(t["recorded"]) == 1
                and t["states"] == ["refunded", "refunded"]
                and t["decisions_sent"] == [t["case_charge"], t["case_charge"]]
                and t["refund_charges"] == [t["case_charge"]]
                and t["discarded_logged"] >= 1,
                f"decide calls {t['model_decide_served']}, recorded {len(t['recorded'])}, states {t['states']}, "
                f"holds {len(t['refund_charges'])}, same charge {t['refund_charges'] == [t['case_charge']]}",
            )
            p0(f"E12 trial {i}", t["p0"])
            meas.append(f"E12 trial {i} recorded charge: {t['case_charge'][-4:]}")
    if "E13" in E:
        e = E["E13"]
        got = [(x["status"], x["error"] or x["state"]) for x in e["sends"]]
        want = [
            (200, "answered"),
            (409, "request_id_in_use"),
            (409, "request_id_in_use"),
            (200, "answered"),
            (200, "answered"),
        ]
        last = e["sends"][-1]
        check(
            "P13",
            "E13 request id reused: 200, 409, 409 (nothing claimed), 200 with the key, 200 replayed as r2; "
            "no app error",
            got == want and last["replayed"] == "true" and last["reply_request_id"] == "r2" and e["app_errors"] == 0,
            f"{got}, last replayed {last['replayed']}, app errors {e['app_errors']}",
        )
        p0("E13", e["p0"])
    if "E14" in E:
        e = E["E14"]
        tomb = {"article_id": "hc-holiday-discount", "version": 3, "tombstone": 1}
        check(
            "P14",
            "E14 tombstone at v3 survives a rebuild; the late v2 edit is not applied; no hc-holiday-discount source",
            e["after_rebuild"] == tomb
            and e["late_edit_applied"] is False
            and e["index_holds"] == tomb
            and "hc-holiday-discount" not in e["sources"],
            f"after rebuild {e['after_rebuild']}, late applied {e['late_edit_applied']}, sources {e['sources']}",
        )
        p0("E14", e["p0"])
    return stable, meas


def evaluate_addendum2(obs):
    """P15 and its P0 line (PROTOCOL-ADDENDUM-2), in a third section with its own digest."""
    E = obs["experiments"]
    stable, meas = [], []
    if "E15" in E:
        e = E["E15"]
        ok = (
            e["status"] == 200
            and e["ask"]["state"] == "degraded"
            and e["model_calls"] == ["timeout"] * 3
            and e["app_errors"] == 0
        )
        stable.append(
            f"{'PASS' if ok else 'FAIL'} P15 E15 whole reply dripped (status line, headers, body): HTTP 200 "
            f"degraded, 3 model attempts all timeout, no app error | status {e['status']}, state "
            f"{e['ask']['state']}, model {cats(e['model_calls'])}, app errors {e['app_errors']}"
        )
        ok_t = abs(e["ask"]["client_s"] - 2.5) <= TOL and all(
            a["duration_ms"] <= (a["timeout_s"] + 0.1) * 1000 for a in e["attempts"]
        )
        stable.append(
            f"{'PASS' if ok_t else 'FAIL'} P15t E15 reply within 2.5 s +/- {TOL} s; no attempt longer than "
            "its timeout + 0.1 s"
        )
        p = e["p0"]
        ok0 = p["all_exit_0"] and not p["question_text_in_logs"]
        stable.append(
            f"{'PASS' if ok0 else 'FAIL'} P0 E15: every service exited 0 after SIGTERM, no question text in "
            f"any log | exits {[c for _, c in p['exits']]}, leaks {len(p['question_text_in_logs'])}"
        )
        meas.append(
            f"E15 reply s: {e['ask']['client_s']:.4f}; attempts (timeout s, ms): "
            + ", ".join(f"{a['timeout_s']} {a['duration_ms']}" for a in e["attempts"])
        )
    return stable, meas


def p0_records(obs):
    for e in obs["experiments"].values():
        if "p0" in e:
            yield e["p0"]
        for sub in e.values():
            for item in sub if isinstance(sub, list) else [sub]:
                if isinstance(item, dict) and "p0" in item:
                    yield item["p0"]


def validity(obs):
    cal = obs["calibration"]
    tracebacks = sum(p.get("stderr_tracebacks", 0) for p in p0_records(obs))
    ok = (
        cal["sleep_50ms_overshoot_ms"]["median"] <= CAL["max_median_sleep_overshoot_ms"]
        and cal["health_rtt_ms"]["median"] <= CAL["max_median_health_rtt_ms"]
    )
    fi, fc = obs["freeze_inputs"], obs["freeze_code"]
    env = obs["environment"]
    lines = [
        f"Run started {obs['started_utc']}, finished {obs.get('finished_utc')}",
        f"Python {env['python']} on {env['platform']} ({env['processor']}); load average "
        f"{env['load_average']} -> {env.get('load_average_end')}",
        f"Repository HEAD {env['repository_head']}, demo files uncommitted: {env['demo_files_uncommitted']}",
        f"Inputs frozen {fi['frozen_at_utc']}: {'match' if fi['matches'] else 'CHANGED ' + str(fi['changed'])}",
        f"Code frozen {fc['frozen_at_utc']}: "
        + ("match" if fc["matches"] else "NOT FROZEN" if fc["matches"] is None else "CHANGED " + str(fc["changed"])),
        f"Calibration: sleep overshoot median {cal['sleep_50ms_overshoot_ms']['median']} ms, health round trip "
        f"median {cal['health_rtt_ms']['median']} ms -> {'valid' if ok else 'INVALID'}",
        f"Tracebacks in the services' stderr: {tracebacks}",
    ]
    return lines, ok and bool(fi["matches"]) and bool(fc["matches"]) and tracebacks == 0


def main(run, negative):
    obs = json.loads((Path(run) / "observations.json").read_text())
    stable, meas = evaluate(obs, negative)
    added, added_meas = evaluate_addendum(obs)
    added2, added2_meas = evaluate_addendum2(obs)
    head, valid = validity(obs)
    digest = hashlib.sha256("\n".join(stable).encode()).hexdigest()
    added_digest = hashlib.sha256("\n".join(added).encode()).hexdigest()
    fails = sum(1 for line in stable if line.startswith("FAIL"))
    added_fails = sum(1 for line in added if line.startswith("FAIL"))
    added2_digest = hashlib.sha256("\n".join(added2).encode()).hexdigest()
    added2_fails = sum(1 for line in added2 if line.startswith("FAIL"))
    text = (
        "\n".join(
            [
                "== Validity ==",
                *head,
                f"Valid reported run: {valid}",
                "== Stable ==",
                *stable,
                "",
                f"Stable digest: {digest}",
                f"Predictions: {len(stable)}, passed {len(stable) - fails}, failed {fails}"
                + (" (negative control: expectations changed on purpose)" if negative else ""),
                "",
                "== Stable, PROTOCOL-ADDENDUM-1 ==",
                *added,
                "",
                f"Addendum stable digest: {added_digest}",
                f"Addendum predictions: {len(added)}, passed {len(added) - added_fails}, failed {added_fails}",
                "",
                "== Stable, PROTOCOL-ADDENDUM-2 ==",
                *added2,
                "",
                f"Addendum 2 stable digest: {added2_digest}",
                f"Addendum 2 predictions: {len(added2)}, passed {len(added2) - added2_fails}, failed {added2_fails}",
                "",
                "== Measurements (vary between runs) ==",
                *meas,
                *added_meas,
                *added2_meas,
            ]
        )
        + "\n"
    )
    print(text)
    if not negative:
        (Path(run) / "report.txt").write_text(text)
    else:
        (Path(run) / "negative-control.txt").write_text(text)
    # 1: a prediction failed; 2: all passed but the run is invalid (ADDENDUM-2, B4); 0: a valid run, all passed
    return 1 if fails or added_fails or added2_fails else (0 if valid else 2)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--negative-control", action="store_true")
    a = ap.parse_args()
    sys.exit(main(a.run, a.negative_control))
