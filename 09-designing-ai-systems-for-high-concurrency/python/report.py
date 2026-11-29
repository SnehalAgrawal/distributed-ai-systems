"""Check a run's results against data/predictions.json, check each real-time design's validity, write the report."""

from common import CONFIG, PRED


def report(r):
    lines, failed, invalid = [], [], []

    def check(name, ok, detail):
        lines.append(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
        if not ok:
            failed.append(name)

    def within(x, lo, hi):
        return x is not None and lo <= x <= hi

    # validity: the generator kept to its schedule in every real-time design
    max_lag = CONFIG["gates"]["max_send_lag_p99_ms"]
    for h in ("h1", "h2", "h3", "h4", "h5", "h6"):
        for design, m in r.get(h, {}).items():
            lag = m.get("send_lag_p99_ms")
            if lag is None or lag > max_lag:
                invalid.append(f"{h} {design}")
    lines.append(
        f"VALIDITY  generator send lag p99 <= {max_lag:.0f} ms in every design: "
        + ("yes" if not invalid else f"NO ({', '.join(invalid)})")
    )
    lines.append("")

    if "h1" in r:
        p, a, b = PRED["h1"], r["h1"]["A"], r["h1"]["B"]
        ratio = b["measured_L"] / a["measured_L"]
        check(
            "P1 Little's law",
            a["rel_err"] <= p["little_rel_err_max"] and b["rel_err"] <= p["little_rel_err_max"],
            f"A: L {a['measured_L']} vs lambda*W {a['little_L']} (W {a['mean_duration_s']} s); "
            f"B: L {b['measured_L']} vs {b['little_L']} (W {b['mean_duration_s']} s)",
        )
        check("P1 concurrency follows latency", within(ratio, *p["ratio_B_over_A"]), f"L_B / L_A = {ratio:.3f}")
    if "h2" in r:
        p, aa, bd = PRED["h2"], r["h2"]["accept_all"], r["h2"]["bounded"]
        check(
            "P2 accept_all",
            aa["goodput_share"] <= p["accept_all"]["goodput_share_max"]
            and aa["completed_after_user_left"] >= p["accept_all"]["completed_after_user_left_min"],
            f"goodput {aa['goodput']}/{aa['requests']} ({aa['goodput_share']}), users gave up {aa['users_gave_up']}, "
            f"replies completed after the user left {aa['completed_after_user_left']}",
        )
        q = p["bounded"]
        check(
            "P2 bounded",
            bd["goodput_share"] >= q["goodput_share_min"]
            and bd["goodput"] >= q["goodput_vs_accept_all_min"] * aa["goodput"]
            and (bd["admitted_within_patience_share"] or 0) >= q["admitted_within_patience_min"]
            and within(bd["refusal_p95_s"], *q["refusal_p95_s"])
            and bd["completed_after_user_left"] <= q["completed_after_user_left_max"],
            f"goodput {bd['goodput']}/{bd['requests']} ({bd['goodput_share']}), admitted {bd['admitted']} "
            f"({bd['admitted_within_patience_share']} within patience), refused {bd['refused']} after p50 "
            f"{bd['refusal_p50_s']} s / p95 {bd['refusal_p95_s']} s, completed after the user left {bd['completed_after_user_left']}",
        )
    if "h3" in r:
        p, nc, c = PRED["h3"], r["h3"]["no_cancel"], r["h3"]["cancel"]
        check(
            "P3 no_cancel",
            nc["generated_median"] == p["no_cancel"]["median_generated"],
            f"tokens generated per request: median {nc['generated_median']}, user received {nc['received_median']}",
        )
        check(
            "P3 cancel",
            c["generated_median"] <= p["cancel"]["median_generated_max"]
            and c["generated_max"] <= p["cancel"]["max_generated_max"],
            f"tokens generated per request: median {c['generated_median']}, max {c['generated_max']}, user received "
            f"{c['received_median']}",
        )
    if "h4" in r:
        p, h = PRED["h4"], r["h4"]

        def g(d, grp, k):
            return h[d][grp][k]

        check(
            "P4 none",
            (g("none", "acme_users", "ttft_p95_s") or 0) >= p["none"]["acme_users_ttft_p95_min_s"]
            and (g("none", "globex_users", "ttft_p95_s") or 0) >= p["none"]["globex_users_ttft_p95_min_s"],
            f"TTFT p95 acme users {g('none', 'acme_users', 'ttft_p95_s')} s, globex users "
            f"{g('none', 'globex_users', 'ttft_p95_s')} s; svc_sync max streams {h['none']['svc_sync']['max_streams']}",
        )
        q = p["per_user"]
        pu = h["per_user"]
        check(
            "P4 per_user",
            within(pu["acme_users"]["ttft_p95_s"], 0, q["acme_users_ttft_p95_max_s"])
            and within(pu["globex_users"]["ttft_p95_s"], 0, q["globex_users_ttft_p95_max_s"])
            and pu["acme_users"]["refused"] + pu["globex_users"]["refused"] <= q["normal_refused_max"]
            and pu["svc_sync"]["admitted"] <= q["svc_sync_admitted_max"]
            and pu["svc_sync"]["max_streams"] <= q["svc_sync_max_streams"],
            f"TTFT p95 acme users {pu['acme_users']['ttft_p95_s']} s, globex users {pu['globex_users']['ttft_p95_s']} s; "
            f"normal users refused {pu['acme_users']['refused'] + pu['globex_users']['refused']}; svc_sync admitted "
            f"{pu['svc_sync']['admitted']} of {pu['svc_sync']['attempts']} attempts, max streams {pu['svc_sync']['max_streams']}",
        )
        q = p["per_tenant"]
        pt = h["per_tenant"]
        check(
            "P4 per_tenant",
            within(pt["globex_users"]["ttft_p95_s"], 0, q["globex_users_ttft_p95_max_s"])
            and pt["globex_users"]["refused"] <= q["globex_refused_max"]
            and (
                (pt["acme_users"]["ttft_p95_s"] or 0) >= q["acme_users_ttft_p95_min_s"]
                or pt["acme_users"]["refused_share"] >= q["acme_users_refused_share_min"]
            ),
            f"globex users TTFT p95 {pt['globex_users']['ttft_p95_s']} s, refused {pt['globex_users']['refused']}; acme "
            f"users TTFT p95 {pt['acme_users']['ttft_p95_s']} s, refused {pt['acme_users']['refused']}/{pt['acme_users']['requests']}",
        )
    if "h5" in r:
        p, bl, pr = PRED["h5"], r["h5"]["blind"], r["h5"]["priority"]
        check(
            "P5 blind",
            bl["live"]["refused_share"] >= p["blind"]["live_refused_share_min"],
            f"live refused {bl['live']['refused']}/{bl['live']['requests']}, background refused "
            f"{bl['background']['refused']}/{bl['background']['requests']}",
        )
        q = p["priority"]
        check(
            "P5 priority",
            pr["live"]["refused_share"] <= q["live_refused_share_max"]
            and within(pr["live"]["ttft_p95_s"], 0, q["live_ttft_p95_max_s"])
            and pr["background"]["refused_share"] >= q["background_refused_share_min"],
            f"live refused {pr['live']['refused']}/{pr['live']['requests']}, live TTFT p95 {pr['live']['ttft_p95_s']} s; "
            f"background refused {pr['background']['refused']}/{pr['background']['requests']}",
        )
    if "h6" in r:
        p, he, re_ = PRED["h6"], r["h6"]["held"], r["h6"]["released"]
        check(
            "P6 held",
            he["timeout_share"] >= p["held"]["timeout_share_min"],
            f"completed {he['completed']}/{he['requests']}, pool timeouts {he['pool_timeouts']}, latency p95 {he['latency_p95_s']} s",
        )
        check(
            "P6 released",
            re_["pool_timeouts"] <= p["released"]["timeouts_max"]
            and within(re_["latency_p95_s"], 0, p["released"]["latency_p95_max_s"]),
            f"completed {re_['completed']}/{re_['requests']}, pool timeouts {re_['pool_timeouts']}, latency p95 {re_['latency_p95_s']} s",
        )
    if "sim" in r:
        p, h7 = PRED["h7"], r["sim"]["h7"]
        for d in ("wait_all", "four_of_five", "hedge"):
            ok = abs(h7[d]["slow_share"] - p[d]["slow_share"]) <= p[d]["tolerance"]
            detail = f"slow share {h7[d]['slow_share']} (predicted {p[d]['slow_share']} ± {p[d]['tolerance']})"
            if d == "hedge":
                ok &= abs(h7[d]["extra_calls_share"] - p[d]["extra_calls_share"]) <= p[d]["extra_tolerance"]
                detail += f", extra calls {h7[d]['extra_calls_share']}"
            check(f"P7 {d}", ok, detail)
        p, ra, rp = PRED["h8"], r["sim"]["h8"]["release_all"], r["sim"]["h8"]["ramped"]
        drain_ok = (
            ra["drain_s"] is not None
            and rp["drain_s"] is not None
            and rp["drain_s"] <= ra["drain_s"] + p["ramped_drain_extra_max_s"]
        )
        check(
            "P8 herd",
            ra["peak_attempts_per_s"] >= p["release_all_peak_min"]
            and rp["peak_attempts_per_s"] <= p["ramped_peak_max"]
            and rp["r429_after_recovery"] <= p["ramped_429_vs_release_all_max"] * ra["r429_after_recovery"]
            and drain_ok,
            f"release_all: peak {ra['peak_attempts_per_s']}/s, 429s {ra['r429_after_recovery']} (normal traffic "
            f"{ra['r429_normal']}), drained in {ra['drain_s']} s; ramped: peak {rp['peak_attempts_per_s']}/s, 429s "
            f"{rp['r429_after_recovery']} (normal {rp['r429_normal']}), drained in {rp['drain_s']} s",
        )
    return "\n".join(lines) + "\n", failed, invalid
