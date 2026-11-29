"""Freeze or check the inputs and the code by SHA-256.

python freeze.py            check results/freeze-inputs*.json and, if present, results/freeze.json
python freeze.py --code     write results/freeze.json (the code freeze, before the first reported run)
"""

import datetime
import hashlib
import json
import sys

from common import DEMO

CODE = sorted(p.relative_to(DEMO).as_posix() for p in (DEMO / "python").rglob("*.py"))


def sha(path):
    return hashlib.sha256((DEMO / path).read_bytes()).hexdigest()


def check():
    """Returns (problems, code_frozen)."""
    problems = []
    for name in (
        "freeze-inputs.json",
        "freeze-inputs-addendum-1.json",
        "freeze-inputs-addendum-2.json",
        "freeze-inputs-addendum-3.json",
    ):
        for path, digest in json.loads((DEMO / "results" / name).read_text())["sha256"].items():
            if sha(path) != digest:
                problems.append(f"{path} changed since {name}")
    frozen = DEMO / "results" / "freeze.json"
    if not frozen.exists():
        return problems, False
    recorded = json.loads(frozen.read_text())["sha256"]
    for path in sorted(set(recorded) | set(CODE)):
        if path not in recorded or path not in CODE or sha(path) != recorded[path]:
            problems.append(f"{path} differs from freeze.json")
    return problems, True


def main():
    if "--code" in sys.argv:
        problems, _ = check()
        if problems:
            sys.exit("inputs changed: " + "; ".join(problems))
        out = {
            "frozen_at_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sha256": {p: sha(p) for p in CODE},
        }
        (DEMO / "results" / "freeze.json").write_text(json.dumps(out, indent=1) + "\n")
        print(f"froze {len(CODE)} files at {out['frozen_at_utc']}")
        return
    problems, frozen = check()
    print(
        "\n".join(problems) if problems else f"inputs match; code {'matches freeze.json' if frozen else 'not frozen'}"
    )
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
