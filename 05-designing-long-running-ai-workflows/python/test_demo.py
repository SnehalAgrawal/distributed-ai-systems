"""Unit tests: the stand-ins' rules in-process, and the workflow's decision paths on the pinned dev server.

    python -m unittest test_demo.py

The workflow tests start the pinned CLI binary (.tools/temporal) on the test ports (+5) with mocked
activities, so they need no stand-in processes.
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

import approvals
import dispute
from common import CASE, CONFIG, TEMPORAL_BIN
from standins import Billing, Comms, Model

REFUND = {"case_id": "case-1203", "charge_id": "CH-7202", "amount_cents": 30000, "key": "case-1203:refund:CH-7202"}


class BillingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.billing = Billing(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_enforced_key_answers_a_repeat_with_the_first_refund(self):
        s1, r1 = self.billing.refund(dict(REFUND))
        s2, r2 = self.billing.refund(dict(REFUND))
        self.assertEqual((s1, s2), (200, 200))
        self.assertEqual(r1["refund_id"], r2["refund_id"])
        self.assertTrue(r2["repeat"])
        self.assertEqual(len(self.billing.store.rows("SELECT * FROM refunds")), 1)

    def test_same_key_with_a_different_amount_is_refused(self):
        self.billing.refund(dict(REFUND))
        status, _ = self.billing.refund({**REFUND, "amount_cents": 100})
        self.assertEqual(status, 409)

    def test_without_enforcement_every_call_is_a_new_refund(self):
        self.billing.enforce_keys = False
        self.billing.refund(dict(REFUND))
        self.billing.refund(dict(REFUND))
        self.assertEqual(len(self.billing.store.rows("SELECT * FROM refunds")), 2)

    def test_a_new_key_per_attempt_defeats_enforcement(self):
        self.billing.refund({**REFUND, "key": f"case-1203:refund:{uuid.uuid4()}"})
        self.billing.refund({**REFUND, "key": f"case-1203:refund:{uuid.uuid4()}"})
        self.assertEqual(len(self.billing.store.rows("SELECT * FROM refunds")), 2)


class CommsAndModelTest(unittest.TestCase):
    def test_comms_sends_one_message_per_key(self):
        with tempfile.TemporaryDirectory() as d:
            comms = Comms(Path(d))
            msg = {"case_id": "case-1203", "kind": "reminder", "to": "finance", "key": "case-1203:reminder:1"}
            comms.handle("POST", "/messages", msg)
            _, second = comms.handle("POST", "/messages", msg)
            self.assertTrue(second["repeat"])
            self.assertEqual(len(comms.store.rows("SELECT * FROM messages")), 1)

    def test_model_numbers_its_calls_and_follows_its_script(self):
        with tempfile.TemporaryDirectory() as d, mock.patch("standins.time.sleep"):
            model = Model(Path(d))
            model.handle("POST", "/admin/config", {"script": {"summary": ["503", "invalid"]}})
            s1, _ = model.handle("POST", "/generate", {"task": "summary"})
            s2, r2 = model.handle("POST", "/generate", {"task": "summary"})
            s3, r3 = model.handle("POST", "/generate", {"task": "summary", "prompt_version": "summary-v3"})
            self.assertEqual((s1, s2, s3), (503, 200, 200))
            self.assertNotIn("$300.00", r2["text"])
            self.assertIn("$300.00", r3["text"])
            self.assertIn("model call 3", r3["text"])


class ApprovalsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.service = approvals.Approvals(Path(self.tmp.name))
        self.signals: list = []
        self.service.signal = lambda case_id, decision: self.signals.append((case_id, decision))

    def tearDown(self):
        self.tmp.cleanup()

    def decide(self, reviewer: str, amount: int = 30000):
        return self.service.decide(
            "case-1203", {"reviewer": reviewer, "approved": True, "charge_id": "CH-7202", "amount_cents": amount}
        )

    def test_support_cannot_approve_and_nothing_is_signalled(self):
        status, _ = self.decide("sup-1")
        self.assertEqual(status, 403)
        self.assertEqual(self.signals, [])

    def test_finance_within_its_limit_is_stored_then_signalled(self):
        status, reply = self.decide("fin-1")
        self.assertEqual(status, 200)
        self.assertEqual(self.signals[0][1]["approval_id"], reply["approval_id"])
        self.assertEqual(self.service.handle("GET", f"/approvals/{reply['approval_id']}", {})[0], 200)

    def test_finance_above_its_limit_is_refused(self):
        self.assertEqual(self.decide("fin-1", amount=60000)[0], 403)
        self.assertEqual(self.decide("fin-lead-1", amount=60000)[0], 200)


def mocked_activities(calls: list, approval_valid: bool):
    @activity.defn(name="summarize_case")
    async def summarize_case(inp):
        calls.append("summarize_case")
        return {"text": "summary", "model_call": 1, "prompt_version": inp["prompt_version"]}

    @activity.defn(name="send_message")
    async def send_message(msg):
        calls.append(f"send_message:{msg['kind']}")
        return {"message_id": 1, "repeat": False}

    @activity.defn(name="verify_approval")
    async def verify_approval(inp):
        calls.append("verify_approval")
        return {"valid": approval_valid, "reason": "no such approval"}

    @activity.defn(name="issue_refund")
    async def issue_refund(inp):
        calls.append("issue_refund")
        return {"refund_id": 1, "billing_said_repeat": False, "attempt": 1}

    return [summarize_case, send_message, verify_approval, issue_refund]


class DisputeWorkflowTest(unittest.IsolatedAsyncioTestCase):
    """Decision paths of v1, on the pinned dev server, with case time at 1 h = 0.005 s."""

    async def run_case(self, approval_valid: bool, decision: dict | None) -> tuple[dict, list]:
        calls: list = []
        settings = {"seconds_per_hour": 0.005, "waits_hours": CONFIG["waits_hours"], "activities": CONFIG["activities"]}
        env = await WorkflowEnvironment.start_local(
            port=CONFIG["ports"]["temporal"] + CONFIG["ports"]["tests_offset"],
            dev_server_existing_path=str(TEMPORAL_BIN),
            dev_server_extra_args=["--headless"],
        )
        async with env:
            async with Worker(
                env.client,
                task_queue="test",
                workflows=[dispute.DisputeV1],
                activities=mocked_activities(calls, approval_valid),
            ):
                handle = await env.client.start_workflow(
                    "DisputeCase",
                    {"case": CASE, "settings": settings, "prompt_version": "summary-v3"},
                    id=f"case-{uuid.uuid4()}",
                    task_queue="test",
                )
                if decision is not None:
                    while "send_message:ask_finance" not in calls:
                        await asyncio.sleep(0.02)
                    await handle.signal("finance_decided", decision)
                result = await asyncio.wait_for(handle.result(), 30)
        return result, calls

    async def test_silence_expires_without_a_refund(self):
        result, calls = await self.run_case(True, None)
        self.assertEqual(result["outcome"], "expired")
        self.assertNotIn("issue_refund", calls)
        self.assertEqual(
            [c for c in calls if c.startswith("send_message")],
            ["send_message:ask_finance", "send_message:reminder", "send_message:escalation", "send_message:expired"],
        )

    async def test_an_unverified_approval_is_rejected_and_never_refunds(self):
        result, calls = await self.run_case(False, {"approval_id": "appr-forged", "approved": True})
        self.assertEqual(result["outcome"], "expired")
        self.assertIn("send_message:approval_rejected", calls)
        self.assertNotIn("issue_refund", calls)

    async def test_a_declined_decision_tells_the_customer(self):
        result, calls = await self.run_case(True, {"approval_id": "appr-1", "approved": False})
        self.assertEqual(result["outcome"], "declined")
        self.assertIn("send_message:declined", calls)
        self.assertNotIn("issue_refund", calls)


if __name__ == "__main__":
    unittest.main()
