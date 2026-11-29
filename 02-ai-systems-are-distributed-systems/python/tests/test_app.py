"""The application service with real dependencies (in threads): answers, idempotency, refund policies, logging."""

import threading
import time
import unittest

from shared.config import load_config
from tests.support import Stack

QUESTION = load_config()["questions"]["refund_time"]


class Ask(unittest.TestCase):
    def test_answer_and_stored_request(self):
        with Stack() as s:
            r = s.request("app", "POST", "/ask", {"question": QUESTION}, request_id="t-1")
            self.assertEqual((r.status, r.body["state"], r.body["request_id"]), (200, "answered", "t-1"))
            stored = s.request("app", "GET", "/requests/t-1").body
            self.assertEqual(stored["state"], "answered")
            self.assertNotIn(QUESTION, s.log_text(), "question text must never be logged")
            self.assertNotIn(r.body["answer"], s.log_text(), "answer text must never be logged")

    def test_idempotency_key(self):
        with Stack() as s:
            s.request("model", "POST", "/admin/faults", {"op": "generate", "mode": "slow", "seconds": 0.6, "times": 1})
            key = {"Idempotency-Key": "k-1"}
            first = s.request("app", "POST", "/ask", {"question": QUESTION}, timeout=0.2, headers=key)
            self.assertEqual(first.category, "timeout")
            busy = s.request("app", "POST", "/ask", {"question": QUESTION}, headers=key)
            self.assertEqual((busy.status, busy.body["error"]), (409, "in_progress"))
            time.sleep(0.8)
            done = s.request("app", "POST", "/ask", {"question": QUESTION}, headers=key)
            self.assertEqual((done.status, done.headers.get("idempotent-replayed")), (200, "true"))
            other = s.request("app", "POST", "/ask", {"question": "Something else entirely?"}, headers=key)
            self.assertEqual((other.status, other.body["error"]), (422, "idempotency_key_reused"))
            self.assertEqual(s.request("model", "GET", "/admin/stats").body["served"]["generate"], 1)

    def test_reused_request_id_is_refused_and_claims_nothing(self):
        # ADDENDUM-1, A2
        with Stack() as s:
            self.assertEqual(s.request("app", "POST", "/ask", {"question": QUESTION}, request_id="r1").status, 200)
            again = s.request("app", "POST", "/ask", {"question": QUESTION}, request_id="r1")
            with_key = s.request(
                "app", "POST", "/ask", {"question": QUESTION}, request_id="r1", headers={"Idempotency-Key": "K2"}
            )
            self.assertEqual((again.status, again.body["error"]), (409, "request_id_in_use"))
            self.assertEqual((with_key.status, with_key.body["error"]), (409, "request_id_in_use"))
            fresh = s.request(
                "app", "POST", "/ask", {"question": QUESTION}, request_id="r2", headers={"Idempotency-Key": "K2"}
            )
            self.assertEqual((fresh.status, fresh.body["state"]), (200, "answered"))
            self.assertNotIn('"event":"error"', s.log_text())

    def test_a_request_that_raises_ends_failed_and_frees_its_key(self):
        # ADDENDUM-2, B2
        with Stack() as s:
            app = s.services["app"]
            original = app._answer

            def broken(*args):
                raise RuntimeError("a bug in the app")

            app._answer = broken
            r = s.request(
                "app", "POST", "/ask", {"question": QUESTION}, request_id="f1", headers={"Idempotency-Key": "K9"}
            )
            self.assertEqual(r.status, 500)
            self.assertEqual(s.request("app", "GET", "/requests/f1").body["state"], "failed")
            app._answer = original
            again = s.request(
                "app", "POST", "/ask", {"question": QUESTION}, request_id="f2", headers={"Idempotency-Key": "K9"}
            )
            self.assertEqual((again.status, again.body["state"]), (200, "answered"))
            self.assertNotIn("a bug in the app", s.log_text())

    def test_degraded_and_handed_over(self):
        with Stack() as s:
            s.request("model", "POST", "/admin/faults", {"op": "generate", "mode": "error", "status": 503})
            r = s.request("app", "POST", "/ask", {"question": QUESTION})
            self.assertEqual((r.body["state"], r.body["sources"][0]["title"]), ("degraded", "Duplicate charges"))
            r = s.request("app", "POST", "/ask", {"question": "Zebra quantum xylophone?"})
            self.assertEqual((r.body["state"], r.body["reason"]), ("handed_over", "no_sources"))


class Refunds(unittest.TestCase):
    def refund(self, policy, enforce=True, script=None):
        with Stack() as s:
            s.request("payments", "POST", "/admin/settings", {"enforce_refundable": enforce})
            if script:
                s.request("model", "POST", "/admin/settings", {"decision_script": script})
            s.request("payments", "POST", "/admin/faults", {"op": "refund", "mode": "commit_then_reset", "times": 1})
            r = s.request("app", "POST", "/cases/CASE-311/refund", {"policy": policy})
            held = s.request("payments", "GET", "/refunds").body["refunds"]
            return r.body, [x["charge_id"] for x in held]

    def test_safe_policy_leaves_one_refund(self):
        body, held = self.refund("safe")
        self.assertEqual((body["state"], held), ("refunded", ["PAY-5006"]))
        self.assertTrue(body["attempts"][1]["replayed"])

    def test_blind_retry_leaves_two(self):
        body, held = self.refund("naive", enforce=False)
        self.assertEqual((body["state"], held), ("refunded", ["PAY-5006", "PAY-5006"]))

    def test_redecide_refunds_another_charge(self):
        body, held = self.refund("redecide", script=["PAY-5006", "PAY-5007"])
        self.assertEqual(sorted(held), ["PAY-5006", "PAY-5007"])

    def test_unknown_then_reconcile(self):
        with Stack() as s:
            s.request(
                "payments", "POST", "/admin/faults", {"op": "refund", "mode": "delay", "seconds": 1.3, "times": 1}
            )
            r = s.request("app", "POST", "/cases/CASE-311/refund", {"policy": "lookup_only"})
            self.assertEqual(r.body["state"], "outcome_unknown")
            self.assertNotIn("declined", r.body["message"])
            time.sleep(0.6)
            again = s.request("app", "POST", "/cases/CASE-311/reconcile")
            self.assertEqual(again.body["state"], "refunded")

    def test_concurrent_refunds_record_one_decision(self):
        # ADDENDUM-1, A1
        with Stack() as s:
            s.request("model", "POST", "/admin/settings", {"decision_script": ["PAY-5006", "PAY-5007"]})
            replies, barrier = [None, None], threading.Barrier(2)

            def send(i):
                barrier.wait()
                replies[i] = s.request("app", "POST", "/cases/CASE-311/refund", {"policy": "safe"})

            threads = [threading.Thread(target=send, args=(i,)) for i in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            case = s.request("app", "GET", "/cases/CASE-311").body
            held = s.request("payments", "GET", "/refunds").body["refunds"]
            self.assertEqual(len(case["decisions"]), 1)
            self.assertEqual([r.body["state"] for r in replies], ["refunded", "refunded"])
            self.assertEqual([x["charge_id"] for x in held], [case["decision_charge"]])

    def test_unknown_policy_rejected(self):
        with Stack() as s:
            r = s.request("app", "POST", "/cases/CASE-311/refund", {"policy": "yolo"})
            self.assertEqual(r.status, 400)


if __name__ == "__main__":
    unittest.main()
