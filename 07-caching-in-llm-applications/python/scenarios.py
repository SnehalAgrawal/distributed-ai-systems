"""C1-C6. Each returns a JSON-serializable dict of what was observed; report.py compares it with the predictions."""

import subprocess
import sys
import threading

import promptcache
from assistant import Billing, Platform, ResponseCache, SingleFlight, ToolCache, check_serve
from common import CONFIG, DEMO, load
from key_builder import response_cache_key

# ---------------------------------------------------------------- C1 the key builder


def c1():
    c = CONFIG["c1"]
    printed = subprocess.run(
        [sys.executable, str(DEMO / "python" / "key_builder.py")], capture_output=True, text=True, check=True
    ).stdout.strip()
    base_key = response_cache_key(**c["base"])
    fields = {
        name: response_cache_key(**{**c["base"], name: value}) != base_key for name, value in c["field_changes"].items()
    }
    same = [response_cache_key(**{**c["base"], "question": q}) == base_key for q in c["same_question_variants"]]
    diff = [response_cache_key(**{**c["base"], "question": q}) != base_key for q in c["different_question_variants"]]
    try:
        response_cache_key(**{**c["base"], "tenant_id": ""})
        refuses_no_tenant = False
    except ValueError:
        refuses_no_tenant = True
    return {
        "published_snippet_prints": printed,
        "base_key_prefix": base_key.rsplit(":", 1)[0] + ":",
        "user_key_prefix": response_cache_key(**{**c["base"], "user_id": "u_42"}).rsplit(":", 1)[0] + ":",
        "field_change_changes_key": fields,
        "same_question_variants_hit": same,
        "different_question_variants_miss": diff,
        "refuses_empty_tenant": refuses_no_tenant,
    }


# ---------------------------------------------------------------- C2 a key missing one input


def c2_day(design):
    p = Platform()
    cache = ResponseCache(design)
    rows = []
    for step in CONFIG["c2"]["steps"]:
        if "event" in step:
            p.apply(step)
            continue
        reply, hit, prov = cache.serve(p, step["tenant"], step["user"], step["q"])
        causes = check_serve(p, step["tenant"], step["user"], step["q"], reply, prov)
        rows.append({"req": step["req"], "hit": hit, "wrong": causes is not None, "causes": causes or []})
    return {
        "hits": [r["req"] for r in rows if r["hit"]],
        "wrong": {str(r["req"]): r["causes"] for r in rows if r["wrong"]},
        "model_calls": p.model_calls,
        "requests": len(rows),
    }


def c2_eval(design):
    """Warm the cache with the eval questions under support-v7, release support-v8, then run the eval."""
    e = CONFIG["c2"]["eval"]
    p = Platform()
    cache = ResponseCache(design)
    for q in e["questions"]:
        cache.serve(p, e["tenant"], None, q)
    p.apply({"event": "prompt", "to": "support-v8"})
    hits = new_prompt = 0
    for q in e["questions"]:
        reply, hit, _ = cache.serve(p, e["tenant"], None, q)
        hits += hit
        new_prompt += "(Source: " in reply
    return {"questions": len(e["questions"]), "cache_hits": hits, "graded_as_new_prompt": new_prompt}


def c2():
    return {
        "designs": {d: c2_day(d) for d in [*CONFIG["c2"]["designs"], "off"]},
        "eval": {d: c2_eval(d) for d in CONFIG["c2"]["eval"]["designs"]},
    }


# ---------------------------------------------------------------- C3 what the key can't see


def c3_invoices_caller():
    c = CONFIG["c3"]["invoices_caller"]
    out = {}
    for design in c["designs"]:
        billing = Billing()
        cache = ToolCache(c["ttl"], with_caller=(design == "with_caller"))
        wrong = 0
        for ask in c["asks"]:
            value, _ = cache.call(billing, "acme", ask["user"], "get_invoices", ask["t"])
            truth = billing.users["acme"][ask["user"]]["invoices"]
            wrong += value["invoices"] != truth
        out[design] = {"tool_calls": billing.reads, "served_another_customers_list": wrong}
    return out


