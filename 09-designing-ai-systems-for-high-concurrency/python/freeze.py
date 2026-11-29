"""Freeze or check the inputs and the code by SHA-256 (copied from 08-designing-multi-tenant-ai-platforms, unchanged).

python freeze.py             check results/freeze-inputs*.json and, if present, results/freeze.json
python freeze.py --inputs    write results/freeze-inputs.json (PROTOCOL.md and data/, before any code)
python freeze.py --code      write results/freeze.json (the code freeze, before the first reported run)
"""

import datetime
import hashlib
import json
import sys

from common import DEMO

RESULTS = DEMO / "results"


def files(kind):
    if kind == "inputs":
        found = ["PROTOCOL.md"] + [p.name for p in DEMO.glob("PROTOCOL-ADDENDUM-*.md")]
        found += [p.relative_to(DEMO).as_posix() for p in (DEMO / "data").rglob("*") if p.is_file()]
    else:
        found = [p.relative_to(DEMO).as_posix() for p in (DEMO / "python").rglob("*.py")]
    return sorted(found)


def sha(path):
    return hashlib.sha256((DEMO / path).read_bytes()).hexdigest()


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check():
    """Returns (problems, code_frozen)."""
    problems = []
    inputs = sorted(RESULTS.glob("freeze-inputs*.json"))
    if not inputs:
        return ["inputs were never frozen"], False
    recorded_inputs = {}
    for f in inputs:
        recorded_inputs.update(json.loads(f.read_text())["sha256"])
    for path in sorted(set(recorded_inputs) | set(files("inputs"))):
        if path not in recorded_inputs or not (DEMO / path).exists() or sha(path) != recorded_inputs[path]:
            problems.append(f"{path} differs from the input freeze")
    frozen = RESULTS / "freeze.json"
    if not frozen.exists():
        return problems, False
    recorded = json.loads(frozen.read_text())["sha256"]
    code = files("code")
    for path in sorted(set(recorded) | set(code)):
        if path not in recorded or path not in code or sha(path) != recorded[path]:
            problems.append(f"{path} differs from freeze.json")
    return problems, True


def write(kind, name):
    out = {"frozen_at_utc": stamp(), "sha256": {p: sha(p) for p in files(kind)}}
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / name).write_text(json.dumps(out, indent=1) + "\n")
    print(f"froze {len(out['sha256'])} files at {out['frozen_at_utc']} -> results/{name}")


def main():
    if "--inputs" in sys.argv:
        if any(RESULTS.glob("freeze-inputs*.json")):
            sys.exit("inputs already frozen; changes need a hashed addendum")
        write("inputs", "freeze-inputs.json")
        return
    if "--code" in sys.argv:
        problems, _ = check()
        if problems:
            sys.exit("inputs changed: " + "; ".join(problems))
        write("code", "freeze.json")
        return
    problems, frozen = check()
    print(
        "\n".join(problems) if problems else f"inputs match; code {'matches freeze.json' if frozen else 'not frozen'}"
    )
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
