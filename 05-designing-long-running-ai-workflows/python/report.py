"""Check a run against PROTOCOL.md and its addenda, and print the stable digest.

    python report.py [runs/<t>]            # the latest run by default; exit 1 on any firm FAIL or invalid run
    python report.py --negative-control    # flips two firm predictions (W4.2 for W4a, W9b ii): must exit 1

Firm predictions and timing gates print PASS or FAIL and set the exit code. Uncertain predictions print
HELD or MISSED and don't.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

from common import RUNS

NEGATIVE = "--negative-control" in sys.argv

# Addendum 2: expected tracebacks in surviving workers, by final exception and scenario.
EXPECTED_TRACEBACKS = [
    (r"RestrictedWorkflowAccessError", {"W6a", "W6b", "W6c"}),
    (r"\[TMPRL1100\] Nondeterminism error", {"W6d", "W6e", "W7f"}),
    (r"temporalio\.exceptions\.ApplicationError: SummaryInvalid", {"W10a", "W10b"}),
    (r"temporalio\.exceptions\.ApplicationError: ModelUnavailable", {"W10c"}),
    (r"asyncio\.exceptions\.CancelledError", {"W8c", "W8d"}),
]

SUMMARY = "Case summary"
W1_MESSAGES = {"ask_finance": 1, "close_ticket": 1, "confirmation": 1, "escalation": 1, "reminder": 1}
ONE_REFUND = [{"amount_cents": 30000, "charge_id": "CH-7202"}]


def s(obs: dict, name: str) -> dict:
    return obs.get(name, {}).get("stable", {})


def t(obs: dict, name: str) -> dict:
    return obs.get(name, {}).get("timing", {})


def timers(seq: list[str]) -> list[str]:
    return [x for x in seq if x in ("TimerFired", "TimerCanceled")]


def w1_timer_shape(seq: list[str]) -> bool:
    if timers(seq) != ["TimerFired", "TimerFired", "TimerCanceled", "TimerCanceled", "TimerFired"]:
        return False
    fired = [i for i, x in enumerate(seq) if x == "TimerFired"]
    signal = next(i for i, x in enumerate(seq) if x.startswith("WorkflowExecutionSignaled"))
    return fired[1] < signal


def nde(text) -> bool:
    return isinstance(text, str) and text.startswith("NondeterminismError")


def checks(obs: dict) -> list[tuple[str, str, bool, str]]:
    """(id, kind, outcome, detail). kind: firm, timing or uncertain."""
    out: list[tuple[str, str, bool, str]] = []

    def add(pid, kind, ok, detail=""):
        out.append((pid, kind, bool(ok), detail))

    w1 = s(obs, "W1")
    add("W1.1", "firm", w1.get("result") == "refunded", w1.get("result"))
    add("W1.2", "firm", w1.get("model_calls") == 2, w1.get("model_calls"))
    add("W1.3", "firm", w1.get("refunds") == ONE_REFUND, w1.get("refunds"))
    add("W1.4", "firm", w1.get("messages") == W1_MESSAGES, w1.get("messages"))
    add("W1.5", "firm", w1_timer_shape(w1.get("sequence", [])), timers(w1.get("sequence", [])))
    add("W1.6", "firm", sum(1 for x in w1.get("sequence", []) if x.startswith("WorkflowExecutionSignaled")) == 2)

    a = s(obs, "W2a")
    add(
        "W2a.1",
        "firm",
        a.get("result") == "refunded" and a.get("model_calls") == 2 and a.get("summary_calls_after_kill") == 0,
        f"model calls {a.get('model_calls')}",
    )
    add("W2a.2", "firm", a.get("messages", {}).get("reminder") == 1, a.get("messages"))
    add("W2a.3", "firm", a.get("timer_fired_before_second_worker") is True)
    add("W2a.4", "firm", a.get("sequence") == w1.get("sequence") and bool(a.get("sequence")))

    b = s(obs, "W2b")
    add(
        "W2b.0",
        "firm",
        b.get("recorded_while_down") == ["TimerFired", "WorkflowExecutionSignaled:finance_decided"],
        f"precondition: {b.get('recorded_while_down')}",
    )
    add("W2b.1", "firm", b.get("result") == "refunded" and len(b.get("refunds", [])) == 1 and b.get("model_calls") == 2)
    add("W2b.2", "uncertain", b.get("escalation_sent") is False, f"escalation sent: {b.get('escalation_sent')}")

    for arm, refunds in (("a", 1), ("b", 2), ("c", 2)):
        w = s(obs, f"W4{arm}")
        add(
            f"W4.1 W4{arm}",
            "firm",
            len(w.get("refund_calls", [])) == 2 and w.get("refund_started_attempt") == 2,
            f"calls {w.get('refund_calls')}, attempt {w.get('refund_started_attempt')}",
        )
        expected = refunds
        if NEGATIVE and arm == "a":
            expected = 2  # negative control: flip W4.2 for W4a
        ok = len(w.get("refunds", [])) == expected
        if arm == "a":
            ok = ok and w.get("refund_calls") == ["created", "repeat"] if not NEGATIVE else ok
        add(f"W4.2 W4{arm}", "firm", ok, f"billing holds {len(w.get('refunds', []))} refund(s)")
        add(f"W4.3 W4{arm}", "firm", w.get("result") == "refunded")
        gap = t(obs, f"W4{arm}").get("second_minus_first_call_s")
        add(f"W4.4 W4{arm}", "timing", gap is not None and 3 <= gap < 10, f"{gap} s")

    w5a, w5b = s(obs, "W5a"), s(obs, "W5b")
    add("W5.1", "firm", w5b.get("model_calls") == 61, w5b.get("model_calls"))
    resume = t(obs, "W5a").get("resume_chunk")
    add(
        "W5.2",
        "uncertain",
        w5a.get("resume_in_1_to_20") is True and resume is not None and resume < 20,
        f"resumed at chunk {resume}; model calls {w5a.get('model_calls')}",
    )
    add(
        "W5.2 range",
        "firm",
        w5a.get("resume_in_1_to_20") is True and w5a.get("model_calls") == 21 + 40 - (resume or 0),
        "1 <= resume <= 20, calls = 21 + 40 - resume",
    )
    add("W5.3", "firm", all(s(obs, n).get("notes") == 40 for n in ("W5a", "W5b", "W5c")))
    for arm in ("a", "b"):
        k = t(obs, f"W5{arm}").get("kill_to_retry_s")
        add(f"W5.4 W5{arm}", "timing", k is not None and k < 5, f"kill to retry {k} s")
    tc = t(obs, "W5c")
    add(
        "W5.4 W5c",
        "timing",
        tc.get("attempt1_start_to_retry_s", 0) >= 10 and tc.get("kill_to_retry_s", 0) >= 6,
        f"attempt start to retry {tc.get('attempt1_start_to_retry_s')} s, kill to retry {tc.get('kill_to_retry_s')} s",
    )

    for v in ("a", "b", "c"):
        w = s(obs, f"W6{v}")
        add(
            f"W6.1 W6{v}",
            "firm",
            str(w.get("failure", "")).startswith("RestrictedWorkflowAccessError")
            and w.get("activities_scheduled") == 0
            and w.get("status") == "RUNNING",
            w.get("failure"),
        )
    for pid, v in (("W6.2", "d"), ("W6.3", "e")):
        w = s(obs, f"W6{v}")
        add(
            f"{pid} W6{v}",
            "firm",
            w.get("phase") == "after restart" and nde(w.get("failure")) and w.get("status") == "RUNNING",
            w.get("failure"),
        )
    f = s(obs, "W6f")
    add(
        "W6.4",
        "firm",
        f.get("status") == "COMPLETED"
        and (f.get("result") or {}).get("version") == "summary-v3"
        and f.get("failure") is None,
        f.get("result"),
    )
    add("W6.5", "firm", s(obs, "W6control").get("status") == "COMPLETED")

    o = s(obs, "W7offline")
    add("W7a", "firm", o.get("W7a_v1") == "ok", o.get("W7a_v1"))
    add("W7b", "firm", nde(o.get("W7b_v2_unpatched")), o.get("W7b_v2_unpatched"))
    add("W7c", "firm", o.get("W7c_v2_patched") == "ok", o.get("W7c_v2_patched"))
    d, e, ff, g = s(obs, "W7d"), s(obs, "W7e"), s(obs, "W7f"), s(obs, "W7g")
    add(
        "W7d",
        "firm",
        d.get("result") == "refunded" and d.get("fraud_check_ran") is True and d.get("task_failures") == 0,
        f"fraud_check ran: {d.get('fraud_check_ran')}",
    )
    add(
        "W7e",
        "firm",
        e.get("result") == "refunded" and e.get("fraud_check_ran") is True and e.get("patch_marker") is True,
        f"fraud_check ran: {e.get('fraud_check_ran')}, marker {e.get('patch_marker')}",
    )
    add(
        "W7f",
        "firm",
        nde(ff.get("failure")) and ff.get("status") == "RUNNING" and ff.get("confirmations") == 0,
        ff.get("failure"),
    )
    add(
        "W7g",
        "firm",
        g.get("result") == "refunded" and g.get("fraud_check_ran") is False and g.get("task_failures") == 0,
    )
    add("W7 controls", "firm", o.get("control_none_on_none") == "ok" and o.get("control_24_on_24") == "ok")
    add("W7h", "firm", nde(o.get("W7h_none_to_24")), o.get("W7h_none_to_24"))
    add("W7i", "firm", nde(o.get("W7i_24_to_none")), o.get("W7i_24_to_none"))
    add("W7j", "uncertain", o.get("W7j_24_to_12") == "ok", o.get("W7j_24_to_12"))

    a8, b8, c8, d8 = s(obs, "W8a"), s(obs, "W8b"), s(obs, "W8c"), s(obs, "W8d")
    tail = a8.get("sequence_tail", [])
    add(
        "W8a",
        "firm",
        a8.get("status") == "CANCELED"
        and a8.get("messages", {}).get("handoff") == 1
        and a8.get("messages", {}).get("cancelled_after_refund") == 1
        and a8.get("refunds") == ONE_REFUND
        and "WorkflowExecutionCancelRequested" in tail
        and tail.index("TimerCanceled") > tail.index("WorkflowExecutionCancelRequested"),
        a8.get("messages"),
    )
    add(
        "W8b",
        "firm",
        b8.get("status") == "TERMINATED"
        and "handoff" not in b8.get("messages", {})
        and not any(k.startswith("cancelled") for k in b8.get("messages", {}))
        and b8.get("refunds") == ONE_REFUND,
        b8.get("messages"),
    )
    after_c = t(obs, "W8c").get("calls_after_cancel")
    add(
        "W8c",
        "firm",
        c8.get("status") == "CANCELED" and c8.get("stopped_early") is True and after_c is not None and after_c < 30,
        f"calls after cancel {after_c}",
    )
    add(
        "W8d",
        "firm",
        d8.get("status") == "CANCELED"
        and d8.get("all_chunks_paid") is True
        and t(obs, "W8d").get("calls_after_cancel") == 30,
        f"calls after cancel {t(obs, 'W8d').get('calls_after_cancel')}",
    )

    a9 = s(obs, "W9a")
    add(
        "W9a",
        "firm",
        a9.get("result") == "expired"
        and a9.get("refunds") == []
        and a9.get("model_calls") == 1
        and a9.get("messages") == {"ask_finance": 1, "escalation": 1, "expired": 1, "reminder": 1},
        a9.get("messages"),
    )
    v9, n9 = s(obs, "W9b-verified"), s(obs, "W9b-naive")
    add(
        "W9b i", "firm", v9.get("i_status") == 403 and v9.get("i_signal_recorded") is False and v9.get("i_refunds") == 0
    )
    naive_refunds = 0 if NEGATIVE else 1  # negative control: flip W9b ii
    add(
        "W9b ii",
        "firm",
        n9.get("signal_recorded") is True and n9.get("refunds") == naive_refunds and n9.get("result") == "refunded",
        f"refunds {n9.get('refunds')}",
    )
    add(
        "W9b iii",
        "firm",
        v9.get("iii_signal_recorded") is True
        and v9.get("iii_refunds") == 0
        and v9.get("iii_rejected_message") == ["no such approval"]
        and v9.get("final_refunds") == 1
        and v9.get("result") == "refunded",
        f"rejected: {v9.get('iii_rejected_message')}",
    )

    a10, b10, c10 = s(obs, "W10a"), s(obs, "W10b"), s(obs, "W10c")
    add(
        "W10a",
        "firm",
        a10.get("status") == "RUNNING"
        and a10.get("activity_task_failed") == 0
        and a10.get("pending_attempt_at_least_2") is True,
        f"pending attempt {t(obs, 'W10a').get('pending_attempt')}",
    )
    calls = t(obs, "W10a").get("model_calls_in_window")
    add("W10a window", "timing", calls is not None and 4 <= calls <= 6, f"{calls} model calls in 20 s")
    add(
        "W10b",
        "firm",
        b10.get("model_calls") == 1
        and b10.get("activity_task_failed") == 1
        and b10.get("handoffs") == 1
        and (b10.get("result") or {}).get("outcome") == "handed_over",
    )
    add(
        "W10c",
        "firm",
        c10.get("model_calls") == 3
        and (c10.get("result") or {}).get("outcome") == "summarized"
        and c10.get("started_attempt") == 3,
    )
    return out


def tracebacks(run_dir: Path) -> tuple[list[str], dict]:
    """Addendum 2's rule. Returns (unexpected tracebacks, expected counts per scenario)."""
    unexpected: list[str] = []
    expected: dict[str, int] = {}
    for scenario_dir in sorted(p for p in run_dir.iterdir() if p.is_dir()):
        name = scenario_dir.name
        killed = set()
        events = scenario_dir / "harness-events.json"
        if events.exists():
            killed = {e["identity"] for e in json.loads(events.read_text()) if e["what"] == "worker killed"}
        for err in scenario_dir.glob("*.err"):
            if err.name == "temporal.err":
                continue
            if err.name.startswith("worker-") and err.name[len("worker-") : -len(".err")] in killed:
                continue
            text = err.read_text(errors="replace")
            for block in text.split("Traceback (most recent call last):")[1:]:
                last = [ln for ln in block.strip().splitlines() if ln and not ln.startswith(" ")]
                final = "\n".join(last[-3:])
                ok = err.name.startswith("worker-") and any(
                    re.search(pattern, block) and name in scenarios for pattern, scenarios in EXPECTED_TRACEBACKS
                )
                if ok:
                    expected[name] = expected.get(name, 0) + 1
                else:
                    unexpected.append(f"{name}/{err.name}: {final[:200]}")
    return unexpected, expected


