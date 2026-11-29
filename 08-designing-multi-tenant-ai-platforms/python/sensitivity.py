"""Post-freeze checks (PROTOCOL-ADDENDUM-1.md): how far the frozen T1-T3 figures generalize.

Their outcomes were known from the delegated review's probes before this file was written, so they are checks,
not predictions; they never change the exit code. data/sensitivity-addendum-1.json lists what is run.
"""

import noisy_t3
import platform_t1 as p
from bm25 import Index
from common import SENSITIVITY, SENSITIVITY_2, SENSITIVITY_3, world


def t3_variants():
    variants = SENSITIVITY["t3_variants"] + SENSITIVITY_2["t3_variants"] + SENSITIVITY_3["t3_variants"]
    return {v["name"]: noisy_t3.run_all(**v["options"]) for v in variants}


def t1_worlds():
    out = {}
    for name in SENSITIVITY["worlds"]:
        rows = {"all_correct": p.differing(p.run("W1", {}), p.run(name, {}))}
        for path, spec in p.T1["paths"].items():
            for broken in spec["broken"]:
                rows[f"{path}={broken}"] = p.differing(p.run("W1", {path: broken}), p.run(name, {path: broken}))
        out[name] = rows
    return out


def rank_probe():
    rp = SENSITIVITY["rank_probe"]
    acme = [(d["id"], "acme", d["text"]) for d in world("W1")["help_center"]["acme"]]
    out = []
    for n in rp["globex_counts"]:
        globex = [(f"g{i}", "globex", rp["globex_doc"].format(i=i)) for i in range(n)]
        hits = Index(acme + globex).search(rp["query"], rp["top_k"], only_owner="acme")
        out.append({"globex_docs": n, "acme_top": [[h[0], round(h[2], 4)] for h in hits]})
    return out


class Traced(noisy_t3.Sim):
    """Records every admission attempt and when acme's first batch item was first tried; outcomes are unchanged."""

    def __init__(self, design, **options):
        super().__init__(design, **options)
        self.attempts = []  # (t, kind, admitted)
        self.acme_first_tried = None

    def admit(self, kind, tenant, tokens, t):
        out = super().admit(kind, tenant, tokens, t)
        self.attempts.append((t, kind, out[0]))
        return out

    def try_item(self, t, w, item):
        if item["tenant"] == "acme" and self.acme_first_tried is None:  # a dequeued item is tried at once
            self.acme_first_tried = t
        return super().try_item(t, w, item)


def diagnostics():
    spec = SENSITIVITY_3["diagnostics"]
    out = {"ceil_mechanism": {}, "d5_first_item": {}}
    cm = spec["ceil_mechanism"]
    for name, options in cm["variants"].items():
        sim = Traced(cm["design"], **options)
        sim.run()
        batch = [t for t, kind, _ in sim.attempts if kind == "batch"]
        instants = {round(t, 9) for t in batch}
        chat = [(round(t, 9), ok) for t, kind, ok in sim.attempts if kind == "chat"]
        out["ceil_mechanism"][name] = {
            "batch_attempts": len(batch),
            "batch_attempts_at_whole_seconds": sum(1 for t in batch if abs(t - round(t)) < 1e-9),
            "chat_rejections": sum(1 for _, ok in chat if not ok),
            "chat_rejections_at_shared_instants": sum(1 for t, ok in chat if not ok and t in instants),
            "chat_admitted_at_shared_instants": sum(1 for t, ok in chat if ok and t in instants),
        }
    d5 = spec["d5_first_item"]
    arrival = {b["tenant"]: b["at_s"] for b in noisy_t3.T3["batches"]}["acme"]
    for name, options in d5["variants"].items():
        sim = Traced(d5["design"], **options)
        sim.run()
        out["d5_first_item"][name] = {
            "dequeued_after_s": round(sim.acme_first_tried - arrival, 3),
            "admitted_after_s": round(sim.batch_first_start["acme"] - arrival, 3),
        }
    return out


def run():
    return {
        "t3_variants": t3_variants(),
        "t1_worlds": t1_worlds(),
        "rank_probe": rank_probe(),
        "diagnostics": diagnostics(),
    }


