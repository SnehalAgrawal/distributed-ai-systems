"""Compare reported runs: identical stable digests, and timing ranges across them.

python compare.py runs/<a> runs/<b> runs/<c>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from report import digest


def main() -> None:
    runs = [Path(p) for p in sys.argv[1:]]
    observations = [json.loads((r / "observations.json").read_text()) for r in runs]
    digests = [digest(o) for o in observations]
    for r, d in zip(runs, digests, strict=True):
        print(f"{r.name}  {d}")
    same = len(set(digests)) == 1
    if not same:
        base = observations[0]
        for r, o in zip(runs[1:], observations[1:], strict=True):
            for name in sorted(set(base) | set(o)):
                if base.get(name, {}).get("stable") != o.get(name, {}).get("stable"):
                    print(f"  differs from {runs[0].name}: {r.name} {name}")
    timing: dict = {}
    for o in observations:
        for name, v in o.items():
            for key, value in v["timing"].items():
                if key != "scenario_s" and isinstance(value, (int, float)):
                    timing.setdefault(f"{name}.{key}", []).append(value)
    print("timing across runs (min / max):")
    for key, values in sorted(timing.items()):
        print(f"  {key:40} {min(values)} / {max(values)}   {values}")
    print(f"stable digests identical: {same}")
    sys.exit(0 if same else 1)


if __name__ == "__main__":
    main()