# Addendum 3: the W5 counts that depend on the heartbeat lag (timing) are not part of the digest.
NOT_IN_DIGEST = {"W5a": ("model_calls",), "W5c": ("model_calls",)}


def digest(obs: dict) -> str:
    stable = {}
    for name, o in sorted(obs.items()):
        drop = NOT_IN_DIGEST.get(name, ())
        stable[name] = {k: v for k, v in o["stable"].items() if k not in drop}
    return hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    run_dir = Path(args[0]) if args else max(p for p in RUNS.iterdir() if p.is_dir())
    obs = json.loads((run_dir / "observations.json").read_text())
    meta = json.loads((run_dir / "meta.json").read_text())

    invalid = []
    if meta.get("dev"):
        invalid.append("development run")
    if meta.get("only"):
        invalid.append("partial run (--only)")
    if not meta["checks"].get("ac_power"):
        invalid.append("not on AC power")
    errors = {k: v["error"] for k, v in obs.items() if v.get("error")}
    if errors:
        invalid.append(f"scenario errors: {errors}")
    unexpected, expected = tracebacks(run_dir)
    if unexpected:
        invalid.append(f"unexpected tracebacks: {unexpected}")

    results = checks(obs)
    print(f"run {run_dir.name}{'  [NEGATIVE CONTROL]' if NEGATIVE else ''}")
    print(f"power: {meta['checks'].get('power')!r}; load average at start {meta['checks'].get('load_average_1m')}")
    for pid, kind, ok, detail in results:
        mark = ("HELD" if ok else "MISSED") if kind == "uncertain" else ("PASS" if ok else "FAIL")
        print(f"  {mark:6} {kind:9} {pid:14} {detail if detail is not None else ''}")
    gating = [r for r in results if r[1] != "uncertain"]
    failed = [r[0] for r in gating if not r[2]]
    print(
        f"firm and timing: {len(gating) - len(failed)}/{len(gating)} pass"
        f"{'; FAIL: ' + ', '.join(failed) if failed else ''}"
    )
    unc = [r for r in results if r[1] == "uncertain"]
    print(f"uncertain: {sum(r[2] for r in unc)}/{len(unc)} held")
    print(f"expected tracebacks (addendum 2): {expected}")
    print(
        "timing: "
        + json.dumps(
            {
                k: {kk: vv for kk, vv in v["timing"].items() if kk != "scenario_s"}
                for k, v in obs.items()
                if len(v["timing"]) > 1
            },
            sort_keys=True,
        )
    )
    print(f"stable digest: {digest(obs)}")
    print(f"validity: {'VALID' if not invalid else 'INVALID: ' + '; '.join(invalid)}")
    sys.exit(1 if failed or invalid else 0)


if __name__ == "__main__":
    main()
