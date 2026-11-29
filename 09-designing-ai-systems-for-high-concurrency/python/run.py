"""Run H1-H8 into runs/<UTC timestamp>/ with the isolation gates of PROTOCOL.md.

python run.py                      every experiment; refuses to start unless every gate passes
python run.py --dev                gates measured but not enforced; the run is marked as not reportable
python run.py --only h3 [h7 ...]   a subset (never reportable)
python run.py --negative-control   H2, H3, H4 and the simulations with the four controls; the named checks must FAIL
"""

import argparse
import datetime
import json
import os
import platform
import re
import statistics
import subprocess
import sys
import time

import experiments
import freeze
import sim
from common import CONFIG, DEMO
from report import report

GATES = CONFIG["gates"]
NEG_EXPECTED = ["P2 accept_all", "P3 cancel", "P4 per_user", "P7 wait_all"]
OURS = ("standin.py", "app.py", "loadgen.py")


def sleep_overshoot_ms():
    samples = []
    for _ in range(GATES["sleep_samples"]):
        t0 = time.monotonic()
        time.sleep(GATES["sleep_s"])
        samples.append((time.monotonic() - t0 - GATES["sleep_s"]) * 1000)
    return round(statistics.median(samples), 2)


def sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def foreign_processes():
    """Other demos' runs and servers, our own process names left over, and loaded Ollama models."""
    out = []
    me = os.getpid()
    for line in sh(["ps", "-axo", "pid=,command="]).splitlines():
        pid, _, cmd = line.strip().partition(" ")
        if not pid.isdigit() or int(pid) == me:
            continue
        exe = os.path.basename(cmd.strip().split(" ", 1)[0])
        script = re.search(r"\b(run|standin|app|loadgen|worker)\.py\b", cmd)
        if (exe.startswith("python") and script) or "ollama runner" in cmd:  # not a shell whose text mentions them
            out.append(cmd[:160])
    return out


def isolation(when):
    batt = sh(["pmset", "-g", "batt"])
    info = {
        "when": when,
        "utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ac_power": "AC Power" in batt.splitlines()[0] if batt else False,
        "battery": batt.strip().splitlines()[-1].strip() if batt else None,
        "load_1m": round(os.getloadavg()[0], 2),
        "sleep_overshoot_median_ms": sleep_overshoot_ms(),
        "thermal": " ".join(sh(["pmset", "-g", "therm"]).split()),
        "foreign_processes": foreign_processes(),
        "ports_in_use": [p for p in range(8520, 8530) if not experiments.port_free(p)],
    }
    problems = []
    if GATES["ac_power"] and not info["ac_power"]:
        problems.append("not on AC power")
    if info["load_1m"] >= GATES["max_load_1m"]:
        problems.append(f"load {info['load_1m']}")
    if info["sleep_overshoot_median_ms"] > GATES["max_sleep_overshoot_ms"]:
        problems.append(f"sleep overshoot {info['sleep_overshoot_median_ms']} ms")
    if info["foreign_processes"]:
        problems.append(f"{len(info['foreign_processes'])} foreign process(es)")
    if info["ports_in_use"]:
        problems.append(f"ports in use {info['ports_in_use']}")
    info["problems"] = problems
    return info


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dev", action="store_true")
    ap.add_argument("--negative-control", action="store_true")
    ap.add_argument("--only", nargs="+", choices=[*experiments.EXPERIMENTS, "sim"])
    args = ap.parse_args()
    problems, code_frozen = freeze.check()
    if problems:
        sys.exit("refusing to run: " + "; ".join(problems))
    pre = isolation("before")
    if pre["problems"] and not args.dev:
        sys.exit("refusing to run (use --dev for a development run): " + "; ".join(pre["problems"]))
    names = args.only or [*experiments.EXPERIMENTS, "sim"]
    if args.negative_control:
        experiments.NEG.update(a=True, b=True, d=True)
        names = ["h2", "h3", "h4", "sim"]
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    rdir = DEMO / "runs" / stamp
    rdir.mkdir(parents=True)
    results = {}
    for name in names:
        t0 = time.monotonic()
        print(f"{name} ...", end=" ", flush=True)
        results[name] = (
            sim.run_all(neg_correlated=args.negative_control)
            if name == "sim"
            else experiments.EXPERIMENTS[name](rdir / name)
        )
        print(f"{time.monotonic() - t0:.0f} s", flush=True)
    post = isolation("after")
    text, failed, invalid = report(results)
    post_ok = post["sleep_overshoot_median_ms"] <= GATES["max_sleep_overshoot_ms"]
    reportable = (
        code_frozen
        and not args.dev
        and not args.only
        and not args.negative_control
        and not pre["problems"]
        and post_ok
        and not invalid
    )
    env = {
        "python": platform.python_version(),
        "macos": platform.mac_ver()[0],
        "machine": platform.machine(),
        "code_frozen": code_frozen,
        "dev": args.dev,
        "reportable": reportable,
        "isolation": [pre, post],
    }
    (rdir / "results.json").write_text(
        json.dumps({"environment": env, "results": results}, indent=1, sort_keys=True) + "\n"
    )
    kind = "NEGATIVE CONTROL" if args.negative_control else ("REPORTABLE" if reportable else "not reportable")
    iso = (
        f"before: AC {pre['ac_power']}, load {pre['load_1m']}, sleep overshoot {pre['sleep_overshoot_median_ms']} ms, "
        f"foreign processes {len(pre['foreign_processes'])}; after: load {post['load_1m']}, sleep overshoot "
        f"{post['sleep_overshoot_median_ms']} ms; thermal after: {post['thermal'][:120]}"
    )
    header = f"run {stamp}; {kind}\n{iso}\n\n"
    if args.negative_control:
        missing = [n for n in NEG_EXPECTED if n not in failed]
        text += (
            f"\nnegative control: expected failures {NEG_EXPECTED}; "
            + ("all present (as expected)" if not missing else f"MISSING {missing}")
            + "\n"
        )
    (rdir / ("negative-control.txt" if args.negative_control else "report.txt")).write_text(header + text)
    print(header + text)
    if failed:
        print(f"{len(failed)} check(s) failed: {', '.join(failed)}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
