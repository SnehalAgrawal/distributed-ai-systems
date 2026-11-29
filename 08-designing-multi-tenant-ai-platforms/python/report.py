"""Check a run's results against data/predictions.json and write the readable report."""

from common import load

PRED = load("predictions.json")


def count(canaries):
    return sum(len(v) for v in canaries.values())


def report(r):
    lines, failed = [], []

    def check(name, ok, detail):
        lines.append(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
        if not ok:
            failed.append(name)

    # T1
    t1, p1 = r["t1"], PRED["t1"]
    ac = t1["all_correct"]
    n = count(ac["canaries"]) + count(ac["canaries_w2"])
    check(
        "T1 all correct",
        n == p1["all_correct"]["canaries"] and (len(ac["differing_steps"]) > 0) == p1["all_correct"]["interference"],
        f"canaries {n}; steps that differ W1 vs W2: {ac['differing_steps'] or 'none'}",
    )
    pc = t1["positive_control"]["differing_steps"]
    check(
        "T1 positive control (acme's own data changed)",
        bool(pc) and set(p1["positive_control"]["changed_steps_include"]) <= set(pc),
        f"steps that differ: {pc or 'none'}",
    )
    for name, exp in p1["ablations"].items():
        got = t1["ablations"][name]
        c = count(got["canaries"])
        interference = len(got["differing_steps"]) > 0
        ok = interference == exp["interference"]
        if "canaries" in exp:
            ok &= c == exp["canaries"]
        if "canaries_min" in exp:
            ok &= c >= exp["canaries_min"]
        if "canary_steps_include" in exp:
            ok &= set(exp["canary_steps_include"]) <= set(got["canaries"])
        if "differing_steps_include" in exp:
            ok &= set(exp["differing_steps_include"]) <= set(got["differing_steps"])
        where = ", ".join(f"{s}: {' '.join(v)}" for s, v in got["canaries"].items()) or "none"
        check(
            f"T1 {name}",
            ok,
            f"canaries {c} ({where}); acme's output changed with globex's data: "
            f"{'yes, at ' + ', '.join(got['differing_steps']) if interference else 'no'}",
        )

    # T2
    lines.append("")
    for design, exp in PRED["t2"].items():
        rows = r["t2"][design]
        counts = [len(row["acme_sees"]) for row in rows]
        scores = [[s for _, s in row["acme_sees"]] for row in rows]
        ok = counts == exp["acme_counts"]
        if "scores_constant" in exp:
            ok &= (len({str(s) for s in scores}) == 1) == exp["scores_constant"]
        check(
            f"T2 {design}",
            ok,
            f"results acme sees for 0-4 globex documents: {counts}; top score {[s[0] if s else None for s in scores]}",
        )

    # T3
    lines.append("")
    t3 = r["t3"]

    def w(d, win):
        return t3[d]["chat"][win]

    d1 = w("D1_shared_fifo", "globex_only")
    check(
        "P3.1 D1 chat under globex's batch",
        d1["turns_with_rejection"] >= 0.5 * d1["turns"] and (d1["p95_wait_s"] or 0) > 1.0,
        f"{d1['turns_with_rejection']}/{d1['turns']} turns rejected at least once, p95 wait {d1['p95_wait_s']} s, failed {d1['failed']}",
    )
    check(
        "P3.2 D2 identical to D1",
        t3["D2_request_share"]["chat"] == t3["D1_shared_fifo"]["chat"],
        "chat metrics identical"
        if t3["D2_request_share"]["chat"] == t3["D1_shared_fifo"]["chat"]
        else "chat metrics differ",
    )
    a, b = w("D3_tenant_tokens", "globex_only"), w("D3_tenant_tokens", "both")
    check(
        "P3.3 D3 per-tenant token budgets",
        a["turns_with_rejection"] == 0 and b["turns_with_rejection"] >= 0.5 * b["turns"],
        f"globex only: {a['turns_with_rejection']}/{a['turns']} rejected; both batches: {b['turns_with_rejection']}/{b['turns']}",
    )
    for d in ("D4_lanes_fifo", "D5_lanes_fair"):
        o = w(d, "overall")
        p429 = sum(t3[d]["provider_429"].values())
        check(
            f"P3.4 {d}",
            o["turns_with_rejection"] == 0 and p429 == 0 and o["p95_wait_s"] == 0.0,
            f"chat rejected {o['turns_with_rejection']}/{o['turns']}, provider 429s {p429}, p95 wait {o['p95_wait_s']} s",
        )
    fw = {
        d: t3[d]["batches"]["acme"]["first_item_wait_s"] for d in ("D1_shared_fifo", "D4_lanes_fifo", "D5_lanes_fair")
    }
    check(
        "P3.5 acme's first batch item",
        fw["D1_shared_fifo"] >= 200 and fw["D4_lanes_fifo"] >= 200 and fw["D5_lanes_fair"] <= 15,
        f"waited {fw['D1_shared_fifo']} s (D1 FIFO), {fw['D4_lanes_fifo']} s (D4 FIFO), {fw['D5_lanes_fair']} s (D5 fair)",
    )
    a, b = w("D6_caps_fair", "globex_only"), w("D6_caps_fair", "both")
    check(
        "P3.6 D6 caps adding up to 140%",
        a["turns_with_rejection"] == 0 and b["turns_with_rejection"] >= 1,
        f"globex only: {a['turns_with_rejection']}/{a['turns']} rejected; both batches: {b['turns_with_rejection']}/{b['turns']}; "
        f"provider 429s {t3['D6_caps_fair']['provider_429']}",
    )
    lines.append("")
    for d, m in t3.items():
        bt = m["batches"]
        lines.append(
            f"      {d}: chat rejected {m['chat']['overall']['turns_with_rejection']}/{m['chat']['overall']['turns']}, "
            f"failed {m['chat']['overall']['failed']}; globex batch done {bt['globex']['finished_at_s']} s; "
            f"acme batch first item +{bt['acme']['first_item_wait_s']} s, done {bt['acme']['finished_at_s']} s; "
            f"429s {m['provider_429']}"
        )
    return "\n".join(lines) + "\n", failed
