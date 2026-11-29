"""Run E1-E10 into runs/<UTC timestamp>/ and check the results.

python run.py              every scenario
python run.py E3 E6        development: only these (not a reportable run)
"""

import datetime
import json
import platform
import sqlite3
import sys

import freeze
from common import CONFIG, DEMO
from harness import port_free, secure_delete_setting
from report import report
from scenarios import ALL


def main():
    only = [a for a in sys.argv[1:] if a in ALL]
    problems, code_frozen = freeze.check()
    if problems:
        sys.exit("refusing to run: " + "; ".join(problems))
    busy = [p for p in (CONFIG["ports"]["memory"], CONFIG["ports"]["provider"]) if not port_free(p)]
    if busy:
        sys.exit(f"refusing to run: ports in use {busy}")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    rdir = DEMO / "runs" / stamp
    rdir.mkdir(parents=True)
    results = {}
    for name, fn in ALL.items():
        if only and name not in only:
            continue
        print(f"{name} ...", flush=True)
        results[name] = fn(rdir / name)
    results["environment"] = {
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "macos": platform.mac_ver()[0],
        "secure_delete_default": secure_delete_setting(),
    }
    (rdir / "results.json").write_text(json.dumps(results, indent=1, sort_keys=True) + "\n")
    text, failed = report(results)
    reportable = code_frozen and not only
    header = f"run {stamp}; {'reportable (code frozen, all scenarios)' if reportable else 'development run'}\n\n"
    (rdir / "report.txt").write_text(header + text)
    print(header + text)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
