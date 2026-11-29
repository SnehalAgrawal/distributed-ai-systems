"""Check a run's results against data/predictions.json and write the readable report."""

from common import load

PRED = load("predictions.json")
PRED_A2 = load("predictions-addendum-2.json")


def report(results):
    lines, failed = [], []

    def check(name, ok, detail):
        lines.append(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
        if not ok:
            failed.append(name)

    # C1
    r, p = results["c1"], PRED["c1"]
    check(
        "C1 published snippet",
        r["published_snippet_prints"] == p["published_snippet_prints"],
        r["published_snippet_prints"],
    )
    check(
        "C1 key prefixes",
        (r["base_key_prefix"], r["user_key_prefix"]) == (p["base_key_prefix"], p["user_key_prefix"]),
        f"{r['base_key_prefix']} / {r['user_key_prefix']}",
    )
    check(
        "C1 every input changes the key",
        all(r["field_change_changes_key"].values()),
        ", ".join(k for k, v in r["field_change_changes_key"].items() if v),
    )
    check(
        "C1 same-question variants hit",
        r["same_question_variants_hit"] == p["same_question_variants_hit"],
        str(r["same_question_variants_hit"]),
    )
    check(
        "C1 punctuation variants miss",
        r["different_question_variants_miss"] == p["different_question_variants_miss"],
        str(r["different_question_variants_miss"]),
    )
    check(
        "C1 refuses an empty tenant",
        r["refuses_empty_tenant"] == p["refuses_empty_tenant"],
        str(r["refuses_empty_tenant"]),
    )

    # C2
    lines.append("")
    for d, exp in PRED["c2"]["designs"].items():
        got = results["c2"]["designs"][d]
        ok = got["hits"] == exp["hits"] and got["wrong"] == exp["wrong"] and got["model_calls"] == exp["model_calls"]
        check(
            f"C2 {d}",
            ok,
            f"hits {got['hits']}, wrong {got['wrong'] or 'none'}, model calls {got['model_calls']}/{got['requests']}",
        )
    for d, exp in PRED["c2"]["eval"].items():
        got = results["c2"]["eval"][d]
        ok = got["cache_hits"] == exp["cache_hits"] and got["graded_as_new_prompt"] == exp["graded_as_new_prompt"]
        check(
            f"C2e eval through cache, {d}",
            ok,
            f"{got['cache_hits']}/{got['questions']} from cache, {got['graded_as_new_prompt']}/{got['questions']} graded as the new prompt",
        )

    # C3
    lines.append("")
    c3, p3 = results["c3"], PRED["c3"]
    for d, exp in p3["invoices_caller"].items():
        got = c3["invoices_caller"][d]
        check(
            f"C3a {d}",
            got == exp,
            f"tool calls {got['tool_calls']}, another customer's list served {got['served_another_customers_list']}",
        )
    for d, exp in p3["refund_staleness"].items():
        got = c3["refund_staleness"][d]
        ok = got["tool_calls"] == exp["tool_calls"] and got["stale_answers"] == exp["stale_answers"]
        served = " ".join(f"t{a['t']}:{a['served']}{'*' if a['stale'] else ''}" for a in got["asks"])
        check(f"C3b {d}", ok, f"tool calls {got['tool_calls']}, stale {got['stale_answers']}/5 ({served}; * = stale)")
    for d, exp in p3["negative_cache"].items():
        got = c3["negative_cache"][d]
        ok = (
            got["tool_calls"] == exp["tool_calls"]
            and got["no_invoices_found_replies"] == exp["no_invoices_found_replies"]
        )
        check(
            f"C3c {d}",
            ok,
            f"tool calls {got['tool_calls']}, 'no invoices were found' {got['no_invoices_found_replies']}/3, "
            f"'couldn't check' {got['could_not_check_replies']}/3",
        )
    rs = c3["run_scope"]
    a2 = PRED_A2["c3_run_scope"]
    after = rs["scoped"]["read_after_own_write"] or {}
    ok = (
        rs["scoped"]["billing_reads"] == p3["run_scope"]["scoped_reads"]
        and rs["uncached"]["billing_reads"] == p3["run_scope"]["uncached_reads"]
        and rs["scoped"]["reads_per_run"] == a2["scoped_reads_per_run"]
        and rs["uncached"]["reads_per_run"] == a2["uncached_reads_per_run"]
        and after.get("status") == p3["run_scope"]["last_status_after_own_write"]
        and after.get("invoice") == a2["read_after_own_write_invoice"]
    )
    check(
        "C3d run scope",
        ok,
        f"billing reads per run {rs['scoped']['reads_per_run']} scoped vs {rs['uncached']['reads_per_run']} uncached; "
        f"run 1's read after its own write: {after.get('status')} {after.get('invoice')}",
    )

    # C4
    lines.append("")
    rel, pr = results["c4"]["release"], PRED["c4"]["release"]
    n, c = rel["no_coalescing"], rel["coalescing"]
    check(
        "C4a no coalescing",
        n["calls_290_300"] <= pr["no_coalescing"]["calls_290_300_max"]
        and n["calls_300_304"] >= pr["no_coalescing"]["calls_300_304_min"],
        f"{n['model_calls']} model calls for {n['requests']} requests; [290,300) {n['calls_290_300']}, [300,304) {n['calls_300_304']}, "
        f"[300,310) {n['calls_300_310']}, peak concurrent {n['peak_concurrent_calls']}",
    )
    check(
        "C4a coalescing",
        c["calls_290_300"] <= pr["coalescing"]["calls_290_300_max"]
        and c["calls_300_310"] <= pr["coalescing"]["calls_300_310_max"]
        and c["model_calls"] == pr["coalescing"]["model_calls"],
        f"{c['model_calls']} model calls, {c['waited_for_inflight']} waited; [300,310) {c['calls_300_310']}, peak concurrent {c['peak_concurrent_calls']}",
    )
    for d, exp in PRED["c4"]["coalesce"].items():
        got = results["c4"]["coalesce"][d]
        ok = all(got[k] == v for k, v in exp.items())
        check(
            f"C4b {d}",
            ok,
            f"{got['threads']} threads: model calls {got['model_calls']}, served {got['served']}, errors {got['errors']}",
        )

    # C5
    lines.append("")
    by_case = {(x["rule"], x["layout"], x["traffic"]): x for x in results["c5"]["cases"]}
    for exp in PRED["c5"]:
        got = by_case[tuple(exp["case"])]
        ok = all(got[k] == exp[k] for k in ("writes", "reads", "uncached", "prefix_multiplier"))
        check(
            f"C5 {'/'.join(exp['case'])}",
            ok,
            f"writes {got['writes']}, reads {got['reads']}, uncached {got['uncached']}; "
            f"cached part x{got['prefix_multiplier']}, whole input x{got['input_multiplier']}",
        )

    # C6
    if "c6" in results:
        lines.append("")
        lines.extend(report_c6(results["c6"], check))
    return "\n".join(lines) + "\n", failed


def report_c6(c6, check):
    out = [
        f"C6 model {c6['model']['model']} digest {c6['model']['digest'][:12]}, Ollama {c6['model']['ollama_version']}; "
        f"isolation: {c6['isolation']['summary']}"
    ]
    primary = c6["primary"]
    for name, a in c6["configs"].items():
        out.append(f"C6 [{name}] threshold chosen on dev: {a['threshold']} ({a['why']})")
        for split in ("dev", "test"):
            s = a["at_threshold"][split]["shared"]
            cats = ", ".join(f"{k} {v['wrong']}/{v['n']}" for k, v in s["by_category"].items() if k != "paraphrase")
            out.append(
                f"   {split}: correct hits {s['correct_hits']}, paraphrase recall {s['paraphrase_recall']}, "
                f"wrong hits {s['wrong_hits']} ({cats})"
            )
        # P6.1, P6.2, P6.6 per config
        for split in ("dev", "test"):
            ov = a["overlap"][split]
            check(
                f"P6.1 [{name}] {split} no separating threshold",
                not ov["separable"],
                f"highest wrong contrast {ov['max_wrong_contrast']} vs lowest paraphrase {ov['min_paraphrase']}",
            )
        sims_ok = all(w["sim_to_own_text"] >= 0.999 for w in a["whose_account"])
        always_wrong = all(
            row["by_category"]["whose_account"]["wrong"] == row["by_category"]["whose_account"]["n"]
            for split in ("dev", "test")
            for row in a["curve"][split]
            if row["threshold"] <= 0.99
        )
        check(
            f"P6.2 [{name}] whose_account",
            sims_ok and always_wrong,
            f"similarity to own text min {min(w['sim_to_own_text'] for w in a['whose_account'])}; wrong at every threshold <= 0.99: {always_wrong}",
        )
        scoped = [
            a["at_threshold"][sp]["scope_by_user"]["by_category"]["whose_account"]["wrong"] for sp in ("dev", "test")
        ]
        check(f"P6.6 [{name}] scope by user (construction)", scoped == [0, 0], f"whose_account wrong hits {scoped}")
    a = c6["configs"][primary]
    t = a["at_threshold"]["test"]
    s = t["shared"]
    wrong_non_whose = s["wrong_hits"] - s["by_category"]["whose_account"]["wrong"]
    check(
        "P6.3 test at the dev threshold",
        wrong_non_whose >= 1 or s["paraphrase_recall"] <= 0.5,
        f"wrong hits outside whose_account {wrong_non_whose}, paraphrase recall {s['paraphrase_recall']}",
    )
    check(
        "P6.4 unrelated hits on test",
        s["by_category"]["unrelated"]["hits"] <= 2,
        f"{s['by_category']['unrelated']['hits']}/{s['by_category']['unrelated']['n']}",
    )
    g = t["g1_fields"]["by_category"]
    g_wrong = ", ".join(f"{k} {v['wrong']}" for k, v in g.items() if k != "paraphrase")
    check(
        "P6.5 G1 removes identifier, plan_amount, time wrong hits",
        all(g[k]["wrong"] == 0 for k in ("identifier", "plan_amount", "time")),
        f"G1 wrong hits: {g_wrong}; paraphrase recall {t['g1_fields']['paraphrase_recall']}",
    )
    check(
        "P6.7 personal entries served to another customer",
        s["personal_entry_served_to_other_customer"] >= 4
        and t["curated_only"]["personal_entry_served_to_other_customer"] == 0,
        f"shared {s['personal_entry_served_to_other_customer']}, curated only {t['curated_only']['personal_entry_served_to_other_customer']}",
    )
    return out
