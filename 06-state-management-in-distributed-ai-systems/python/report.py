"""Check results.json against the frozen predictions (data/predictions.json, addendum 1 overrides, addenda 2 and 3 additions).

    python report.py <results.json> [--negative-control]

Exit 0 when every check passes, 1 otherwise. --negative-control changes the two expectations named
in predictions.json on purpose (C007, C105); it must report exactly those two as FAIL and exit 1.
"""

import json
import sys

from common import DATA


def checks(negative_control=False):
    spec = json.loads((DATA / "predictions.json").read_text())
    overrides = json.loads((DATA / "predictions-addendum-1.json").read_text())["overrides"]
    added = [c for n in (2, 3) for c in json.loads((DATA / f"predictions-addendum-{n}.json").read_text())["checks"]]
    out = []
    for c in spec["checks"] + added:
        expect = overrides.get(c["id"], c["expect"])
        if negative_control and c["id"] in spec["negative_control"]:
            expect = spec["negative_control"][c["id"]]
        out.append({**c, "expect": expect, "amended": c["id"] in overrides})
    return out


def lookup(results, path):
    node = results
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return "<missing>"
        node = node[key]
    return node


def report(results, negative_control=False):
    lines, failed = [], []
    for c in checks(negative_control):
        got = lookup(results, c["path"])
        ok = got == c["expect"]
        if not ok:
            failed.append(c["id"])
        note = " (addendum 1)" if c["amended"] else ""
        lines.append(
            f"{'PASS' if ok else 'FAIL'} {c['id']} {c['path']} = {json.dumps(got)}"
            + ("" if ok else f"  expected {json.dumps(c['expect'])}")
            + note
        )
    total = len(lines)
    lines.append("")
    lines.append(f"{total - len(failed)}/{total} checks passed" + (f"; FAIL: {', '.join(failed)}" if failed else ""))
    lines.append("")
    lines.append("Observations (not checks):")
    for design, row in sorted(results.get("E8", {}).items()):
        lines.append(
            f"  E8 {design}: raw_bytes_in = {json.dumps(row.get('raw_bytes_in'))};"
            f" remaining = {json.dumps(row.get('remaining'), sort_keys=True)}"
        )
    lines.append(f"  environment: {json.dumps(results.get('environment'), sort_keys=True)}")
    return "\n".join(lines) + "\n", failed


def main():
    results = json.loads(open(sys.argv[1]).read())
    text, failed = report(results, "--negative-control" in sys.argv)
    sys.stdout.write(text)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
