"""Run every scenario in PROTOCOL.md order and write runs/<UTC time>/.

python run.py                 # a reported run: checks the freezes, versions, power and ports first
python run.py --dev           # development: skips the freeze check, marks the run invalid
python run.py --dev --only W1 W4a
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import socket
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import temporalio

import freeze
import scenarios
from common import CONFIG, RUNS, TEMPORAL_BIN, port


def validity() -> dict:
    v = CONFIG["versions"]
    checks: dict = {}
    checks["python"] = platform.python_version()
    checks["python_ok"] = checks["python"] == v["python"]
    checks["temporalio"] = temporalio.__version__
    checks["temporalio_ok"] = checks["temporalio"] == v["temporalio"]
    checks["cli_sha256_ok"] = freeze.sha256(TEMPORAL_BIN) == v["temporal_cli_binary_sha256"]
    checks["cli_version"] = subprocess.run(
        [str(TEMPORAL_BIN), "--version"], capture_output=True, text=True
    ).stdout.strip()
    checks["cli_version_ok"] = checks["cli_version"] == v["temporal_cli_reports"]
    batt = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True).stdout
    checks["power"] = batt.splitlines()[0] if batt else "unknown"
    checks["ac_power"] = "AC Power" in checks["power"]
    checks["load_average_1m"] = round(os.getloadavg()[0], 2)
    busy = []
    for name in ("temporal", "temporal_http", "temporal_metrics", "model", "billing", "comms", "approvals"):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port(name))) == 0:
                busy.append(port(name))
    checks["ports_busy"] = busy
    checks["ports_ok"] = not busy
    return checks


async def run_all(run_dir: Path, only: list[str] | None) -> dict:
    observations: dict = {}
    for name, fn in scenarios.SCENARIOS:
        if only and name not in only:
            continue
        started = time.time()
        print(f"{name} ...", flush=True)
        try:
            if name == "W7offline":
                obs = await scenarios.w7_offline(run_dir / name, run_dir / "W1" / "history-case.json")
            else:
                obs = await fn(run_dir / name)
            obs["error"] = None
        except Exception as err:
            obs = {"stable": {}, "timing": {}, "error": f"{type(err).__name__}: {err}"}
            (run_dir / f"{name}-error.txt").write_text(traceback.format_exc())
        obs["timing"]["scenario_s"] = round(time.time() - started, 1)
        observations[name] = obs
        print(
            f"{name} done in {obs['timing']['scenario_s']} s{' ERROR ' + obs['error'] if obs['error'] else ''}",
            flush=True,
        )
        (run_dir / "observations.json").write_text(json.dumps(observations, indent=1, sort_keys=True))
    return observations


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", action="store_true")
    parser.add_argument("--only", nargs="*")
    args = parser.parse_args()

    checks = validity()
    frozen = freeze.check()
    checks["freeze"] = frozen
    problems = [
        k for k in ("python_ok", "temporalio_ok", "cli_sha256_ok", "cli_version_ok", "ports_ok") if not checks[k]
    ]
    if not args.dev:
        if not frozen["ok"]:
            problems.append("freeze")
        if not checks["ac_power"]:
            problems.append("ac_power")
        if args.only:
            problems.append("--only is for development runs")
    if problems:
        print(json.dumps(checks, indent=1))
        sys.exit(f"refusing to run: {problems}")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = RUNS / stamp
    run_dir.mkdir(parents=True)
    meta = {
        "started": stamp,
        "dev": args.dev,
        "valid_so_far": not args.dev,
        "checks": checks,
        "only": args.only,
        "platform": platform.platform(),
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    print(
        f"run {stamp} ({'DEV' if args.dev else 'reported'}): power={checks['power']!r} "
        f"load={checks['load_average_1m']}",
        flush=True,
    )
    asyncio.run(run_all(run_dir, args.only))
    meta["finished"] = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    meta["load_average_1m_end"] = round(os.getloadavg()[0], 2)
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    print(f"wrote {run_dir}")


if __name__ == "__main__":
    main()
