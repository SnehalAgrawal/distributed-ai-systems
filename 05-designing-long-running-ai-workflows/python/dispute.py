"""The dispute case as a Temporal workflow, in four code versions that share the type name DisputeCase.

- v1: the case as designed (verifies every approval it receives).
- v1-naive: v1 without verify_approval (W9b ii: trusts any well-formed signal).
- v2-unpatched: v1 plus fraud_check before issue_refund, added without a patch (W7).
- v2-patched: the same step behind workflow.patched("fraud-check-before-refund") (W7).

The workflow decides what happens and when. Every model call, message, lookup and refund is an
activity, whose result is recorded in the event history and read back on replay.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from activities import draft_confirmation, fraud_check, issue_refund, send_message, summarize_case, verify_approval


def activity_options(settings: dict, kind: str) -> dict:
    a = settings["activities"][kind]
    return {
        "start_to_close_timeout": timedelta(seconds=a["start_to_close_s"]),
        "retry_policy": RetryPolicy(
            initial_interval=timedelta(seconds=a["initial_interval_s"]),
            maximum_attempts=a["maximum_attempts"],
            non_retryable_error_types=a.get("non_retryable", []),
        ),
    }


def case_time(settings: dict, hours: float) -> timedelta:
    """Case hours to real time (1 h = seconds_per_hour s). The value comes from the recorded input."""
    return timedelta(seconds=hours * settings["seconds_per_hour"])


class _DisputeCase:
    VERIFY = True
    FRAUD = "none"  # "none", "always" (v2-unpatched) or "patched" (v2-patched)

    def __init__(self) -> None:
        self.decision: dict | None = None
        self.is_settled = False
        self.has_replied = False
        self.refund_issued = False
        self.rejections = 0

    @workflow.signal
    def finance_decided(self, decision: dict) -> None:
        # Any client that can reach the engine can send this. Who may approve is checked by the
        # approval API before it signals, and verify_approval checks the record again here.
        self.decision = decision

    @workflow.signal
    def settled(self) -> None:
        self.is_settled = True

    @workflow.signal
    def customer_replied(self) -> None:
        self.has_replied = True

    async def _message(self, kind: str, to: str, n: int = 1, body: str = "") -> None:
        # The key comes from the case id, the kind and a step number: every retry sends the same key.
        await workflow.execute_activity(
            send_message,
            {
                "case_id": self.case["case_id"],
                "kind": kind,
                "to": to,
                "key": f"{self.case['case_id']}:{kind}:{n}",
                "body": body,
            },
            **activity_options(self.settings, "quick"),
        )

    async def _wait_for_decision(self) -> dict | None:
        """Wait for a verified decision: 24 h, a reminder, 24 h, an escalation, 168 h, then give up."""
        stages = (("finance_reminder", "reminder"), ("finance_escalation", "escalation"), ("finance_final", None))
        for wait, on_timeout in stages:
            deadline = workflow.now() + case_time(self.settings, self.settings["waits_hours"][wait])
            while True:
                remaining = deadline - workflow.now()
                if remaining <= timedelta(0):
                    break
                try:
                    await workflow.wait_condition(lambda: self.decision is not None, timeout=remaining)
                except asyncio.TimeoutError:
                    break
                decision, self.decision = self.decision, None
                if self.VERIFY:
                    check = await workflow.execute_activity(
                        verify_approval,
                        {
                            "approval_id": decision.get("approval_id"),
                            "approved": decision.get("approved"),
                            "case_id": self.case["case_id"],
                            "charge_id": self.case["refund"]["charge_id"],
                            "amount_cents": self.case["refund"]["amount_cents"],
                        },
                        **activity_options(self.settings, "quick"),
                    )
                    if not check["valid"]:
                        self.rejections += 1
                        await self._message("approval_rejected", "finance", self.rejections, check["reason"])
                        continue  # keep waiting, under the same deadline
                return decision
            if on_timeout:
                await self._message(on_timeout, "finance")
        return None

    async def _case(self, inp: dict) -> dict:
        summary = await workflow.execute_activity(
            summarize_case,
            {"case_id": self.case["case_id"], "prompt_version": inp["prompt_version"]},
            **activity_options(self.settings, "model_call"),
        )
        await self._message("ask_finance", "finance", body=summary["text"])

        decision = await self._wait_for_decision()
        if decision is None:
            # Silence is not consent: nothing is refunded, and the customer is told.
            await self._message("expired", "customer")
            return {"outcome": "expired"}
        if not decision.get("approved"):
            await self._message("declined", "customer")
            return {"outcome": "declined"}

        refund_args = {
            "case_id": self.case["case_id"],
            "charge_id": self.case["refund"]["charge_id"],
            "amount_cents": self.case["refund"]["amount_cents"],
        }
        if self.FRAUD == "always" or (self.FRAUD == "patched" and workflow.patched("fraud-check-before-refund")):
            await workflow.execute_activity(fraud_check, refund_args, **activity_options(self.settings, "quick"))
        # The key comes from recorded data, so every replay and retry sends the same one.
        refund = await workflow.execute_activity(
            issue_refund,
            {**refund_args, "key": f"{self.case['case_id']}:refund:{self.case['refund']['charge_id']}"},
            **activity_options(self.settings, "refund"),
        )
        self.refund_issued = True

        try:
            await workflow.wait_condition(
                lambda: self.is_settled, timeout=case_time(self.settings, self.settings["waits_hours"]["settlement"])
            )
        except asyncio.TimeoutError:
            await self._message("handoff", "finance", body="settlement not confirmed")
            return {"outcome": "settlement_unconfirmed", "refund": refund}

        draft = await workflow.execute_activity(
            draft_confirmation,
            {"case_id": self.case["case_id"]},
            **activity_options(self.settings, "model_call"),
        )
        await self._message("confirmation", "customer", body=draft["text"])
        try:
            await workflow.wait_condition(
                lambda: self.has_replied,
                timeout=case_time(self.settings, self.settings["waits_hours"]["customer_reply"]),
            )
        except asyncio.TimeoutError:
            pass
        await self._message("close_ticket", "helpdesk")
        return {"outcome": "refunded", "refund": refund}

    async def _run(self, inp: dict) -> dict:
        self.case = inp["case"]
        self.settings = inp["settings"]
        try:
            return await self._case(inp)
        except asyncio.CancelledError:
            # Cancellation is a step: tell finance, record the outcome, then close as cancelled.
            reason = {"reason": "customer withdrew the dispute", "refund_issued": self.refund_issued}
            await self._message("handoff", "finance", body=json.dumps(reason, sort_keys=True))
            kind = "cancelled_after_refund" if self.refund_issued else "cancelled_before_refund"
            await self._message(kind, "case_record")
            raise


@workflow.defn(name="DisputeCase")
class DisputeV1(_DisputeCase):
    @workflow.run
    async def run(self, inp: dict) -> dict:
        return await self._run(inp)


@workflow.defn(name="DisputeCase")
class DisputeV1Naive(_DisputeCase):
    VERIFY = False

    @workflow.run
    async def run(self, inp: dict) -> dict:
        return await self._run(inp)


@workflow.defn(name="DisputeCase")
class DisputeV2Unpatched(_DisputeCase):
    FRAUD = "always"

    @workflow.run
    async def run(self, inp: dict) -> dict:
        return await self._run(inp)


@workflow.defn(name="DisputeCase")
class DisputeV2Patched(_DisputeCase):
    FRAUD = "patched"

    @workflow.run
    async def run(self, inp: dict) -> dict:
        return await self._run(inp)


VERSIONS = {
    "v1": DisputeV1,
    "v1-naive": DisputeV1Naive,
    "v2-unpatched": DisputeV2Unpatched,
    "v2-patched": DisputeV2Patched,
}
