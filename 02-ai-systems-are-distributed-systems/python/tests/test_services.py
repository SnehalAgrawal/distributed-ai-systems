"""Each service's own rules: payments' idempotency, retrieval's index, the model stand-in's script and capacity."""

import json
import threading
import unittest

from shared.config import load_config
from tests.support import Stack

REFUND = {"charge_id": "PAY-5006", "amount_cents": 2500}
SOURCES = [{"article_id": "a", "version": 1, "title": "T", "body": "One. A refund for a duplicate charge."}]


class Payments(unittest.TestCase):
    def test_same_key_replays_different_body_rejected(self):
        with Stack(("payments",)) as s:
            key = {"Idempotency-Key": "CASE-1:refund"}
            first = s.request("payments", "POST", "/refunds", REFUND, headers=key)
            again = s.request("payments", "POST", "/refunds", REFUND, headers=key)
            other = s.request("payments", "POST", "/refunds", {**REFUND, "amount_cents": 100}, headers=key)
            self.assertEqual((first.status, first.body["replayed"]), (201, False))
            self.assertEqual(
                (again.status, again.body["replayed"], again.body["refund_id"]), (200, True, first.body["refund_id"])
            )
            self.assertEqual((other.status, other.body["error"]), (422, "idempotency_key_reused"))
            self.assertEqual(len(s.request("payments", "GET", "/refunds").body["refunds"]), 1)

    def test_refundable_check(self):
        with Stack(("payments",)) as s:
            self.assertEqual(s.request("payments", "POST", "/refunds", REFUND).status, 201)
            r = s.request("payments", "POST", "/refunds", REFUND)
            self.assertEqual((r.status, r.body["error"]), (409, "exceeds_refundable"))
            s.request("payments", "POST", "/admin/settings", {"enforce_refundable": False})
            self.assertEqual(s.request("payments", "POST", "/refunds", REFUND).status, 201)
            self.assertEqual(len(s.request("payments", "GET", "/refunds").body["refunds"]), 2)

    def test_concurrent_same_key_one_refund(self):
        with Stack(("payments",)) as s:
            statuses = []

            def send():
                statuses.append(
                    s.request(
                        "payments", "POST", "/refunds", REFUND, headers={"Idempotency-Key": "CASE-2:refund"}
                    ).status
                )

            threads = [threading.Thread(target=send) for _ in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(sorted(statuses), [200, 200, 200, 200, 201])
            self.assertEqual(len(s.request("payments", "GET", "/refunds").body["refunds"]), 1)

    def test_lookup_by_key(self):
        with Stack(("payments",)) as s:
            s.request("payments", "POST", "/refunds", REFUND, headers={"Idempotency-Key": "CASE-3:refund"})
            found = s.request("payments", "GET", "/refunds?idempotency_key=CASE-3%3Arefund").body["refunds"]
            missing = s.request("payments", "GET", "/refunds?idempotency_key=nope").body["refunds"]
            self.assertEqual((len(found), len(missing)), (1, 0))


class Retrieval(unittest.TestCase):
    def test_each_question_finds_its_article(self):
        q = load_config()["questions"]
        with Stack(("retrieval",)) as s:
            for question, article in (
                (q["refund_time"], "hc-duplicate-charges"),
                (q["price"], "hc-pro-plan"),
                (q["discount"], "hc-holiday-discount"),
            ):
                hits = s.request("retrieval", "POST", "/search", {"query": question, "k": 2}).body["results"]
                self.assertEqual(hits[0]["article_id"], article, question)

    def test_edit_leaves_the_index_stale_until_reindex(self):
        with Stack(("retrieval",)) as s:
            s.request("retrieval", "PUT", "/articles/hc-pro-plan", {"body": "The Pro plan costs $30 per month."})
            stale = s.request("retrieval", "GET", "/index/status").body["stale"]
            self.assertEqual(
                [(x["article_id"], x["indexed_version"], x["source_version"]) for x in stale], [("hc-pro-plan", 1, 2)]
            )
            s.request("retrieval", "POST", "/reindex")
            self.assertEqual(s.request("retrieval", "GET", "/index/status").body["stale"], [])

    def test_out_of_order_events(self):
        for mode, expected in (
            ("arrival", {"version": 2, "tombstone": 0}),
            ("versioned", {"version": 3, "tombstone": 1}),
        ):
            with Stack(("retrieval",)) as s:
                a = "hc-holiday-discount"
                s.request("retrieval", "PUT", f"/articles/{a}", {"body": "Until January 12."})
                s.request("retrieval", "DELETE", f"/articles/{a}")
                events = s.request("retrieval", "GET", f"/history?article_id={a}").body["events"]
                for event in (events[2], events[1]):  # the delete arrives first
                    s.request("retrieval", "POST", f"/index/apply?mode={mode}", event)
                held = s.request("retrieval", "GET", f"/index/entries/{a}").body["held"]
                self.assertEqual({k: held[k] for k in ("version", "tombstone")}, expected, mode)


class Tombstones(unittest.TestCase):
    def test_a_rebuild_keeps_the_tombstone(self):
        # ADDENDUM-1, A4
        with Stack(("retrieval",)) as s:
            a = "hc-holiday-discount"
            s.request("retrieval", "PUT", f"/articles/{a}", {"body": "Until January 12."})
            s.request("retrieval", "DELETE", f"/articles/{a}")
            events = s.request("retrieval", "GET", f"/history?article_id={a}").body["events"]
            s.request("retrieval", "POST", "/index/apply?mode=versioned", events[2])
            s.request("retrieval", "POST", "/reindex")
            late = s.request("retrieval", "POST", "/index/apply?mode=versioned", events[1]).body
            held = s.request("retrieval", "GET", f"/index/entries/{a}").body["held"]
            self.assertFalse(late["applied"])
            self.assertEqual((held["version"], held["tombstone"]), (3, 1))


class Model(unittest.TestCase):
    def test_wording_alternates_and_script_is_followed(self):
        with Stack(("model",)) as s:
            body = {"question": "How long does a refund take?", "sources": SOURCES}
            texts = [s.request("model", "POST", "/generate", body).body["text"] for _ in range(3)]
            self.assertNotEqual(texts[0], texts[1])
            self.assertEqual(texts[0], texts[2])
            self.assertIn("A refund for a duplicate charge.", texts[0])  # the sentence sharing the most terms
            s.request("model", "POST", "/admin/settings", {"decision_script": ["PAY-5007"]})
            decide = {"charges": ["PAY-5006", "PAY-5007"], "amount_cents": 2500}
            picks = [s.request("model", "POST", "/decide", decide).body["charge_id"] for _ in range(2)]
            self.assertEqual(picks, ["PAY-5007", "PAY-5006"])  # the script, then the default

    def test_capacity_makes_extra_requests_wait(self):
        with Stack(("model",)) as s:
            body = {"question": "refund", "sources": SOURCES}
            threads = [threading.Thread(target=s.request, args=("model", "POST", "/generate", body)) for _ in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            served = [
                json.loads(line)
                for line in s.log_text().splitlines()
                if '"event":"served"' in line and '"op":"generate"' in line
            ]
        self.assertEqual(len(served), 3)
        waits = sorted(x["queue_wait_ms"] for x in served)
        self.assertLess(waits[1], 100)  # two slots: two start at once
        self.assertGreaterEqual(waits[2], 100)  # the third waits for a slot (one generation is 200 ms)


if __name__ == "__main__":
    unittest.main()
