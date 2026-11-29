"""Run every scenario once and write runs/<UTC time>/observations.json.

    python run.py              # Q1-Q12, about four minutes
    python run.py --only Q3    # one scenario, for development (not a reported run)
    python run.py --dev        # skip the sleep-overshoot gate; the run is marked as not reportable

Checks the input freeze (results/freeze-inputs.json) and, once it exists, the code freeze (results/freeze.json)
before anything runs.
"""

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import sqlite3
import statistics
import sys
import time

from common import DEMO
from scenarios import SCENARIOS

CODE = [
    "common.py",
    "pipeline.py",
    "standin.py",
    "broker.py",
    "store.py",
    "jobs_api.py",
    "worker.py",
    "reconciler.py",
    "scenarios.py",
    "run.py",
    "report.py",
    "compare.py",
    "freeze.py",
    "test_demo.py",
    "article_snippet.py",
    "run_article_snippet.py",
]


def sha256(rel: str) -> str:
    path = DEMO / "python" / rel if rel.endswith(".py") else DEMO / rel
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_freezes() -> dict:
    inputs = json.loads((DEMO / "results" / "freeze-inputs.json").read_text())
    for rel, digest in inputs["files"].items():
        if sha256(rel) != digest:
            sys.exit(f"input changed since the freeze: {rel}")
    freeze_path = DEMO / "results" / "freeze.json"
    code_frozen = freeze_path.exists()
    if code_frozen:
        for rel, digest in json.loads(freeze_path.read_text())["files"].items():
            if sha256(rel) != digest:
                sys.exit(f"code changed since the freeze: {rel}")
    return {"inputs_frozen_at": inputs["frozen_at_utc"], "code_frozen": code_frozen}


def sleep_overshoot() -> float:
    samples = []
    for _ in range(20):
        t0 = time.monotonic()
        time.sleep(0.05)
        samples.append(time.monotonic() - t0 - 0.05)
    return statistics.median(samples)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=list(SCENARIOS))
    ap.add_argument("--dev", action="store_true", help="skip the calibration gate; not a reportable run")
    args = ap.parse_args()
    freezes = check_freezes()
    overshoot = sleep_overshoot()
    limit = json.loads((DEMO / "data" / "config.json").read_text())["tolerances"]["sleep_overshoot_s"]
    if overshoot > limit and not args.dev:
        sys.exit(f"median sleep overshoot {overshoot * 1000:.1f} ms is over the {limit * 1000:.0f} ms limit")
    started = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    run_dir = DEMO / "runs" / started.strftime("%Y%m%dT%H%M%SZ")
    run_dir.mkdir(parents=True)
    names = [args.only] if args.only else list(SCENARIOS)
    load = round(os.getloadavg()[0], 2)
    observations = {}
    for name in names:
        t0 = time.monotonic()
        print(f"{name} ...", end=" ", flush=True)
        observations[name] = SCENARIOS[name](run_dir / name)
        print(f"{time.monotonic() - t0:.1f} s", flush=True)
    finished = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    tracebacks = sorted(str(p.relative_to(run_dir)) for p in run_dir.rglob("*.out") if "Traceback" in p.read_text())
    out = {
        "environment": {
            "started_utc": started.isoformat(),
            "finished_utc": finished.isoformat(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "platform": platform.platform(),
            "machine": platform.machine(),
            "load_average_1m_at_start": load,
            "sleep_overshoot_median_ms": round(overshoot * 1000, 2),
            "scenarios": names,
            "dev_run": args.dev or bool(args.only),
            "process_tracebacks": tracebacks,
            **freezes,
        },
        "observations": observations,
    }
    (run_dir / "observations.json").write_text(json.dumps(out, indent=1) + "\n")
    print(f"wrote {run_dir.relative_to(DEMO)}/observations.json")
