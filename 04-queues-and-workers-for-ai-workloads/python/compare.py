"""Compare three runs: is every scenario's stable section identical? What is the range of each timing?

python compare.py ../runs/<a> ../runs/<b> ../runs/<c>     # writes compare.txt next to the last run
"""

import json
import pathlib
import sys

if __name__ == "__main__":
    dirs = [pathlib.Path(d) for d in sys.argv[1:]]
    runs = [json.loads((d / "observations.json").read_text()) for d in dirs]
    lines = ["Runs: " + ", ".join(r["environment"]["started_utc"] for r in runs), ""]
    identical = True
    for name in runs[0]["observations"]:
        stables = [json.dumps(r["observations"][name]["stable"], sort_keys=True) for r in runs]
        same = len(set(stables)) == 1
        identical &= same
        lines.append(f"{name}: stable section {'identical' if same else 'DIFFERS'} across {len(runs)} runs")
        if not same:
            for key in runs[0]["observations"][name]["stable"]:
                values = [r["observations"][name]["stable"].get(key) for r in runs]
                if len({json.dumps(v, sort_keys=True) for v in values}) > 1:
                    lines.append(f"    {key}: {values}")
    lines += ["", "Timings (min .. max across runs):"]
    for name in runs[0]["observations"]:
        for key in runs[0]["observations"][name]["timing"]:
            values = [r["observations"][name]["timing"][key] for r in runs]
            if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
                lines.append(f"  {name} {key}: {min(values)} .. {max(values)}  {values}")
            else:  # lists, dicts, strings (PROTOCOL-ADDENDUM-1): the values, and whether they are the same
                same_values = len({json.dumps(v, sort_keys=True) for v in values}) == 1
                lines.append(f"  {name} {key}: {'identical' if same_values else 'differs'}  {json.dumps(values)}")
    lines += ["", "RESULT: stable sections identical" if identical else "RESULT: stable sections DIFFER"]
    text = "\n".join(lines) + "\n"
    (dirs[-1] / "compare.txt").write_text(text)
    print(text)
    sys.exit(0 if identical else 1)