def report(s):
    """Returns (lines, mismatches). Each line says whether the expectation in the addendum held."""
    lines, mismatches = [], []

    def expect(name, ok, detail):
        lines.append(f"{'as expected' if ok else 'NOT AS EXPECTED'}  {name}: {detail}")
        if not ok:
            mismatches.append(name)

    v = s["t3_variants"]

    def chat(var, d, win="globex_only"):
        return v[var][d]["chat"][win]

    def rej(var, d, win="globex_only"):
        c = chat(var, d, win)
        return f"{c['turns_with_rejection']}/{c['turns']}"

    for var in v:
        lines.append(
            f"      {var}: "
            + "; ".join(
                f"{d.split('_')[0]} chat {rej(var, d)} / {rej(var, d, 'both')} p95 {chat(var, d)['p95_wait_s']} "
                f"failed {v[var][d]['chat']['overall']['failed']}, acme first +{v[var][d]['batches']['acme']['first_item_wait_s']} s, "
                f"globex done {v[var][d]['batches']['globex']['finished_at_s']} s"
                for d in v[var]
            )
        )
    lines.append("")
    base, cr = v["baseline"], v["charge_rejected"]
    d1, d2 = cr["D1_shared_fifo"]["chat"]["globex_only"], cr["D2_request_share"]["chat"]["globex_only"]
    expect(
        "charge_rejected",
        cr["D2_request_share"]["chat"] != cr["D1_shared_fifo"]["chat"]
        and cr["D2_request_share"]["platform_rejections"]["batch"]
        + cr["D2_request_share"]["platform_rejections"]["chat"]
        > 0
        and d1["turns_with_rejection"] >= 0.5 * d1["turns"]
        and d2["turns_with_rejection"] >= 0.5 * d2["turns"],
        f"D2 platform rejections {cr['D2_request_share']['platform_rejections']}; chat rejected D1 {rej('charge_rejected', 'D1_shared_fifo')}, "
        f"D2 {rej('charge_rejected', 'D2_request_share')}",
    )
    expect(
        "retry_ceil_1s",
        chat("retry_ceil_1s", "D1_shared_fifo")["turns_with_rejection"] == 0
        and v["retry_ceil_1s"]["D1_shared_fifo"]["batches"]["globex"]["finished_at_s"]
        > base["D1_shared_fifo"]["batches"]["globex"]["finished_at_s"],
        f"D1 chat rejected {rej('retry_ceil_1s', 'D1_shared_fifo')}; globex done "
        f"{v['retry_ceil_1s']['D1_shared_fifo']['batches']['globex']['finished_at_s']} s "
        f"(baseline {base['D1_shared_fifo']['batches']['globex']['finished_at_s']} s)",
    )
    ties = [n for n in v if n.startswith("ties_")]  # addendum 1 variants only
    fw = {n: {d: v[n][d]["batches"]["acme"]["first_item_wait_s"] for d in v[n]} for n in ["baseline"] + ties}
    expect(
        "ties reversed and random",
        all(
            fw[n]["D1_shared_fifo"] >= 200
            and fw[n]["D4_lanes_fifo"] >= 200
            and fw[n]["D5_lanes_fair"] <= 15
            and v[n]["D3_tenant_tokens"]["chat"] == base["D3_tenant_tokens"]["chat"]
            and v[n]["D6_caps_fair"]["chat"] == base["D6_caps_fair"]["chat"]
            for n in ties
        ),
        f"D6 whole-run chat turns rejected: baseline {base['D6_caps_fair']['chat']['overall']['turns_with_rejection']}, "
        + ", ".join(f"{n} {v[n]['D6_caps_fair']['chat']['overall']['turns_with_rejection']}" for n in ties)
        + "; acme's first item waited: "
        + "; ".join(
            f"{n} D1 {fw[n]['D1_shared_fifo']} s, D4 {fw[n]['D4_lanes_fifo']} s, D5 {fw[n]['D5_lanes_fair']} s"
            for n in fw
        ),
    )
    expect(
        "batch_jitter",
        chat("batch_jitter", "D3_tenant_tokens")["turns_with_rejection"] == 0,
        f"D3 chat rejected {rej('batch_jitter', 'D3_tenant_tokens')} (globex only)",
    )
    c3, c35 = chat("chat_tokens_3000", "D1_shared_fifo"), chat("chat_tokens_3500", "D1_shared_fifo")
    expect(
        "chat_tokens",
        (c3["p95_wait_s"] or 0) > 1.0 and c35["failed"] > 0,
        f"D1 globex only at 3,000 tokens: {c3['turns_with_rejection']}/{c3['turns']} rejected, p95 {c3['p95_wait_s']} s, "
        f"failed {c3['failed']}; at 3,500: {c35['turns_with_rejection']}/{c35['turns']} rejected, failed {c35['failed']}",
    )
    lanes = {
        n: [v[n][d]["chat"]["overall"]["turns_with_rejection"] for d in ("D4_lanes_fifo", "D5_lanes_fair")] for n in v
    }
    expect(
        "lanes under every variant",
        all(x == [0, 0] for x in lanes.values()),
        "D4, D5 chat turns rejected: " + "; ".join(f"{n} {x}" for n, x in lanes.items()),
    )
    # PROTOCOL-ADDENDUM-2.md: whole-second retry-after under other tie orders
    rev = chat("retry_ceil_1s_ties_reversed", "D1_shared_fifo")
    expect(
        "retry_ceil_1s with ties reversed",
        rev["turns_with_rejection"] >= 0.5 * rev["turns"],
        f"D1 chat rejected {rej('retry_ceil_1s_ties_reversed', 'D1_shared_fifo')}, p95 {rev['p95_wait_s']} s, failed {rev['failed']}",
    )
    seeds = [n for n in v if n.startswith("retry_ceil_1s_ties_random_")]
    rows = {n: chat(n, "D1_shared_fifo") for n in seeds}
    expect(
        "retry_ceil_1s with random ties",
        all(c["turns_with_rejection"] >= 0.5 * c["turns"] for c in rows.values())
        and any(c["failed"] > 0 for c in rows.values()),
        "D1 globex only: "
        + "; ".join(
            f"{n.rsplit('_', 1)[1]}: {c['turns_with_rejection']}/{c['turns']} rejected, p95 {c['p95_wait_s']} s, failed {c['failed']}"
            for n, c in rows.items()
        ),
    )
    # PROTOCOL-ADDENDUM-3.md: scoped charging and the diagnostics
    po, pl = v["charge_rejected_provider_only"], v["charge_rejected_platform_only"]
    expect(
        "charge_rejected_provider_only",
        po["D2_request_share"]["chat"] == po["D1_shared_fifo"]["chat"]
        and sum(po["D2_request_share"]["platform_rejections"].values()) == 0
        and po["D3_tenant_tokens"]["provider_429"]["chat"] == 0,
        f"D2 chat rejected {rej('charge_rejected_provider_only', 'D2_request_share')} "
        f"(D1 {rej('charge_rejected_provider_only', 'D1_shared_fifo')}), D2 platform rejections "
        f"{po['D2_request_share']['platform_rejections']}; D3 provider 429s on chat {po['D3_tenant_tokens']['provider_429']['chat']} "
        f"(all-path charging: {cr['D3_tenant_tokens']['provider_429']['chat']})",
    )
    expect(
        "charge_rejected_platform_only",
        pl["D2_request_share"]["chat"] != pl["D1_shared_fifo"]["chat"]
        and sum(pl["D2_request_share"]["platform_rejections"].values()) > 0,
        f"D2 chat rejected {rej('charge_rejected_platform_only', 'D2_request_share')} "
        f"(D1 {rej('charge_rejected_platform_only', 'D1_shared_fifo')}), D2 platform rejections "
        f"{pl['D2_request_share']['platform_rejections']}",
    )
    dg = s["diagnostics"]
    c, r = dg["ceil_mechanism"]["retry_ceil_1s"], dg["ceil_mechanism"]["retry_ceil_1s_ties_reversed"]
    expect(
        "ceil mechanism",
        c["batch_attempts_at_whole_seconds"] > 0.5 * c["batch_attempts"]
        and c["chat_rejections"] == 0
        and c["chat_admitted_at_shared_instants"] > 0
        and r["chat_rejections"] > 0
        and r["chat_rejections_at_shared_instants"] == r["chat_rejections"],
        f"D1, retry-after rounded up to 1 s: {c['batch_attempts_at_whole_seconds']}/{c['batch_attempts']} batch attempts at whole "
        f"seconds; chat admitted at instants shared with batch attempts {c['chat_admitted_at_shared_instants']}, rejected "
        f"{c['chat_rejections']}; with ties reversed: chat rejected {r['chat_rejections']}, "
        f"{r['chat_rejections_at_shared_instants']} of them at shared instants",
    )
    d5 = dg["d5_first_item"]
    expect(
        "D5 first item",
        d5["as_frozen"]["dequeued_after_s"] <= 0.1 and d5["as_frozen"]["admitted_after_s"] == 6.388,
        "acme's first batch item: "
        + "; ".join(
            f"{n} dequeued +{x['dequeued_after_s']} s, admitted +{x['admitted_after_s']} s" for n, x in d5.items()
        ),
    )
    tw = s["t1_worlds"]
    quiet = {"retrieval=filter_in_query", "retrieval=filter_after", "errors=access_denied"}
    t = tw["W2_tags_only"]
    expect(
        "W2_tags_only",
        all(not t[k] for k in quiet)
        and all(t[k] for k in t if k not in quiet | {"all_correct"})
        and not t["all_correct"],
        "steps that differ: " + "; ".join(f"{k} {t[k] or 'none'}" for k in t),
    )
    u = tw["W2_unrelated_doc"]
    expect(
        "W2_unrelated_doc",
        u["retrieval=filter_in_query"] == ["a1", "a2"] and u["retrieval=filter_after"] == ["a1", "a2"],
        f"filter_in_query {u['retrieval=filter_in_query']}, filter_after {u['retrieval=filter_after']}, "
        f"all correct {u['all_correct'] or 'none'}",
    )
    rp = s["rank_probe"]
    tops = [r["acme_top"][0][0] for r in rp]
    expect(
        "rank probe",
        tops[0] == "a-status" and all(x == "a-credits" for x in tops[1:]),
        "acme's top 1 for "
        + ", ".join(f"{r['globex_docs']} globex doc(s): {r['acme_top'][0][0]} {r['acme_top'][0][1]}" for r in rp),
    )
    return lines, mismatches
