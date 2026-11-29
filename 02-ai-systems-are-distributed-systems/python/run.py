"""Run every experiment once and save the observations: python run.py   (then: python report.py ../runs/<stamp>)

Order: check both freeze manifests, calibrate this machine, then E1-E10 (N1 runs inside E8), then E11-E14
(PROTOCOL-ADDENDUM-1) and E15 (PROTOCOL-ADDENDUM-2).
Writes runs/<UTC time>/observations.json plus every experiment's logs and SQLite files (runs/ is not committed).
About a minute. Standard library only; no model, no network beyond 127.0.0.1.

    python run.py --only E8      one experiment, for development (not a full run)
"""

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone

from services import Cluster
from shared.config import DEMO, load_config

INPUTS = [
    "PROTOCOL.md",
    "PROTOCOL-ADDENDUM-1.md",
    "PROTOCOL-ADDENDUM-2.md",
    "data/config.json",
    "data/helpcenter.json",
    "data/billing.json",
]
CODE = [
    "python/shared/__init__.py",
    "python/shared/calls.py",
    "python/shared/config.py",
    "python/shared/db.py",
    "python/shared/log.py",
    "python/shared/service.py",
    "python/shared/text.py",
    "python/app/__init__.py",
    "python/app/server.py",
    "python/retrieval/__init__.py",
    "python/retrieval/server.py",
    "python/model/__init__.py",
    "python/model/server.py",
    "python/payments/__init__.py",
    "python/payments/server.py",
    "python/services.py",
    "python/client.py",
    "python/timeline.py",
    "python/experiments.py",
    "python/run.py",
    "python/report.py",
    "python/compare.py",
    "python/freeze.py",
    "python/tests/__init__.py",
    "python/tests/support.py",
    "python/tests/test_calls.py",
    "python/tests/test_services.py",
    "python/tests/test_app.py",
    "python/tests/test_lifecycle.py",
]


def sha256(rel):
    return hashlib.sha256((DEMO / rel).read_bytes()).hexdigest()


def freeze_check(manifest_name, files):
    manifest = DEMO / "results" / manifest_name
    current = {f: sha256(f) for f in files if (DEMO / f).exists()}
    if not manifest.exists():
        return {"manifest": manifest_name, "frozen_at_utc": None, "matches": None, "changed": None}
    frozen = json.loads(manifest.read_text())
    changed = sorted(f for f in set(files) | set(frozen["files"]) if frozen["files"].get(f) != current.get(f))
    return {
        "manifest": manifest_name,
        "frozen_at_utc": frozen["frozen_at_utc"],
        "matches": not changed,
        "changed": changed,
    }


def calibrate(base, config):
    over = []
    for _ in range(20):
        t = time.monotonic()
        time.sleep(0.05)
        over.append(time.monotonic() - t - 0.05)
    rtt = []
    with Cluster(os.path.join(base, "calibration"), config) as c:
        for _ in range(20):
            t = time.monotonic()
            assert c.request("app", "GET", "/health").ok
            rtt.append(time.monotonic() - t)
    return {
        "sleep_50ms_overshoot_ms": {
            "median": round(statistics.median(over) * 1000, 3),
            "max": round(max(over) * 1000, 3),
        },
        "health_rtt_ms": {"median": round(statistics.median(rtt) * 1000, 3), "max": round(max(rtt) * 1000, 3)},
    }


def environment():
    def run(*args):
        try:
            return subprocess.run(args, cwd=DEMO, capture_output=True, text=True).stdout.strip()
        except OSError:
            return None

    cpu = run("sysctl", "-n", "machdep.cpu.brand_string") if sys.platform == "darwin" else platform.processor()
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": cpu,
        "load_average": [round(x, 2) for x in os.getloadavg()],
        "repository_head": run("git", "rev-parse", "--short", "HEAD"),
        "demo_files_uncommitted": bool(run("git", "status", "--porcelain", "--", ".")),
    }


def main(only):
    import experiments

    config = load_config()
    started = datetime.now(timezone.utc)
    stamp = started.strftime("%Y%m%dT%H%M%SZ") + (f"-{only}" if only else "")
    out = DEMO / "runs" / stamp
    out.mkdir(parents=True, exist_ok=True)
    obs = {
        "started_utc": started.isoformat(timespec="seconds"),
        "freeze_inputs": freeze_check("freeze-inputs.json", INPUTS),
        "freeze_code": freeze_check("freeze.json", CODE),
        "environment": environment(),
        "calibration": calibrate(str(out), config),
        "experiments": {},
        "seconds": {},
    }
    for name, fn in experiments.ALL.items():
        if only and name != only:
            continue
        print(f"{name} ...", flush=True)
        t = time.monotonic()
        obs["experiments"][name] = fn(str(out))
        obs["seconds"][name] = round(time.monotonic() - t, 1)
    obs["finished_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    obs["environment"]["load_average_end"] = [round(x, 2) for x in os.getloadavg()]
    (out / "observations.json").write_text(json.dumps(obs, indent=1))
    print(f"Wrote {out / 'observations.json'}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    main(ap.parse_args().only)
