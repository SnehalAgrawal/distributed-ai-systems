"""Unit tests: python -m unittest test_demo -v"""

import unittest

import noisy_t3
import platform_t1 as p
from bm25 import Index
from common import terms, world


class Text(unittest.TestCase):
    def test_terms(self):
        self.assertEqual(terms("Is there a credit for the SSO outage?"), ["credit", "sso", "outage"])

    def test_worlds_change_only_what_they_say(self):
        """Every section: W2 and the post-freeze worlds change only globex's data, PC only acme's."""

        def flat(d, pre=""):
            if isinstance(d, dict):
                for k, v in d.items():
                    yield from flat(v, f"{pre}/{k}")
            elif isinstance(d, list):
                for i, v in enumerate(d):
                    yield from flat(v, f"{pre}[{i}]")
            else:
                yield pre, d

        w1 = dict(flat(world("W1")))
        for name, owner in (
            ("W2", "globex"),
            ("W2_tags_only", "globex"),
            ("W2_unrelated_doc", "globex"),
            ("PC", "acme"),
        ):
            w = dict(flat(world(name)))
            changed = [k for k in set(w1) | set(w) if w1.get(k) != w.get(k) and k != "/canary_tag"]
            self.assertTrue(changed, name)
            self.assertTrue(all(f"/{owner}" in k for k in changed), (name, changed))


class Bm25(unittest.TestCase):
    def test_filter_in_query_ranks_only_the_owner_but_uses_shared_statistics(self):
        docs = [("a1", "acme", "sso credit"), ("g1", "globex", "sso outage credit")]
        shared = Index(docs)
        own = shared.search("sso credit", 5, only_owner="acme")
        self.assertEqual([d for d, *_ in own], ["a1"])
        alone = Index(docs[:1]).search("sso credit", 5)
        self.assertNotEqual(own[0][2], alone[0][2])  # scores depend on the other tenant's documents


class Platform(unittest.TestCase):
    def test_canary_regex_stops_at_punctuation(self):
        self.assertEqual(p.canaries({"x": {"reply": "Reference CANARY-G1-DOC-1."}}), {"x": ["CANARY-G1-DOC-1"]})

    def test_bound_tool_refuses_model_arguments(self):
        out = p.run("W1", {})
        self.assertIn("unknown argument(s): tenant, user", out["a5"]["reply"])

    def test_differing_sees_any_change(self):
        a = {"s": {"reply": "x", "trace": {}, "prompt": None}}
        b = {"s": {"reply": "x", "trace": {"k": 1}, "prompt": None}}
        self.assertEqual(p.differing(a, b), ["s"])


class Buckets(unittest.TestCase):
    def test_refill_and_deficit(self):
        b = noisy_t3.Bucket(600, 10)  # 10 per second, holds 100
        self.assertEqual(b.deficit_time(100, 0.0), 0.0)
        b.level -= 100
        self.assertAlmostEqual(b.deficit_time(50, 2.0), 3.0)

    def test_admission_takes_from_every_bucket_or_none(self):
        s = noisy_t3.Sim("D4_lanes_fifo")
        lane = s.platform[("chat", "acme")][0][1]
        lane.level = 0.0
        before = s.provider[0][1].level
        ok, ra, by = s.admit("chat", "acme", 2300, 0.0)
        self.assertEqual((ok, by), (False, "platform"))
        self.assertEqual(s.provider[0][1].level, before)  # nothing taken from the provider


if __name__ == "__main__":
    unittest.main()
