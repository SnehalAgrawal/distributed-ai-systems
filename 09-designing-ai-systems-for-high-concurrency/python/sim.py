"""H7 and H8 on a fake clock with seeded randomness. Nothing here reads the wall clock.

H7: requests that wait on 5 parallel branches (wait for all, answer with 4 of 5, hedge at the 95th percentile).
H8: the rush after an outage against a provider stand-in whose ramp rule is its own:
    each 1-second window admits at most min(max, max(floor, growth × the previous window's admitted)).
"""

import random
from collections import defaultdict

from common import CONFIG

H7, H8 = CONFIG["h7"], CONFIG["h8"]


def h7(correlated=False):
    rng, hedge_rng = random.Random(H7["seed"]), random.Random(H7["seed"] + 1)
    (n_lo, n_hi), (s_lo, s_hi) = H7["normal_ms"], H7["slow_ms"]

    def draw(r, slow=None):
        slow = (r.random() < H7["p_slow"]) if slow is None else slow
        return r.uniform(s_lo, s_hi) if slow else r.uniform(n_lo, n_hi)

    slow_ms, hedge_after = H7["slow_threshold_ms"], H7["hedge_after_ms"]
    counts = {"wait_all": 0, "four_of_five": 0, "hedge": 0}
    extra = 0
    k = H7["branches"]
    for _ in range(H7["requests"]):
        if correlated:  # negative control (c): one draw decides whether all five branches are slow
            together = rng.random() < H7["p_slow"]
            lat = [draw(rng, together) for _ in range(k)]
        else:
            lat = [draw(rng) for _ in range(k)]
        s = sorted(lat)
        counts["wait_all"] += s[-1] > slow_ms
        counts["four_of_five"] += s[-2] > slow_ms
        hedged = []
        for x in lat:
            if x > hedge_after:
                extra += 1
                x = min(x, hedge_after + draw(hedge_rng))
            hedged.append(x)
        counts["hedge"] += max(hedged) > slow_ms
    n = H7["requests"]
    out = {d: {"slow": c, "slow_share": round(c / n, 5)} for d, c in counts.items()}
    out["hedge"]["extra_calls"] = extra
    out["hedge"]["extra_calls_share"] = round(extra / (n * k), 5)
    return out


def h8(design):
    tick = H8["tick_s"]
    ticks_per_s = round(1 / tick)
    out_lo, out_hi = H8["outage_s"]
    end_tick = round(H8["end_s"] / tick)
    rng = random.Random(H8["ramped"]["seed"])
    due = defaultdict(list)  # tick -> [(due time, id, kind)]
    backlog = []
    per_tick_normal = H8["normal_per_s"] * tick
    acc = 0.0
    nid = 0
    admitted_window = defaultdict(int)
    attempts_window = defaultdict(int)
    r429 = {"backlog": 0, "normal": 0}
    last_backlog_admit = None
    rate = H8["ramped"]["start_per_s"]
    release_acc = 0.0
    saw_429_this_second = False
    released_from = round(out_hi / tick)

    def limit(window):
        prev = admitted_window[window - 1]
        return min(H8["provider_max_per_s"], max(H8["provider_floor_per_s"], H8["provider_growth"] * prev))

    for t in range(end_tick):
        now = t * tick
        window = t // ticks_per_s
        if t % ticks_per_s == 0 and t > released_from and design == "ramped":  # once a second, adjust the throttle
            rate = max(1.0, rate / 2) if saw_429_this_second else rate + H8["ramped"]["step_per_s"]
            saw_429_this_second = False
        # new normal arrivals
        acc += per_tick_normal
        while acc >= 1 - 1e-9:
            acc -= 1
            nid += 1
            if out_lo <= now < out_hi:
                backlog.append(nid)
            else:
                due[t].append((now, nid, "normal" if now >= out_hi else "before"))
        # release queued work
        if t >= released_from and backlog:
            if design == "release_all":
                for b in backlog:
                    due[t].append((now, b, "backlog"))
                backlog = []
            else:
                release_acc += rate * tick
                while release_acc >= 1 - 1e-9 and backlog:
                    release_acc -= 1
                    due[t].append((now, backlog.pop(0), "backlog"))
        # the provider
        for _when, rid, kind in sorted(due.pop(t, [])):  # in due-time order, then id
            if out_lo <= now < out_hi:  # down: nothing is attempted against it in this model
                continue
            if now >= out_hi:
                attempts_window[window] += 1
            if admitted_window[window] < limit(window):
                admitted_window[window] += 1
                if kind == "backlog":
                    last_backlog_admit = now
                continue
            if now >= out_hi:
                r429["backlog" if kind == "backlog" else "normal"] += 1
                if kind == "backlog":
                    saw_429_this_second = True
            wait = H8["retry_after_s"]
            if design == "ramped":
                wait += rng.uniform(0, H8["ramped"]["jitter_s"])
            due[round((now + wait) / tick)].append((now + wait, rid, kind))
    after = [w for w in attempts_window if w >= out_hi]
    return {
        "peak_attempts_per_s": max((attempts_window[w] for w in after), default=0),
        "r429_after_recovery": r429["backlog"] + r429["normal"],
        "r429_normal": r429["normal"],
        "drain_s": round(last_backlog_admit - out_hi, 1) if last_backlog_admit is not None and not backlog else None,
        "backlog_left": len(backlog),
    }


def run_all(neg_correlated=False):
    return {"h7": h7(correlated=neg_correlated), "h8": {d: h8(d) for d in ("release_all", "ramped")}}
