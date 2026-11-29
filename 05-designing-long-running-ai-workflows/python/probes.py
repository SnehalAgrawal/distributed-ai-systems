"""Probe workflows: each isolates one behaviour of the engine or the SDK.

- SummarizeHistory: one long, heartbeating activity (W5, W8c/d).
- PromptProbe*: seven ways to decide which prompt version to use (W6).
- TimeoutProbe: one wait whose timeout is None, 24 h or 12 h, in three code versions (W7h-j).
- RetryProbe: one validated model call under three retry policies (W10).
"""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    import prompt_config
    from activities import (
        extract_payments,
        resolve_prompt,
        send_message,
        summarize_case,
        summarize_history,
        summarize_validated,
    )

QUICK = {
    "start_to_close_timeout": timedelta(seconds=3),
    "retry_policy": RetryPolicy(initial_interval=timedelta(seconds=0.5), maximum_attempts=5),
}


@workflow.defn
class SummarizeHistory:
    @workflow.run
    async def run(self, inp: dict) -> dict:
        hb = inp.get("heartbeat_timeout_s")
        return await workflow.execute_activity(
            summarize_history,
            {"case_id": inp["case_id"], "chunks": inp["chunks"], "resume": inp["resume"]},
            start_to_close_timeout=timedelta(seconds=inp["start_to_close_s"]),
            heartbeat_timeout=timedelta(seconds=hb) if hb else None,
            retry_policy=RetryPolicy(initial_interval=timedelta(seconds=0.5), maximum_attempts=3),
        )


class _PromptProbe:
    def __init__(self) -> None:
        self.go = False

    @workflow.signal(name="go")
    def proceed(self) -> None:
        self.go = True

    async def _version(self, inp: dict) -> str:
        raise NotImplementedError

    async def _run(self, inp: dict) -> dict:
        version = await self._version(inp)
        steps = inp["prompts"][version]["steps"]
        for step in steps:
            if step == "extract_payments":
                await workflow.execute_activity(extract_payments, {"case_id": inp["case_id"]}, **QUICK)
            else:
                await workflow.execute_activity(
                    summarize_case, {"case_id": inp["case_id"], "prompt_version": version}, **QUICK
                )
        await workflow.wait_condition(lambda: self.go)
        return {"version": version, "steps": steps}


@workflow.defn
class PromptProbeClock(_PromptProbe):
    async def _version(self, inp):
        self.route = "night" if datetime.now().hour >= 17 else "day"  # W6a: the clock, read in workflow code
        return "summary-v3"

    @workflow.run
    async def run(self, inp: dict) -> dict:
        return await self._run(inp)


@workflow.defn
class PromptProbeUuid(_PromptProbe):
    async def _version(self, inp):
        self.key = f"{inp['case_id']}:refund:{uuid.uuid4()}"  # W6b: a random id, made in workflow code
        return "summary-v3"

    @workflow.run
    async def run(self, inp: dict) -> dict:
        return await self._run(inp)


@workflow.defn
class PromptProbeFile(_PromptProbe):
    async def _version(self, inp):
        return Path(inp["prompt_file"]).read_text().strip()  # W6c: a file, read in workflow code

    @workflow.run
    async def run(self, inp: dict) -> dict:
        return await self._run(inp)


@workflow.defn
class PromptProbeSqlite(_PromptProbe):
    async def _version(self, inp):
        db = sqlite3.connect(inp["prompt_db"])  # W6d: a database, read in workflow code
        try:
            return db.execute("SELECT version FROM prompt").fetchone()[0]
        finally:
            db.close()

    @workflow.run
    async def run(self, inp: dict) -> dict:
        return await self._run(inp)


@workflow.defn
class PromptProbeImport(_PromptProbe):
    async def _version(self, inp):
        return prompt_config.PROMPT_VERSION  # W6e: read from a file when the worker imported the module

    @workflow.run
    async def run(self, inp: dict) -> dict:
        return await self._run(inp)


