"""Post-freeze diagnostics D0-D4 of PROTOCOL-ADDENDUM-1.md. Not predictions; no frozen file changes.

python3 postfreeze/diagnostics.py    (from the demo folder) -> prints and writes results/postfreeze-1.txt
D4 reads the reported runs' raw folders in runs/, which are not committed; without them it prints D0-D3 only.
"""

import json
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path

DEMO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DEMO / "python"))

import sim  # noqa: E402  (the frozen module)
from common import CONFIG, percentile  # noqa: E402

H8 = CONFIG["h8"]
RUNS = {"run1": "20261129T103227Z", "run2": "20261129T103612Z", "run3": "20261129T103957Z"}


def h8(design, halve=True, spare_only=False, offset_ticks=0, order="id"):
    """A copy of sim.h8 with switches. Defaults reproduce sim.h8 (checked in D0)."""
    tick = H8["tick_s"]
    ticks_per_s = round(1 / tick)
    out_lo, out_hi = H8["outage_s"]
    end_tick = round(H8["end_s"] / tick)
    rng, order_rng = random.Random(H8["ramped"]["seed"]), random.Random(7)
    due = defaultdict(list)
    backlog = []
    per_tick_normal = H8["normal_per_s"] * tick
    acc = 0.0
    nid = 0
    admitted_window = defaultdict(int)
    attempts_window = defaultdict(int)
    r429 = {"backlog": 0, "normal": 0}
    refused_normal = set()
    born, waits = {}, []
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
        window = (t + offset_ticks) // ticks_per_s
        if t % ticks_per_s == 0 and t > released_from and design == "ramped":
            if saw_429_this_second and halve:
                rate = max(1.0, rate / 2)
            else:
                rate += H8["ramped"]["step_per_s"]
            saw_429_this_second = False
        acc += per_tick_normal
        while acc >= 1 - 1e-9:
            acc -= 1
            nid += 1
            if out_lo <= now < out_hi:
                backlog.append(nid)
            else:
                due[t].append((now, nid, "normal" if now >= out_hi else "before"))
                born[nid] = now
        if t >= released_from and backlog:
            if design == "release_all":
                for b in backlog:
                    due[t].append((now, b, "backlog"))
                backlog = []
            elif spare_only:
                if (t + offset_ticks) % ticks_per_s == 0:
                    for _ in range(max(0, int(limit(window) - H8["normal_per_s"]))):
                        if backlog:
                            due[t].append((now, backlog.pop(0), "backlog"))
            else:
                release_acc += rate * tick
                while release_acc >= 1 - 1e-9 and backlog:
                    release_acc -= 1
                    due[t].append((now, backlog.pop(0), "backlog"))
        items = sorted(due.pop(t, []))
        if order == "normal_first":
            items.sort(key=lambda x: x[2] == "backlog")  # stable: keeps due-time, id order within each group
        elif order == "shuffle":
            order_rng.shuffle(items)
        for _when, rid, kind in items:
            if out_lo <= now < out_hi:
                continue
            if now >= out_hi:
                attempts_window[window] += 1
            if admitted_window[window] < limit(window):
                admitted_window[window] += 1
                if kind == "backlog":
                    last_backlog_admit = now
                elif kind == "normal" and born[rid] < out_hi + 30:
                    waits.append(now - born[rid])
                continue
            if now >= out_hi:
                r429["backlog" if kind == "backlog" else "normal"] += 1
                if kind == "backlog":
                    saw_429_this_second = True
                else:
                    refused_normal.add(rid)
            wait = H8["retry_after_s"]
            if design == "ramped":
                wait += rng.uniform(0, H8["ramped"]["jitter_s"])
            due[round((now + wait) / tick)].append((now + wait, rid, kind))
    after = [w for w in attempts_window if w >= out_hi]
    core = {
        "peak_attempts_per_s": max((attempts_window[w] for w in after), default=0),
        "r429_after_recovery": r429["backlog"] + r429["normal"],
        "r429_normal": r429["normal"],
        "drain_s": round(last_backlog_admit - out_hi, 1) if last_backlog_admit is not None and not backlog else None,
        "backlog_left": len(backlog),
    }
    extra = {
        "normal_refused_distinct": len(refused_normal),
        "new_120_150_s": {
            "n": len(waits),
            "mean_wait_s": round(statistics.mean(waits), 2),
            "max_wait_s": round(max(waits), 1),
            "delayed": sum(w > 0 for w in waits),
        },
    }
    return core, extra


def fmt(core, extra=None):
    s = (
        f"drain {core['drain_s']} s, 429s {core['r429_after_recovery']} (new traffic {core['r429_normal']}), "
        f"peak {core['peak_attempts_per_s']}/s"
    )
    if extra:
        s += f", new requests refused at least once {extra['normal_refused_distinct']}"
    return s


