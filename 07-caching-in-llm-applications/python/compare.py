"""Compare reported runs: C1-C5 results must be identical, and C6's similarity digests must match (P6.8).

python compare.py runs/<stamp1> runs/<stamp2> runs/<stamp3>
"""

import hashlib
import json
import sys
from pathlib import Path


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def main():
    runs = [json.loads((Path(p) / "results.json").read_text()) for p in sys.argv[1:]]
    lines, ok = [], True
    c15 = [digest({k: r[k] for k in ("c1", "c2", "c3", "c4", "c5")}) for r in runs]
    same = len(set(c15)) == 1
    ok &= same
    lines.append(
        f"{'PASS' if same else 'FAIL'}  C1-C5 identical across {len(runs)} runs: {c15[0][:16]}{'' if same else ' ' + str(c15)}"
    )
    for cfg in runs[0]["c6"]["digests"]:
        sims = [r["c6"]["digests"][cfg]["similarities_sha256"] for r in runs]
        vecs = [r["c6"]["digests"][cfg]["vectors_sha256"] for r in runs]
        s_ok = len(set(sims)) == 1
        ok &= s_ok
        lines.append(
            f"{'PASS' if s_ok else 'FAIL'}  P6.8 [{cfg}] similarity digests identical: {sims[0][:16]}; "
            f"vector digests {'identical' if len(set(vecs)) == 1 else 'differ'}"
        )
    analyses = [
        digest({c: {k: v for k, v in r["c6"]["configs"][c].items() if k != "similarities"} for c in r["c6"]["configs"]})
        for r in runs
    ]
    a_ok = len(set(analyses)) == 1
    ok &= a_ok
    lines.append(f"{'PASS' if a_ok else 'FAIL'}  C6 analysis identical: {analyses[0][:16]}")
    print("\n".join(lines))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
