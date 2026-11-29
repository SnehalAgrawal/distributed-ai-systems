"""The scenarios in PROTOCOL.md (W1, W2, W4, W5, W6, W7, W8, W9, W10).

Each scenario runs against its own fresh dev server and stand-ins, waits only on observed events
(a history event, a stand-in's row or call count), and returns observations:
- "stable": compared across runs (the digest);
- "timing": wall-clock values, reported but never part of the digest.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

from temporalio.client import Client, WorkflowFailureError, WorkflowHistory
from temporalio.worker import Replayer

import dispute
import probes
from cluster import (
    Cluster,
    count,
    event_name,
    history,
    names,
    save_history,
    stable_sequence,
    wait_history,
    workflow_task_failures,
)
from common import CASE, CONFIG, TASK_QUEUE, http, url, wait_until, workflow_settings

CASE_ID = CASE["case_id"]
BARRIER = CONFIG["barrier_timeout_s"]


# ---------- shared steps ----------


async def start_case(client: Client, workflow_id: str = CASE_ID):
    return await client.start_workflow(
        "DisputeCase",
        {"case": CASE, "settings": workflow_settings(), "prompt_version": "summary-v3"},
        id=workflow_id,
        task_queue=TASK_QUEUE,
    )


def approve(reviewer: str = "fin-1", approved: bool = True) -> tuple[int, dict]:
    try:
        reply = http(
            "POST",
            url("approvals", f"/cases/{CASE_ID}/decisions"),
            {
                "reviewer": reviewer,
                "approved": approved,
                "charge_id": CASE["refund"]["charge_id"],
                "amount_cents": CASE["refund"]["amount_cents"],
            },
        )
        return 200, reply
    except Exception as err:  # HTTPFailure carries the status
        return getattr(err, "status", 0), getattr(err, "body", {})


def has(label: str):
    return lambda seq: any(s == label or s.startswith(label + ":") for s in seq)


def refund_done(seq: list[str]) -> bool:
    """issue_refund completed and the settlement timer started (the case waits for `settled`)."""
    if "ActivityTaskScheduled:issue_refund" not in seq:
        return False
    after = seq[seq.index("ActivityTaskScheduled:issue_refund") :]
    return "ActivityTaskCompleted" in after and "TimerStarted" in after


async def wait_message(kind: str, n: int = 1) -> None:
    await asyncio.to_thread(wait_until, lambda: len(Cluster.messages(kind)) >= n, BARRIER, 0.05, f"message {kind}")


async def finish_case(client: Client, workflow_id: str = CASE_ID, reply: bool = True) -> dict:
    """After the refund: send `settled`, then (unless the reply wait should run out) `customer_replied`."""
    handle = client.get_workflow_handle(workflow_id)
    await wait_history(client, workflow_id, refund_done, BARRIER, "refund issued, settlement wait started")
    await handle.signal("settled")
    if reply:
        await wait_message("confirmation")
        await handle.signal("customer_replied")
    return await asyncio.wait_for(handle.result(), BARRIER)


async def status(client: Client, workflow_id: str) -> str:
    desc = await client.get_workflow_handle(workflow_id).describe()
    return desc.status.name if desc.status else "UNKNOWN"


def standin_summary() -> dict:
    model = Cluster.state("model")["calls"]
    billing = Cluster.state("billing")
    comms = Cluster.state("comms")
    kinds: dict[str, int] = {}
    for m in comms["messages"]:
        kinds[m["kind"]] = kinds.get(m["kind"], 0) + 1
    return {
        "model_calls": len(model),
        "model_calls_by_task": _tally(c["task"] for c in model),
        "refunds": [{"charge_id": r["charge_id"], "amount_cents": r["amount_cents"]} for r in billing["refunds"]],
        "refund_calls": [c["outcome"] for c in billing["calls"] if c["endpoint"] == "/refunds"],
        "messages": dict(sorted(kinds.items())),
    }


def _tally(items) -> dict:
    out: dict[str, int] = {}
    for i in items:
        out[i] = out.get(i, 0) + 1
    return dict(sorted(out.items()))


def started_attempt(h: WorkflowHistory, activity: str) -> int | None:
    """The attempt number on the ActivityTaskStarted event of the named activity (last attempt only)."""
    scheduled = {
        e.event_id
        for e in h.events
        if event_name(e) == "ActivityTaskScheduled"
        and e.activity_task_scheduled_event_attributes.activity_type.name == activity
    }
    for e in h.events:
        if (
            event_name(e) == "ActivityTaskStarted"
            and e.activity_task_started_event_attributes.scheduled_event_id in scheduled
        ):
            return e.activity_task_started_event_attributes.attempt
    return None


async def run_cluster(directory: Path, body):
    cluster = Cluster(directory)
    client = await cluster.start()
    try:
        return await body(cluster, client)
    finally:
        await cluster.close()


# ---------- W1 ----------


async def w1(directory: Path) -> dict:
    async def body(c: Cluster, client: Client):
        c.start_worker("w1", dispute="v1")
        await start_case(client)
        await wait_message("escalation")
        approve()
        result = await finish_case(client, reply=False)
        h = await history(client, CASE_ID)
        save_history(directory, "case", h)
        return {
            "stable": {"result": result["outcome"], **standin_summary(), "sequence": stable_sequence(h)},
            "timing": {},
        }

    return await run_cluster(directory, body)


# ---------- W2 ----------


def first_index(seq: list[str], label: str) -> int:
    return next(i for i, s in enumerate(seq) if s == label)


def worker_task_index(h: WorkflowHistory, identity: str) -> int | None:
    for i, e in enumerate(h.events):
        if event_name(e) == "WorkflowTaskStarted" and e.workflow_task_started_event_attributes.identity == identity:
            return i
    return None


async def w2a(directory: Path) -> dict:
    async def body(c: Cluster, client: Client):
        c.start_worker("w1", dispute="v1")
        await start_case(client)
        await wait_history(client, CASE_ID, lambda s: s.count("TimerStarted") >= 1, BARRIER, "first finance wait")
        t_kill = c.kill_worker("w1")
        await wait_history(client, CASE_ID, lambda s: s.count("TimerFired") >= 1, BARRIER, "timer fired, no worker")
        await asyncio.sleep(1.0)  # the protocol's +1 s with no worker running
        c.start_worker("w2", dispute="v1")
        await wait_message("escalation")
        approve()
        result = await finish_case(client, reply=False)
        h = await history(client, CASE_ID)
        save_history(directory, "case", h)
        timer_fired = first_index(names(h), "TimerFired")
        w2_first = worker_task_index(h, "w2")
        model = Cluster.state("model")["calls"]
        return {
            "stable": {
                "result": result["outcome"],
                **standin_summary(),
                "sequence": stable_sequence(h),
                "timer_fired_before_second_worker": w2_first is not None and timer_fired < w2_first,
                "summary_calls_after_kill": sum(1 for m in model if m["task"] == "summary" and m["t"] > t_kill),
            },
            "timing": {},
        }

    return await run_cluster(directory, body)


async def w2b(directory: Path) -> dict:
    async def body(c: Cluster, client: Client):
        c.start_worker("w1", dispute="v1")
        await start_case(client)
        await wait_history(client, CASE_ID, lambda s: s.count("TimerStarted") >= 2, BARRIER, "escalation wait")
        c.kill_worker("w1")
        await wait_history(client, CASE_ID, lambda s: s.count("TimerFired") >= 2, BARRIER, "escalation timer fired")
        code, _ = approve()
        await wait_history(client, CASE_ID, has("WorkflowExecutionSignaled"), BARRIER, "signal recorded")
        before_restart = names(await history(client, CASE_ID))
        c.start_worker("w2", dispute="v1")
        result = await finish_case(client)
        h = await history(client, CASE_ID)
        save_history(directory, "case", h)
        s = standin_summary()
        tail = [x for x in before_restart if not x.startswith("WorkflowTask")][-2:]
        return {
            "stable": {
                "result": result["outcome"],
                **s,
                "approval_status": code,
                "recorded_while_down": tail,
                "escalation_sent": s["messages"].get("escalation", 0) > 0,
                "sequence": stable_sequence(h),
            },
            "timing": {},
        }

    return await run_cluster(directory, body)


# ---------- W4 ----------


def w4(arm: str):
    async def scenario(directory: Path) -> dict:
        async def body(c: Cluster, client: Client):
            key_mode = "uuid" if arm == "c" else "recorded"
            c.configure("billing", {"enforce_keys": arm != "b", "hold_next": 1})
            c.start_worker("w1", dispute="v1", refund_key=key_mode)
            await start_case(client)
            await wait_message("ask_finance")
            approve()
            await asyncio.to_thread(
                wait_until,
                lambda: Cluster.state("billing")["held"],
                BARRIER,
                0.02,
                "billing committed and holding the reply",
            )
            t_kill = c.kill_worker("w1")
            c.start_worker("w2", dispute="v1", refund_key=key_mode)
            c.release("billing")
            result = await finish_case(client)
            h = await history(client, CASE_ID)
            save_history(directory, "case", h)
            calls = [x for x in Cluster.state("billing")["calls"] if x["endpoint"] == "/refunds"]
            timing = {}
            if len(calls) >= 2:
                timing = {
                    "second_minus_first_call_s": round(calls[1]["t"] - calls[0]["t"], 3),
                    "kill_to_second_call_s": round(calls[1]["t"] - t_kill, 3),
                }
            return {
                "stable": {
                    "result": result["outcome"],
                    **standin_summary(),
                    "workflow_saw_repeat": result["refund"]["billing_said_repeat"],
                    "refund_started_attempt": started_attempt(h, "issue_refund"),
                },
                "timing": timing,
            }

        return await run_cluster(directory, body)

    return scenario


# ---------- W5 ----------


def w5(arm: str):
    async def scenario(directory: Path) -> dict:
        async def body(c: Cluster, client: Client):
            cfg = CONFIG["activities"]["long_summary"]
            c.configure("model", {"hold_at_call": cfg["kill_after_call"] + 1})
            c.start_worker("w1")
            handle = await client.start_workflow(
                "SummarizeHistory",
                {
                    "case_id": CASE_ID,
                    "chunks": cfg["chunks"],
                    "resume": arm != "b",
                    "heartbeat_timeout_s": None if arm == "c" else cfg["heartbeat_timeout_s"],
                    "start_to_close_s": cfg["start_to_close_s"],
                },
                id=f"{CASE_ID}-history",
                task_queue=TASK_QUEUE,
            )
            await asyncio.to_thread(wait_until, lambda: Cluster.state("model")["held"], BARRIER, 0.02, "call 21 held")
            t_kill = c.kill_worker("w1")
            c.start_worker("w2")
            c.release("model")
            result = await asyncio.wait_for(handle.result(), BARRIER)
            h = await handle.fetch_history()
            save_history(directory, "history", h)
            calls = Cluster.state("model")["calls"]
            first = calls[0]["t"]
            retry_first = next(x["t"] for x in calls if x["t"] > t_kill)
            resume = result["started_at_chunk"]
            return {
                "stable": {
                    "model_calls": len(calls),
                    "notes": result["notes"],
                    "attempt": result["attempt"],
                    "resume_in_1_to_20": 1 <= resume <= cfg["kill_after_call"],
                    "resume_is_zero": resume == 0,
                },
                "timing": {
                    "resume_chunk": resume,
                    "repaid_chunks": cfg["kill_after_call"] - resume,
                    "kill_to_retry_s": round(retry_first - t_kill, 3),
                    "attempt1_start_to_retry_s": round(retry_first - first, 3),
                },
            }

        return await run_cluster(directory, body)

    return scenario


# ---------- W6 ----------


def w6(variant: str):
    async def scenario(directory: Path) -> dict:
        directory.mkdir(parents=True, exist_ok=True)
        prompt_file = directory / "prompt.txt"
        prompt_db = directory / "prompt.db"
        prompt_file.write_text("summary-v3\n")
        with sqlite3.connect(prompt_db) as db:
            db.execute("CREATE TABLE prompt (version TEXT)")
            db.execute("INSERT INTO prompt VALUES ('summary-v3')")
        env = {"LRW_PROMPT_FILE": str(prompt_file)}

        async def body(c: Cluster, client: Client):
            wid = f"probe-{variant}"
            workflow = probes.PROMPT_PROBES[variant].__name__
            c.start_worker("w1", env=env)
            handle = await client.start_workflow(
                workflow,
                {
                    "case_id": wid,
                    "prompts": CASE["prompts"],
                    "prompt_file": str(prompt_file),
                    "prompt_db": str(prompt_db),
                },
                id=wid,
                task_queue=TASK_QUEUE,
            )
            needed = 2 if variant == "f" else 1  # f: resolve_prompt, then summarize_case

            def settled(s: list[str]) -> bool:  # refused by the sandbox, or waiting for `go`
                return "WorkflowTaskFailed" in s or (
                    s.count("ActivityTaskCompleted") >= needed and s[-1] == "WorkflowTaskCompleted"
                )

            first = await wait_history(client, wid, settled, BARRIER, "first run settled")
            obs: dict = {}
            if "WorkflowTaskFailed" in names(first):
                await asyncio.sleep(2.0)  # the task is retried; observe that nothing progresses
                h = await history(client, wid)
                obs = {
                    "phase": "first run",
                    "status": await status(client, wid),
                    "activities_scheduled": count(names(h), "ActivityTaskScheduled"),
                    "failure": _failure_kind(workflow_task_failures(h)),
                }
                await handle.terminate("clean-up after observation")
            else:
                c.kill_worker("w1")
                prompt_file.write_text("summary-v4\n")
                with sqlite3.connect(prompt_db) as db:
                    db.execute("UPDATE prompt SET version = 'summary-v4'")
                c.start_worker("w2", env=env)
                await handle.signal("go")
                h = await wait_history(
                    client,
                    wid,
                    lambda s: "WorkflowTaskFailed" in s or "WorkflowExecutionCompleted" in s,
                    BARRIER,
                    "after go",
                )
                if "WorkflowTaskFailed" in names(h):
                    await asyncio.sleep(2.0)
                    h = await history(client, wid)
                    obs = {
                        "phase": "after restart",
                        "status": await status(client, wid),
                        "failure": _failure_kind(workflow_task_failures(h)),
                    }
                    await handle.terminate("clean-up after observation")
                else:
                    result = await handle.result()
                    obs = {
                        "phase": "after restart",
                        "status": await status(client, wid),
                        "result": result,
                        "failure": None,
                    }
                obs["sequence"] = stable_sequence(h)
            save_history(directory, "probe", await history(client, wid))
            return {"stable": obs, "timing": {}}

        return await run_cluster(directory, body)

    return scenario


def _failure_kind(messages: list[str]) -> str | None:
    if not messages:
        return None
    m = messages[0]
    if "RestrictedWorkflowAccessError" in m or "Cannot access" in m:
        return "RestrictedWorkflowAccessError: " + m.split("\n")[0][:160]
    if "ondeterminism" in m or "Nondeterminism" in m or "nondeterminism" in m:
        return "NondeterminismError: " + m.split("\n")[0][:160]
    return "other: " + m.split("\n")[0][:160]


# ---------- W7 ----------


async def replay(h: WorkflowHistory, workflow_class) -> str:
    result = await Replayer(workflows=[workflow_class]).replay_workflow(h, raise_on_replay_failure=False)
    if result.replay_failure is None:
        return "ok"
    return f"{type(result.replay_failure).__name__}: {str(result.replay_failure).splitlines()[0][:160]}"


async def w7_offline(directory: Path, w1_history: Path) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    h = WorkflowHistory.from_json(CASE_ID, w1_history.read_text())
    out = {
        "W7a_v1": await replay(h, dispute.DisputeV1),
        "W7b_v2_unpatched": await replay(h, dispute.DisputeV2Unpatched),
        "W7c_v2_patched": await replay(h, dispute.DisputeV2Patched),
    }

    async def body(c: Cluster, client: Client):
        recorded = {}
        for version in ("none", "24"):
            c.start_worker(f"tp-{version}", timeout_probe=version)
            wid = f"timeout-probe-{version}"
            handle = await client.start_workflow(
                "TimeoutProbe",
                {"seconds_per_hour": workflow_settings()["seconds_per_hour"]},
                id=wid,
                task_queue=TASK_QUEUE,
            )
            await wait_history(
                client,
                wid,
                lambda s, v=version: s.count("WorkflowTaskCompleted") >= 1 and (v == "none" or "TimerStarted" in s),
                BARRIER,
                f"probe {version} waiting",
            )
            await handle.signal("go")
            await asyncio.wait_for(handle.result(), BARRIER)
            recorded[version] = await handle.fetch_history()
            save_history(directory, wid, recorded[version])
            c.stop_worker(f"tp-{version}")
        return recorded

    recorded = await run_cluster(directory, body)
    out.update(
        {
            "control_none_on_none": await replay(recorded["none"], probes.TimeoutProbeNone),
            "control_24_on_24": await replay(recorded["24"], probes.TimeoutProbe24),
            "W7h_none_to_24": await replay(recorded["none"], probes.TimeoutProbe24),
            "W7i_24_to_none": await replay(recorded["24"], probes.TimeoutProbeNone),
            "W7j_24_to_12": await replay(recorded["24"], probes.TimeoutProbe12),
        }
    )
    return {"stable": out, "timing": {}}


def w7_live(arm: str):
    """d/e: case waiting for finance; f/g: case waiting for settlement. d/f unpatched, e/g patched."""
    new_version = "v2-unpatched" if arm in ("d", "f") else "v2-patched"
    past_refund = arm in ("f", "g")

    async def scenario(directory: Path) -> dict:
        async def body(c: Cluster, client: Client):
            c.start_worker("w1", dispute="v1")
            await start_case(client)
            await wait_message("ask_finance")
            if past_refund:
                approve()
                await wait_history(client, CASE_ID, refund_done, BARRIER, "waiting for settlement")
            else:
                await wait_history(client, CASE_ID, has("TimerStarted"), BARRIER, "waiting for finance")
            c.kill_worker("w1")
            c.start_worker("w2", dispute=new_version)
            handle = client.get_workflow_handle(CASE_ID)
            obs: dict = {}
            if not past_refund:
                approve()
                result = await finish_case(client)
                obs["result"] = result["outcome"]
            else:
                await handle.signal("settled")
                h = await wait_history(
                    client,
                    CASE_ID,
                    lambda s: (
                        "WorkflowTaskFailed" in s or count(s, "ActivityTaskScheduled:send_message:confirmation") > 0
                    ),
                    BARRIER,
                    "after settled",
                )
                if "WorkflowTaskFailed" in names(h):
                    await asyncio.sleep(2.0)
                    obs["status"] = await status(client, CASE_ID)
                    obs["confirmations"] = len(Cluster.messages("confirmation"))
                    obs["failure"] = _failure_kind(workflow_task_failures(await history(client, CASE_ID)))
                    await handle.terminate("clean-up after observation")
                else:
                    await wait_message("confirmation")
                    await handle.signal("customer_replied")
                    result = await asyncio.wait_for(handle.result(), BARRIER)
                    obs["result"] = result["outcome"]
            h = await history(client, CASE_ID)
            save_history(directory, "case", h)
            seq = names(h)
            obs.update(
                {
                    "fraud_check_ran": count(seq, "ActivityTaskScheduled:fraud_check") > 0,
                    "patch_marker": "MarkerRecorded" in seq,
                    "task_failures": len(workflow_task_failures(h)),
                    "refunds": len(Cluster.state("billing")["refunds"]),
                }
            )
            obs.setdefault("failure", None)
            return {"stable": obs, "timing": {}}

        return await run_cluster(directory, body)

    return scenario


# ---------- W8 ----------


def w8_case(arm: str):
    async def scenario(directory: Path) -> dict:
        async def body(c: Cluster, client: Client):
            c.start_worker("w1", dispute="v1")
            handle = await start_case(client)
            await wait_message("ask_finance")
            approve()
            await wait_history(client, CASE_ID, refund_done, BARRIER, "waiting for settlement")
            if arm == "a":
                await handle.cancel()
            else:
                await handle.terminate("customer withdrew the dispute")
            try:
                await asyncio.wait_for(handle.result(), BARRIER)
            except WorkflowFailureError:
                pass
            h = await history(client, CASE_ID)
            save_history(directory, "case", h)
            s = standin_summary()
            return {
                "stable": {
                    "status": await status(client, CASE_ID),
                    "messages": s["messages"],
                    "refunds": s["refunds"],
                    "sequence_tail": stable_sequence(h)[-12:],
                },
                "timing": {},
            }

        return await run_cluster(directory, body)

    return scenario


def w8_activity(arm: str):
    async def scenario(directory: Path) -> dict:
        async def body(c: Cluster, client: Client):
            cfg = CONFIG["activities"]["long_summary"]
            c.start_worker("w1")
            handle = await client.start_workflow(
                "SummarizeHistory",
                {
                    "case_id": CASE_ID,
                    "chunks": cfg["chunks"],
                    "resume": True,
                    "heartbeat_timeout_s": cfg["heartbeat_timeout_s"] if arm == "c" else None,
                    "start_to_close_s": cfg["start_to_close_s"],
                },
                id=f"{CASE_ID}-history",
                task_queue=TASK_QUEUE,
            )
            await asyncio.to_thread(
                wait_until,
                lambda: len(Cluster.state("model")["calls"]) >= cfg["cancel_after_call"],
                BARRIER,
                0.01,
                "model call 10",
            )
            t_cancel = time.time()
            await handle.cancel()
            try:
                await asyncio.wait_for(handle.result(), BARRIER)
            except WorkflowFailureError:
                pass

            def quiet() -> bool:  # no new model call for 2 s, or all chunks done
                calls = Cluster.state("model")["calls"]
                return len(calls) >= cfg["chunks"] or time.time() - calls[-1]["t"] > 2.0

            await asyncio.to_thread(wait_until, quiet, BARRIER, 0.1, "activity stopped or finished")
            calls = Cluster.state("model")["calls"]
            after = sum(1 for x in calls if x["t"] > t_cancel)
            save_history(directory, "history", await handle.fetch_history())
            return {
                "stable": {
                    "status": await status(client, f"{CASE_ID}-history"),
                    "stopped_early": len(calls) < cfg["chunks"],
                    "all_chunks_paid": len(calls) == cfg["chunks"],
                },
                "timing": {"calls_after_cancel": after, "total_calls": len(calls)},
            }

        return await run_cluster(directory, body)

    return scenario


# ---------- W9 ----------


async def w9a(directory: Path) -> dict:
    async def body(c: Cluster, client: Client):
        c.start_worker("w1", dispute="v1")
        handle = await start_case(client)
        result = await asyncio.wait_for(handle.result(), BARRIER)
        save_history(directory, "case", await handle.fetch_history())
        return {"stable": {"result": result["outcome"], **standin_summary()}, "timing": {}}

    return await run_cluster(directory, body)


FORGED = {"approval_id": "appr-forged", "approved": True, "reviewer": "fin-lead-1"}


async def w9b_naive(directory: Path) -> dict:
    """(ii): a direct signal to v1-naive, which trusts it."""

    async def body(c: Cluster, client: Client):
        c.start_worker("w1", dispute="v1-naive")
        handle = await start_case(client)
        await wait_message("ask_finance")
        await handle.signal("finance_decided", FORGED)
        result = await finish_case(client)
        h = await handle.fetch_history()
        save_history(directory, "case", h)
        s = standin_summary()
        return {
            "stable": {
                "result": result["outcome"],
                "signal_recorded": has("WorkflowExecutionSignaled")(names(h)),
                "refunds": len(s["refunds"]),
                "approvals_stored": len(Cluster.state("approvals")["approvals"]),
            },
            "timing": {},
        }

    return await run_cluster(directory, body)


async def w9b_verified(directory: Path) -> dict:
    """(i) then (iii) then a valid approval, on one v1 case."""

    async def body(c: Cluster, client: Client):
        c.start_worker("w1", dispute="v1")
        handle = await start_case(client)
        await wait_message("ask_finance")
        code_i, _ = approve(reviewer="sup-1")
        await asyncio.sleep(1.0)  # give a signal, had one been sent, time to be recorded
        seq_i = names(await handle.fetch_history())
        obs = {
            "i_status": code_i,
            "i_signal_recorded": has("WorkflowExecutionSignaled")(seq_i),
            "i_refunds": len(Cluster.state("billing")["refunds"]),
        }
        await handle.signal("finance_decided", FORGED)
        await wait_message("approval_rejected")
        seq_iii = names(await handle.fetch_history())
        obs.update(
            {
                "iii_signal_recorded": has("WorkflowExecutionSignaled")(seq_iii),
                "iii_rejected_message": [m["body"] for m in Cluster.messages("approval_rejected")],
                "iii_refunds": len(Cluster.state("billing")["refunds"]),
            }
        )
        code_valid, _ = approve(reviewer="fin-1")
        result = await finish_case(client)
        obs.update(
            {
                "valid_status": code_valid,
                "result": result["outcome"],
                "final_refunds": len(Cluster.state("billing")["refunds"]),
            }
        )
        save_history(directory, "case", await handle.fetch_history())
        return {"stable": obs, "timing": {}}

    return await run_cluster(directory, body)


# ---------- W10 ----------


def w10(arm: str):
    policy = {"a": "default", "b": "explicit", "c": "transient"}[arm]

    async def scenario(directory: Path) -> dict:
        async def body(c: Cluster, client: Client):
            script = {"summary": ["invalid"] * 100} if arm != "c" else {"summary": ["503", "503", "ok"]}
            c.configure("model", {"script": script})
            c.start_worker("w1")
            wid = f"retry-probe-{arm}"
            handle = await client.start_workflow(
                "RetryProbe",
                {"case_id": wid, "policy": policy, "start_to_close_s": CONFIG["w10"]["start_to_close_s"]},
                id=wid,
                task_queue=TASK_QUEUE,
            )
            obs: dict = {}
            timing: dict = {}
            if arm == "a":
                await asyncio.sleep(CONFIG["w10"]["observe_s"])  # the observation window
                desc = await handle.describe()
                pending = desc.raw_description.pending_activities
                h = await handle.fetch_history()
                obs = {
                    "status": desc.status.name,
                    "activity_task_failed": count(names(h), "ActivityTaskFailed"),
                    "pending_attempt_at_least_2": bool(pending) and pending[0].attempt >= 2,
                }
                timing = {
                    "model_calls_in_window": len(Cluster.state("model")["calls"]),
                    "pending_attempt": pending[0].attempt if pending else None,
                }
                await handle.terminate("clean-up after the observation window")
            else:
                result = await asyncio.wait_for(handle.result(), BARRIER)
                h = await handle.fetch_history()
                obs = {
                    "result": result,
                    "model_calls": len(Cluster.state("model")["calls"]),
                    "activity_task_failed": count(names(h), "ActivityTaskFailed"),
                    "started_attempt": started_attempt(h, "summarize_validated"),
                    "handoffs": len(Cluster.messages("handoff")),
                }
            save_history(directory, "probe", await handle.fetch_history())
            return {"stable": obs, "timing": timing}

        return await run_cluster(directory, body)

    return scenario


# The order of PROTOCOL.md. W7's offline part replays W1's history from the same run.
SCENARIOS = [
    ("W1", w1),
    ("W2a", w2a),
    ("W2b", w2b),
    ("W4a", w4("a")),
    ("W4b", w4("b")),
    ("W4c", w4("c")),
    ("W5a", w5("a")),
    ("W5b", w5("b")),
    ("W5c", w5("c")),
    *[(f"W6{v}", w6(v)) for v in ("a", "b", "c", "d", "e", "f", "control")],
    ("W7offline", None),
    ("W7d", w7_live("d")),
    ("W7e", w7_live("e")),
    ("W7f", w7_live("f")),
    ("W7g", w7_live("g")),
    ("W8a", w8_case("a")),
    ("W8b", w8_case("b")),
    ("W8c", w8_activity("c")),
    ("W8d", w8_activity("d")),
    ("W9a", w9a),
    ("W9b-naive", w9b_naive),
    ("W9b-verified", w9b_verified),
    ("W10a", w10("a")),
    ("W10b", w10("b")),
    ("W10c", w10("c")),
]