def main():
    out = []
    say = out.append
    say(
        "Post-freeze diagnostics (PROTOCOL-ADDENDUM-1.md). Not predictions; the frozen code and reported runs are unchanged."
    )
    say("")
    say("D0  the copy reproduces sim.h8 with default switches")
    for d in ("release_all", "ramped"):
        core, _ = h8(d)
        if core != sim.h8(d):
            sys.exit(f"D0 failed for {d}: {core} != {sim.h8(d)}")
        say(f"    {d:12s} identical: {fmt(core)}")
    say("")
    say("D1  where the drain gap comes from")
    for label, kw in (
        ("release_all (as run)", {"design": "release_all"}),
        ("ramped (as run)", {"design": "ramped"}),
        ("(a) spare capacity only", {"design": "ramped", "spare_only": True}),
        ("(b) ramped, no halving", {"design": "ramped", "halve": False}),
    ):
        say(f"    {label:26s} {fmt(h8(**kw)[0])}")
    say("")
    say("D2  what each design costs new arrivals (normal requests arriving 120-150 s)")
    for label, kw in (
        ("release_all", {"design": "release_all"}),
        ("ramped", {"design": "ramped"}),
        ("(a) spare capacity only", {"design": "ramped", "spare_only": True}),
    ):
        core, extra = h8(**kw)
        w = extra["new_120_150_s"]
        say(
            f"    {label:26s} {w['n']} requests: mean wait {w['mean_wait_s']} s, max {w['max_wait_s']} s, "
            f"{w['delayed']} delayed; {extra['normal_refused_distinct']} distinct new requests refused, "
            f"{core['r429_normal']} 429s on new traffic"
        )
    say("")
    say("D3  alignment of the release with the provider's 1 s windows, and tie order within a tick")
    for off in (0, 3, 5, 7):
        for d in ("release_all", "ramped"):
            core, extra = h8(d, offset_ticks=off)
            say(f"    windows shifted {off / 10:.1f} s  {d:12s} {fmt(core, extra)}")
    for order in ("normal_first", "shuffle"):
        for d in ("release_all", "ramped"):
            core, extra = h8(d, order=order)
            say(f"    ties {order:12s}        {d:12s} {fmt(core, extra)}")
    say("")
    say("D4  from the three reported runs' recorded files (no new run)")
    have_runs = all((DEMO / "runs" / stamp).is_dir() for stamp in RUNS.values())
    if not have_runs:  # runs/ is not committed (.gitignore); results/postfreeze-1.txt keeps the recorded output
        say("    skipped: the raw runs/ folders of the reported runs are not here; see results/postfreeze-1.txt")
    for name, stamp in RUNS.items() if have_runs else ():
        rd = DEMO / "runs" / stamp
        res = json.loads((DEMO / "results" / f"results-{name}.json").read_text())["results"]
        lg = json.loads((rd / "h5" / "h5-priority" / "loadgen.json").read_text())["records"]
        live = [x["first_token"] - x["scheduled"] for x in lg if x["priority"] == "live" and x["first_token"]]
        h2 = rd / "h2" / "h2-accept_all"
        users = {x["id"]: x for x in json.loads((h2 / "loadgen.json").read_text())["records"]}
        gave_up = {i: x for i, x in users.items() if x["left"]}
        si = [r for r in json.loads((h2 / "standin.json").read_text())["records"] if r["id"] in gave_up]
        started_before = sum(r["start"] < gave_up[r["id"]]["end"] for r in si)
        finished_after = sum(r["end"] is not None and r["end"] > gave_up[r["id"]]["end"] for r in si)
        h4 = res["h4"]
        acme = {
            d: (h4[d]["acme_users"]["ttft_p50_s"], h4[d]["acme_users"]["ttft_p95_s"]) for d in ("none", "per_tenant")
        }
        say(
            f"    {name} {stamp}: H5 priority live TTFT p95 {percentile(sorted(live), 0.95):.3f} s, max {max(live):.3f} s "
            f"(n {len(live)}); H2 accept_all: {len(gave_up)} users gave up, {started_before} of their replies had started "
            f"before they left, {finished_after} finished after; H4 acme TTFT p50/p95 none {acme['none'][0]}/{acme['none'][1]} s, "
            f"per_tenant {acme['per_tenant'][0]}/{acme['per_tenant'][1]} s"
        )
    text = "\n".join(out) + "\n"
    if have_runs:
        (DEMO / "results" / "postfreeze-1.txt").write_text(text)
    print(text)


if __name__ == "__main__":
    main()
