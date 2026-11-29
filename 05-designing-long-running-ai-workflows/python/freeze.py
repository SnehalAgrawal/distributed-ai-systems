"""Hash the inputs and the code, and check them before a reported run.

python freeze.py           # write results/freeze.json (the code freeze)
python freeze.py --check   # compare everything with results/freeze-inputs*.json and results/freeze.json
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

DEMO = Path(__file__).resolve().parent.parent
RESULTS = DEMO / "results"
CODE = sorted(p.relative_to(DEMO).as_posix() for p in (DEMO / "python").glob("*.py"))


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def check() -> dict:
    out: dict = {"ok": True, "mismatches": []}
    inputs = ("freeze-inputs.json", "freeze-inputs-addendum-1.json", "freeze-inputs-addendum-2.json")
    for name in (*inputs, "freeze-inputs-addendum-3.json", "freeze.json"):
        f = RESULTS / name
        if not f.exists():
            out["ok"] = False
            out["mismatches"].append(f"{name} missing")
            continue
        recorded = json.loads(f.read_text())["sha256"]
        for rel, digest in recorded.items():
            if not (DEMO / rel).exists() or sha256(DEMO / rel) != digest:
                out["ok"] = False
                out["mismatches"].append(rel)
        if name == "freeze.json":
            extra = sorted(set(CODE) - set(recorded))
            if extra:
                out["ok"] = False
                out["mismatches"].extend(f"not frozen: {e}" for e in extra)
    return out


def main() -> None:
    if "--check" in sys.argv:
        result = check()
        print(json.dumps(result, indent=1))
        sys.exit(0 if result["ok"] else 1)
    files = CODE
    out = {
        "frozen_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sha256": {f: sha256(DEMO / f) for f in files},
    }
    (RESULTS / "freeze.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