@workflow.defn
class PromptProbeActivity(_PromptProbe):
    async def _version(self, inp):
        # W6f: resolved in an activity, so the version is recorded and replay reads it back.
        return await workflow.execute_activity(resolve_prompt, {"prompt_db": inp["prompt_db"]}, **QUICK)

    @workflow.run
    async def run(self, inp: dict) -> dict:
        return await self._run(inp)


@workflow.defn
class PromptProbeControl(_PromptProbe):
    async def _version(self, inp):
        self.route = "night" if workflow.now().hour >= 17 else "day"  # replay-safe clock
        self.key = f"{inp['case_id']}:refund:{workflow.uuid4()}"  # replay-safe id
        return "summary-v3"

    @workflow.run
    async def run(self, inp: dict) -> dict:
        return await self._run(inp)


PROMPT_PROBES = {
    "a": PromptProbeClock,
    "b": PromptProbeUuid,
    "c": PromptProbeFile,
    "d": PromptProbeSqlite,
    "e": PromptProbeImport,
    "f": PromptProbeActivity,
    "control": PromptProbeControl,
}


class _TimeoutProbe:
    TIMEOUT_HOURS: float | None = None

    def __init__(self) -> None:
        self.go = False

    @workflow.signal(name="go")
    def proceed(self) -> None:
        self.go = True

    async def _run(self, inp: dict) -> str:
        timeout = None
        if self.TIMEOUT_HOURS is not None:
            timeout = timedelta(seconds=self.TIMEOUT_HOURS * inp["seconds_per_hour"])
        outcome = "signalled"
        try:
            await workflow.wait_condition(lambda: self.go, timeout=timeout)
        except asyncio.TimeoutError:
            outcome = "timed_out"
        wid = workflow.info().workflow_id
        await workflow.execute_activity(
            send_message,
            {"case_id": wid, "kind": "probe_done", "to": "case_record", "key": f"{wid}:probe_done:1"},
            **QUICK,
        )
        return outcome


@workflow.defn(name="TimeoutProbe")
class TimeoutProbeNone(_TimeoutProbe):
    TIMEOUT_HOURS = None

    @workflow.run
    async def run(self, inp: dict) -> str:
        return await self._run(inp)


@workflow.defn(name="TimeoutProbe")
class TimeoutProbe24(_TimeoutProbe):
    TIMEOUT_HOURS = 24

    @workflow.run
    async def run(self, inp: dict) -> str:
        return await self._run(inp)


@workflow.defn(name="TimeoutProbe")
class TimeoutProbe12(_TimeoutProbe):
    TIMEOUT_HOURS = 12

    @workflow.run
    async def run(self, inp: dict) -> str:
        return await self._run(inp)


TIMEOUT_PROBES = {"none": TimeoutProbeNone, "24": TimeoutProbe24, "12": TimeoutProbe12}


@workflow.defn
class RetryProbe:
    @workflow.run
    async def run(self, inp: dict) -> dict:
        options: dict = {"start_to_close_timeout": timedelta(seconds=inp["start_to_close_s"])}
        if inp["policy"] == "explicit":
            options["retry_policy"] = RetryPolicy(maximum_attempts=3, non_retryable_error_types=["SummaryInvalid"])
        elif inp["policy"] == "transient":
            options["retry_policy"] = RetryPolicy(initial_interval=timedelta(seconds=0.5), maximum_attempts=3)
        # policy "default": no retry_policy, so the server's default applies.
        try:
            result = await workflow.execute_activity(summarize_validated, {"case_id": inp["case_id"]}, **options)
        except ActivityError as err:
            cause = err.cause
            if isinstance(cause, ApplicationError) and cause.type == "SummaryInvalid":
                wid = workflow.info().workflow_id
                await workflow.execute_activity(
                    send_message,
                    {
                        "case_id": wid,
                        "kind": "handoff",
                        "to": "finance",
                        "key": f"{wid}:handoff:1",
                        "body": "summary failed validation",
                    },
                    **QUICK,
                )
                return {"outcome": "handed_over"}
            raise
        return {"outcome": "summarized", "attempt": result["attempt"]}


ALL = [SummarizeHistory, RetryProbe, *PROMPT_PROBES.values()]