def c3_refund_staleness():
    c = CONFIG["c3"]["refund_staleness"]
    out = {}
    for design, d in c["designs"].items():
        billing = Billing()
        billing.users["acme"]["u_42"]["refund"] = dict(c["start_state"])
        cache = ToolCache(d["ttl"])
        asks = []
        for ev in c["events"]:
            t = ev["t"]
            if ev.get("ask"):
                value, hit = cache.call(billing, "acme", "u_42", "get_refund_status", t)
                truth = billing.users["acme"]["u_42"]["refund"]
                asks.append(
                    {"t": t, "served": value["status"], "truth": truth["status"], "stale": value != truth, "hit": hit}
                )
            elif ev["write"] == "request_refund":
                billing.set_refund("acme", "u_42", {"status": "pending", "invoice": ev["invoice"], "date": ev["date"]})
                if d["evict_on_own_write"]:
                    cache.evict("acme", "u_42", "get_refund_status")
            elif ev["write"] == "approve_refund":  # billing's own change: the app never hears of it
                r = dict(billing.users["acme"]["u_42"]["refund"], status="approved", date=ev["date"])
                billing.set_refund("acme", "u_42", r)
        out[design] = {"tool_calls": billing.reads, "stale_answers": sum(a["stale"] for a in asks), "asks": asks}
    return out


def c3_negative_cache():
    import model

    c = CONFIG["c3"]["negative_cache"]
    out = {}
    for design, d in c["designs"].items():
        billing = Billing()
        billing.down_until[("acme", "u_42")] = c["outage_until"]
        cache = ToolCache(d["ttl"], error_ttl=d["error_ttl"], error_as=d["error_as"])
        replies = []
        for t in c["asks"]:
            value, _ = cache.call(billing, "acme", "u_42", "get_invoices", t)
            replies.append(model.body_for_tool("get_invoices", value))
        out[design] = {
            "tool_calls": billing.reads,
            "no_invoices_found_replies": sum("no invoices were found" in r for r in replies),
            "could_not_check_replies": sum("couldn't check" in r for r in replies),
            "replies": replies,
        }
    return out


EVICT_ON_OWN_WRITE = True  # addendum 2: the negative control turns it off


def c3_run_scope(scoped=True):
    c = CONFIG["c3"]["run_scope"]
    billing = Billing()
    last_status, read_after_own_write, reads_per_run = None, None, []
    for i, run in enumerate(c["runs"]):
        cache = {}  # one run's cache: dropped when the run ends
        reads_before, wrote = billing.reads, False
        for action in run:
            if action.startswith("request_refund:"):
                billing.set_refund(
                    "acme", "u_42", {"status": "pending", "invoice": action.split(":")[1], "date": "November 29"}
                )
                if EVICT_ON_OWN_WRITE:
                    cache.pop("get_refund_status", None)  # our own write drops the entry
                wrote = True
                continue
            if scoped and action in cache:
                value = cache[action]
            else:
                value = billing.get_refund_status("acme", "u_42")
                cache[action] = value
            if i == 0 and wrote and read_after_own_write is None:
                read_after_own_write = value
            last_status = value
        reads_per_run.append(billing.reads - reads_before)
    return {
        "billing_reads": billing.reads,
        "billing_writes": billing.writes,
        "last_status": last_status,
        "reads_per_run": reads_per_run,
        "read_after_own_write": read_after_own_write,
    }


def c3():
    return {
        "invoices_caller": c3_invoices_caller(),
        "refund_staleness": c3_refund_staleness(),
        "negative_cache": c3_negative_cache(),
        "run_scope": {"scoped": c3_run_scope(True), "uncached": c3_run_scope(False)},
    }


# ---------------------------------------------------------------- C4 misses in crowds


