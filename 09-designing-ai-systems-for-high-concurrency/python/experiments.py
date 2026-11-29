"""H1-H6: start the stand-in and the app as separate processes, run the load generator, collect what each recorded.

Each design gets fresh processes. Times are time.monotonic() from all three processes (one system-wide clock).
"""

import asyncio
import json
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

from common import CONFIG, get_json, percentile

PY = Path(__file__).resolve().parent
PORTS = CONFIG["ports"]
NEG = {"a": False, "b": False, "d": False}  # negative controls (c is in sim.py), set by run.py --negative-control


def wait_port(port, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise RuntimeError(f"port {port} never opened")


def port_free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


class Processes:
    def __init__(self, out_dir, cap, design):
        self.out_dir, self.cap, self.design = out_dir, cap, design
        self.procs = []

    def __enter__(self):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        for port in (PORTS["standin"], PORTS["app"]):
            if not port_free(port):
                raise RuntimeError(f"port {port} is in use")
        self.procs.append(
            self._start("standin", ["standin.py", "--port", str(PORTS["standin"]), "--cap", str(self.cap)])
        )
        wait_port(PORTS["standin"])
        self.procs.append(
            self._start(
                "app",
                [
                    "app.py",
                    "--port",
                    str(PORTS["app"]),
                    "--standin",
                    str(PORTS["standin"]),
                    "--design",
                    json.dumps(self.design),
                ],
            )
        )
        wait_port(PORTS["app"])
        return self

    def _start(self, name, argv):
        log = open(self.out_dir / f"{name}.log", "w")
        return subprocess.Popen([sys.executable, "-u", *argv], cwd=PY, stdout=log, stderr=subprocess.STDOUT)

    def __exit__(self, *exc):
        for p in self.procs:
            p.terminate()
        for p in self.procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()


def loadgen(out_dir, spec):
    spec_path, out_path = out_dir / "spec.json", out_dir / "loadgen.json"
    spec_path.write_text(json.dumps(spec))
    with open(out_dir / "loadgen.log", "w") as log:
        subprocess.run(
            [sys.executable, "-u", "loadgen.py", str(spec_path), str(out_path)],
            cwd=PY,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )
    return json.loads(out_path.read_text())


def settle_and_collect(timeout=90.0):
    """Wait until the app has finished every request (including replies drained after a user left), then fetch stats."""
    end = time.monotonic() + timeout
    while True:
        app = asyncio.run(get_json(PORTS["app"], "/stats"))
        if all(r["end"] is not None for r in app["records"]) or time.monotonic() > end:
            break
        time.sleep(0.5)
    standin = asyncio.run(get_json(PORTS["standin"], "/stats"))
    return app, standin


def run_design(out_dir, cap, design, spec):
    with Processes(out_dir, cap, design):
        lg = loadgen(out_dir, dict(spec, port=PORTS["app"]))
        app, standin = settle_and_collect()
    (out_dir / "app.json").write_text(json.dumps(app))
    (out_dir / "standin.json").write_text(json.dumps(standin))
    return lg, app, standin


# ------------------------------------------------------------------ helpers


def even(rate, n, start=0.0):
    return [start + i / rate for i in range(n)]


def req(rid, at, tokens, interval_ms, user="u", tenant="acme", priority="live", **extra):
    return dict(
        id=rid,
        at=round(at, 6),
        user=user,
        tenant=tenant,
        priority=priority,
        tokens=tokens,
        interval_ms=interval_ms,
        **extra,
    )


def lag_p99_ms(lg):
    lags = [
        (r["sent"] - r["scheduled"]) * 1000
        for r in lg["records"]
        if r["sent"] is not None and not r["id"].startswith("svc_sync")
    ]
    return round(percentile(lags, 0.99), 2) if lags else None


def r3(x):
    return None if x is None else round(x, 3)


# ------------------------------------------------------------------ H1-H6


def h1(run_dir):
    c = CONFIG["h1"]
    out = {}
    for name, interval in c["intervals_ms"].items():
        spec = {
            "requests": [
                req(f"h1{name}-{i}", at, c["tokens"], interval, user=f"u_{i % 50}")
                for i, at in enumerate(even(c["rate_per_s"], c["requests"]))
            ]
        }
        lg, app, si = run_design(run_dir / f"h1-{name}", 0, {"admission": {"kind": "none"}}, spec)
        t0 = lg["t0"]
        lo, hi = t0 + c["window_s"][0], t0 + c["window_s"][1]
        ids = {r["id"] for r in lg["records"] if lo <= r["scheduled"] < hi}
        recs = [r for r in si["records"] if r["id"] in ids and r["end"] is not None and r["start"] is not None]
        lam = len(ids) / (hi - lo)
        w = statistics.fmean(r["end"] - r["start"] for r in recs)
        samples = [n for t, n in si["samples"] if lo <= t < hi]
        L = statistics.fmean(samples)
        out[name] = {
            "interval_ms": interval,
            "lambda_per_s": r3(lam),
            "mean_duration_s": r3(w),
            "little_L": r3(lam * w),
            "measured_L": r3(L),
            "rel_err": r3(abs(L - lam * w) / (lam * w)),
            "max_in_flight": max(n for _, n in si["samples"]),
            "send_lag_p99_ms": lag_p99_ms(lg),
        }
    return out


def h2(run_dir):
    c = CONFIG["h2"]
    out = {}
    base = [
        req(f"h2-{i}", at, c["tokens"], c["interval_ms"], user=f"u_{i % 50}", patience_s=c["patience_s"])
        for i, at in enumerate(even(c["rate_per_s"], c["requests"]))
    ]
    designs = {
        "accept_all": {"admission": {"kind": "none"}, "on_disconnect": "drain"},
        "bounded": {
            "admission": dict(
                kind="bounded",
                max_in_flight=c["bounded"]["max_in_flight"],
                max_wait_s=c["bounded"]["max_wait_s"],
                retry_after_s=c["bounded"]["retry_after_s"],
            ),
            "on_disconnect": "drain",
        },
    }
    for name, design in designs.items():
        spec = {"requests": base}
        if NEG["a"] and name == "accept_all":  # negative control (a): a closed-loop generator
            spec["closed_loop"] = {"users": c["closed_loop_users"]}
        lg, app, si = run_design(run_dir / f"h2-{name}", c["cap"], design, spec)
        recs = lg["records"]
        good = [r for r in recs if r["complete"] and r["end"] - r["scheduled"] <= c["patience_s"]]
        admitted = [r for r in recs if r["status"] == 200]
        refused = [r for r in recs if r["status"] in (429, 503)]
        refusal_s = [r["end"] - r["scheduled"] for r in refused]
        out[name] = {
            "requests": len(recs),
            "goodput": len(good),
            "goodput_share": r3(len(good) / len(recs)),
            "admitted": len(admitted),
            "admitted_within_patience_share": r3(len([r for r in admitted if r in good]) / len(admitted))
            if admitted
            else None,
            "refused": len(refused),
            "refusal_p50_s": r3(percentile(refusal_s, 0.5)),
            "refusal_p95_s": r3(percentile(refusal_s, 0.95)),
            "users_gave_up": len([r for r in recs if r["left"]]),
            "completed_after_user_left": len(
                [r for r in app["records"] if r["upstream_completed"] and r["user_left"] is not None]
            ),
            "standin_generations_completed": len([r for r in si["records"] if r["generated"] == c["tokens"]]),
            "good_latency_p95_s": r3(percentile([r["end"] - r["scheduled"] for r in good], 0.95)),
            "send_lag_p99_ms": lag_p99_ms(lg),
        }
    return out


def h3(run_dir):
    c = CONFIG["h3"]
    out = {}
    spec = {
        "requests": [
            req(
                f"h3-{i}",
                at,
                c["tokens"],
                c["interval_ms"],
                user=f"u_{i}",
                disconnect_after_tokens=c["disconnect_after_tokens"],
            )
            for i, at in enumerate(even(c["rate_per_s"], c["requests"]))
        ]
    }
    for name in ("no_cancel", "cancel"):
        mode = "cancel" if name == "cancel" and not NEG["b"] else "drain"  # negative control (b) turns the cancel off
        lg, app, si = run_design(
            run_dir / f"h3-{name}", 0, {"admission": {"kind": "none"}, "on_disconnect": mode}, spec
        )
        gen = [r["generated"] for r in si["records"]]
        out[name] = {
            "requests": len(gen),
            "generated_median": statistics.median(gen),
            "generated_max": max(gen),
            "generated_total": sum(gen),
            "received_median": statistics.median(r["tokens"] for r in lg["records"]),
            "send_lag_p99_ms": lag_p99_ms(lg),
        }
    return out


def h4(run_dir):
    c = CONFIG["h4"]
    out = {}
    reqs = []
    for group, key in (("acme", "acme_users"), ("globex", "globex_users")):
        g = c[key]
        for i in range(g["count"]):
            k = 0
            while (at := g["offset_s"] + i * g["offset_step_s"] + k * g["every_s"]) < c["duration_s"]:
                uid = f"{'u' if group == 'acme' else 'g'}_{i + 1}"
                reqs.append(req(f"h4-{uid}-{k}", at, c["tokens"], c["interval_ms"], user=uid, tenant=group))
                k += 1
    s = c["svc_sync"]
    workers = {
        "count": s["workers"],
        "duration_s": c["duration_s"],
        "request": req("svc", 0, c["tokens"], c["interval_ms"], user=s["user"], tenant=s["tenant"]),
    }
    pu, pt = c["per_user"], c["per_tenant"]
    designs = {
        "none": {"admission": {"kind": "none"}},
        "per_user": {
            "admission": dict(
                kind="per_user",
                max_streams=pu["max_streams"],
                bucket_tokens=pu["bucket_tokens"],
                refill_per_min=pu["refill_per_min"],
                charge_input=pu["charge_input"],
                charge_output=pu["charge_output"],
                retry_after_s=pu["retry_after_s"],
            )
        },
        "per_tenant": {
            "admission": dict(
                kind="per_tenant",
                max_in_flight=pt["max_in_flight"],
                max_wait_s=pt["max_wait_s"],
                retry_after_s=pt["retry_after_s"],
            )
        },
    }
    if NEG["d"]:  # negative control (d): per_user with both limits off
        designs["per_user"] = {"admission": {"kind": "none"}}
    for name, design in designs.items():
        lg, app, si = run_design(run_dir / f"h4-{name}", c["cap"], design, {"requests": reqs, "workers": workers})
        res = {}
        for group, tenant in (("acme_users", "acme"), ("globex_users", "globex")):
            rs = [r for r in lg["records"] if r["tenant"] == tenant and r["user"] != s["user"]]
            ttft = [r["first_token"] - r["scheduled"] for r in rs if r["first_token"] is not None]
            res[group] = {
                "requests": len(rs),
                "refused": len([r for r in rs if r["status"] in (429, 503)]),
                "ttft_p50_s": r3(percentile(ttft, 0.5)),
                "ttft_p95_s": r3(percentile(ttft, 0.95)),
            }
            res[group]["refused_share"] = r3(res[group]["refused"] / len(rs))
        sv = [r for r in app["records"] if r["user"] == s["user"]]
        res["svc_sync"] = {
            "attempts": len(sv),
            "admitted": len([r for r in sv if r["admitted"] is not None]),
            "max_streams": app["streams_max"].get(s["user"], 0),
        }
        res["send_lag_p99_ms"] = lag_p99_ms(lg)
        out[name] = res
    return out


def h5(run_dir):
    c = CONFIG["h5"]
    live = [
        req(f"h5-live-{i}", at, c["tokens"], c["interval_ms"], user=f"l_{i % 40}", patience_s=c["patience_s"])
        for i, at in enumerate(even(c["live_per_s"], round(c["live_per_s"] * c["duration_s"])))
    ]
    bg = [
        req(f"h5-bg-{i}", at, c["tokens"], c["interval_ms"], user="summarizer", priority="background")
        for i, at in enumerate(
            even(
                c["background_per_s"], round(c["background_per_s"] * c["duration_s"]), start=0.5 / c["background_per_s"]
            )
        )
    ]
    designs = {
        "blind": {
            "admission": dict(
                kind="bounded", max_in_flight=c["max_in_flight"], max_wait_s=c["max_wait_s"], retry_after_s=5
            )
        },
        "priority": {
            "admission": dict(
                kind="priority",
                max_in_flight=c["max_in_flight"],
                max_wait_s=c["max_wait_s"],
                background_admit_below=c["background_admit_below"],
                background_retry_after_s=c["background_retry_after_s"],
            )
        },
    }
    out = {}
    for name, design in designs.items():
        lg, app, si = run_design(run_dir / f"h5-{name}", c["cap"], design, {"requests": live + bg})
        res = {}
        for cls in ("live", "background"):
            rs = [r for r in lg["records"] if r["priority"] == cls]
            ttft = [r["first_token"] - r["scheduled"] for r in rs if r["first_token"] is not None]
            refused = len([r for r in rs if r["status"] in (429, 503)])
            res[cls] = {
                "requests": len(rs),
                "refused": refused,
                "refused_share": r3(refused / len(rs)),
                "ttft_p95_s": r3(percentile(ttft, 0.95)),
                "gave_up": len([r for r in rs if r["left"]]),
            }
        res["send_lag_p99_ms"] = lag_p99_ms(lg)
        out[name] = res
    return out


def h6(run_dir):
    c = CONFIG["h6"]
    spec = {
        "requests": [
            req(f"h6-{i}", at, c["tokens"], c["interval_ms"], user=f"u_{i % 50}")
            for i, at in enumerate(even(c["rate_per_s"], c["requests"]))
        ]
    }
    out = {}
    for mode in ("held", "released"):
        design = {
            "admission": {"kind": "none"},
            "db": {
                "mode": mode,
                "pool": c["pool"],
                "read_ms": c["read_ms"],
                "write_ms": c["write_ms"],
                "timeout_s": c["pool_timeout_s"],
            },
        }
        lg, app, si = run_design(run_dir / f"h6-{mode}", 0, design, spec)
        done = [r for r in lg["records"] if r["complete"]]
        timeouts = len([r for r in app["records"] if r["db_timeout"]])
        out[mode] = {
            "requests": len(lg["records"]),
            "completed": len(done),
            "pool_timeouts": timeouts,
            "timeout_share": r3(timeouts / len(lg["records"])),
            "latency_p50_s": r3(percentile([r["end"] - r["scheduled"] for r in done], 0.5)),
            "latency_p95_s": r3(percentile([r["end"] - r["scheduled"] for r in done], 0.95)),
            "send_lag_p99_ms": lag_p99_ms(lg),
        }
    return out


EXPERIMENTS = {"h1": h1, "h2": h2, "h3": h3, "h4": h4, "h5": h5, "h6": h6}
