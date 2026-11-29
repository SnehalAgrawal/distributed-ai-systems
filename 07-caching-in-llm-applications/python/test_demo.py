"""Unit tests (no model, no network): python -m unittest test_demo -v"""

import threading
import unittest

import promptcache
import semantic
from assistant import Platform, ResponseCache, SingleFlight, ToolCache, check_serve, route
from key_builder import normalize, response_cache_key


class KeyBuilder(unittest.TestCase):
    def test_normalize_is_boring(self):
        self.assertEqual(normalize("  How DO i\tcancel? "), "how do i cancel?")
        self.assertNotEqual(normalize("cancel?"), normalize("cancel"))

    def test_tenant_required_and_readable(self):
        base = dict(
            user_id=None, model="m", prompt_version="p", params={}, tools_version="t", index_version="i", question="q"
        )
        with self.assertRaises(ValueError):
            response_cache_key(tenant_id="", **base)
        self.assertTrue(response_cache_key(tenant_id="acme", **base).startswith("resp:v1:acme:shared:"))


class Routing(unittest.TestCase):
    def test_routes(self):
        self.assertEqual(route("What's the status of my refund?"), "refund_status")
        self.assertEqual(route("How do I cancel my subscription?"), "cancel")
        self.assertEqual(route("I forgot my password, what now?"), "password")


class ResponseCacheTest(unittest.TestCase):
    def test_full_key_never_wrong_across_tenants_and_users(self):
        p, c = Platform(), ResponseCache("full")
        for tenant, user, q in [
            ("acme", "u_42", "What's the status of my refund?"),
            ("acme", "u_7", "What's the status of my refund?"),
            ("globex", "u_42", "What's the status of my refund?"),
        ]:
            reply, hit, prov = c.serve(p, tenant, user, q)
            self.assertFalse(hit)
            self.assertIsNone(check_serve(p, tenant, user, q, reply, prov))

    def test_checker_names_the_cause(self):
        p, c = Platform(), ResponseCache("no_user")
        c.serve(p, "acme", "u_42", "What's the status of my refund?")
        reply, hit, prov = c.serve(p, "acme", "u_7", "What's the status of my refund?")
        self.assertTrue(hit)
        self.assertEqual(check_serve(p, "acme", "u_7", "What's the status of my refund?", reply, prov), ["user"])


class ToolCacheTest(unittest.TestCase):
    def test_expiry_is_strict(self):
        from assistant import Billing

        b, c = Billing(), ToolCache(10)
        c.call(b, "acme", "u_42", "get_refund_status", 0)
        self.assertTrue(c.call(b, "acme", "u_42", "get_refund_status", 9)[1])
        self.assertFalse(c.call(b, "acme", "u_42", "get_refund_status", 10)[1])


class SingleFlightTest(unittest.TestCase):
    def test_later_caller_finds_the_cache(self):
        cache = {}
        sf = SingleFlight(cache)
        self.assertEqual(sf.do("k", lambda: 1), 1)
        self.assertEqual(sf.do("k", lambda: 2), 1)

    def test_concurrent_callers_share_one_call(self):
        cache, calls = {}, []
        sf = SingleFlight(cache)
        release = threading.Event()

        def slow():
            calls.append(1)
            release.wait(5)
            return "v"

        out = []
        threads = [threading.Thread(target=lambda: out.append(sf.do("k", slow))) for _ in range(5)]
        for t in threads:
            t.start()
        while sf.waiters("k") < 4:
            threading.Event().wait(0.001)
        release.set()
        for t in threads:
            t.join()
        self.assertEqual((len(calls), out), (1, ["v"] * 5))


class PromptCacheCalculator(unittest.TestCase):
    def test_wave_start_times(self):
        self.assertEqual(promptcache.start_times({"requests": 3, "concurrency": 2}), [0.0, 0.0, 6.0])

    def test_availability_rule(self):
        # two requests at t=0 both write (neither response has started); one at t=1.0 reads (started at 0.8 s)
        rule = promptcache.C5["rules"]["anthropic_5m"]
        self.assertEqual(promptcache.simulate_starts(rule, 4800, [0.0, 0.0, 1.0]), (2, 1, 0))
        self.assertEqual(promptcache.simulate_starts(rule, 4800, [0.0, 0.5]), (2, 0, 0))

    def test_short_prompt_is_uncached(self):
        r = promptcache.simulate("anthropic_5m", "short", "busy")
        self.assertEqual((r["writes"], r["reads"], r["uncached"]), (0, 0, 360))


class SemanticAnalysis(unittest.TestCase):
    def fake_sims(self, contrast_sim, para_sim):
        sims = {}
        for q in semantic.SEM["queries"]:
            row = {s["id"]: 0.1 for s in semantic.SEM["stored"] if s["split"] == q["split"]}
            if q["about"]:
                row[q["about"]] = {"paraphrase": para_sim, "whose_account": 1.0}.get(q["category"], contrast_sim)
            sims[q["id"]] = row
        return sims

    def test_separable_case_selects_threshold_between(self):
        sims = self.fake_sims(contrast_sim=0.70, para_sim=0.90)
        t, _ = semantic.select_threshold(sims)
        self.assertEqual(t, 0.71)  # the labelled-correct plan contrasts (Q008, Q112) are not wrong hits
        r = semantic.tally("test", sims, t)
        self.assertEqual(r["wrong_hits_text"], 0)
        self.assertEqual(r["by_category"]["whose_account"]["wrong"], 4)
        self.assertTrue(semantic.overlap(sims, "dev")["separable"])

    def test_scope_and_curated(self):
        sims = self.fake_sims(contrast_sim=0.70, para_sim=0.90)
        self.assertEqual(
            semantic.tally("test", sims, 0.8, scope_by_user=True)["by_category"]["whose_account"]["wrong"], 0
        )
        cur = semantic.tally("test", sims, 0.8, curated_only=True)
        self.assertEqual(cur["personal_entry_served_to_other_customer"], 0)

    def test_fields(self):
        f = semantic.fields
        self.assertNotEqual(
            f("Can I get a refund for invoice INV-1004?"), f("Can I get a refund for invoice INV-1003?")
        )
        self.assertNotEqual(f("How do I archive a project?"), f("How do I unarchive a project?"))
        self.assertNotEqual(f("Why can't I cancel?"), f("How do I cancel?"))
        self.assertEqual(f("Where's my invoice for August?"), f("Where can I download my August invoice?"))


if __name__ == "__main__":
    unittest.main()