def c4_release(coalesce):
    """Discrete-event: arrivals on a fake clock, a model call takes `call_s`, the entry fills when it returns."""
    c = CONFIG["c4"]["release"]
    call_s = 4.0
    arrivals = load(c["traffic_file"])["arrivals"]
    p = Platform()
    cache, inflight = set(), {}  # key -> fill time
    calls_at, waits = [], 0
    peak, released = 0, False
    for a in arrivals:
        t = a["t"]
        if not released and t >= c["release_at"]:
            p.apply({"event": "prompt", "to": c["to"]})
            released = True
        for k in [k for k, done in inflight.items() if done <= t]:
            cache.add(k)
            del inflight[k]
        key = response_cache_key(
            tenant_id="acme",
            user_id=None,
            model=p.alias_points_to,
            prompt_version=p.prompt_version,
            params=p.params,
            tools_version=p.tools_version,
            index_version=p.index_version,
            question=a["q"],
        )
        if key in cache:
            continue
        if coalesce and key in inflight:
            waits += 1
            continue
        calls_at.append(t)
        if coalesce:
            inflight[key] = t + call_s
        else:
            inflight.setdefault(key, t + call_s)  # the first call to finish fills the entry
            # later duplicates also call; each finishes at its own time, but the earliest fill is what matters
        peak = max(peak, sum(1 for x in calls_at if t - call_s < x <= t))

    def window(a, b):
        return sum(1 for x in calls_at if a <= x < b)

    per_10s = [window(s, s + 10) for s in range(0, 600, 10)]
    return {
        "requests": len(arrivals),
        "model_calls": len(calls_at),
        "waited_for_inflight": waits,
        "peak_concurrent_calls": peak,
        "calls_290_300": window(290, 300),
        "calls_300_304": window(300, 304),
        "calls_300_310": window(300, 310),
        "calls_0_10": window(0, 10),
        "calls_per_10s": per_10s,
    }


class GatedModel:
    """Stand-in for a slow model call: blocks until the harness's condition holds, so no lookup sees a fill early."""

    def __init__(self, condition, timeout, fail_first=False, gate_all=False):
        self.condition, self.timeout, self.fail_first, self.gate_all = condition, timeout, fail_first, gate_all
        self.calls = 0
        self.lock = threading.Lock()
        self.changed = threading.Condition(self.lock)

    def call(self):
        with self.lock:
            self.calls += 1
            n = self.calls
            self.changed.notify_all()
        if n == 1 or self.gate_all:
            with self.lock:
                if not self.changed.wait_for(self.condition, timeout=self.timeout):
                    raise TimeoutError("gate never opened")
            if self.fail_first and n == 1:
                raise RuntimeError("model call failed")
        return "Go to Settings > Billing > Cancel plan."

    def poke(self):
        with self.lock:
            self.changed.notify_all()


def c4_coalesce(design):
    c = CONFIG["c4"]["coalesce"]
    n = c["threads"]
    cache, results, errors = {}, [], []
    lookups = {"n": 0}
    lk = threading.Lock()
    if design == "none":
        model = GatedModel(lambda: model.calls >= n, c["gate_timeout_s"], gate_all=True)
    else:
        sf = SingleFlight(cache, on_failure="reelect" if design.endswith("reelect") else "share")
        model = GatedModel(
            lambda: sf.waiters("k") >= n - 1,
            c["gate_timeout_s"],
            fail_first=design.startswith("single_flight_leader_fails"),
        )

    barrier = threading.Barrier(n)

    def worker():
        barrier.wait()
        try:
            if design == "none":
                with lk:
                    lookups["n"] += 1
                    hit = "k" in cache
                if hit:
                    results.append(cache["k"])
                    return
                value = model.call()
                with lk:
                    cache["k"] = value
                results.append(value)
            else:
                results.append(sf.do("k", model.call))
        except Exception as exc:  # counted, not raised
            errors.append(type(exc).__name__)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    while any(t.is_alive() for t in threads):
        model.poke()
        for t in threads:
            t.join(timeout=0.01)
    if "TimeoutError" in errors:
        raise RuntimeError(f"C4b {design}: a gate timed out")
    return {"threads": n, "model_calls": model.calls, "served": len(results), "errors": len(errors)}


def c4():
    return {
        "release": {"no_coalescing": c4_release(False), "coalescing": c4_release(True)},
        "coalesce": {d: c4_coalesce(d) for d in CONFIG["c4"]["coalesce"]["designs"]},
    }


# ---------------------------------------------------------------- C5 prompt-cache calculator


def c5():
    return {"cases": promptcache.run()}
