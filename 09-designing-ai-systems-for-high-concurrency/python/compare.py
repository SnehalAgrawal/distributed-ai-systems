"""Compare reported runs: every check's verdict must agree, and the fake-clock results (sim) must be identical.

python compare.py ../runs/A ../runs/B ../runs/C

Real-time numbers differ from run to run; this prints the range of the ones the article quotes.
"""

import json
import sys
from pathlib import Path

from report import report

KEYS = [
    ("h1", "A", "measured_L"),
    ("h1", "B", "measured_L"),
    ("h2", "accept_all", "goodput"),
    ("h2", "bounded", "goodput"),
    ("h2", "bounded", "refusal_p95_s"),
    ("h2", "accept_all", "completed_after_user_left"),
    ("h3", "no_cancel", "generated_median"),
    ("h3", "cancel", "generated_median"),
    ("h4", "none", "acme_users", "ttft_p95_s"),
    ("h4", "none", "globex_users", "ttft_p95_s"),
    ("h4", "per_user", "acme_users", "ttft_p95_s"),
    ("h4", "per_user", "svc_sync", "admitted"),
    ("h4", "per_tenant", "globex_users", "ttft_p95_s"),
    ("h4", "per_tenant", "acme_users", "ttft_p95_s"),
    ("h5", "blind", "live", "refused"),
    ("h5", "priority", "live", "refused"),
    ("h5", "priority", "background", "refused"),
    ("h6", "held", "pool_timeouts"),
    ("h6", "released", "latency_p95_s"),
]


def dig(d, path):
    for k in path:
        d = d[k]
    return d


def main():
    runs = [json.loads((Path(p) / "results.json").read_text()) for p in sys.argv[1:]]
    verdicts = []
    for r in runs:
        text, failed, invalid = report(r["results"])
        verdicts.append({line.split(":")[0] for line in text.splitlines() if line.startswith(("PASS", "FAIL"))})
    same_verdicts = all(v == verdicts[0] for v in verdicts)
    same_sim = all(r["results"]["sim"] == runs[0]["results"]["sim"] for r in runs)
    reportable = [r["environment"]["reportable"] for r in runs]
    print(f"{'PASS' if same_verdicts else 'FAIL'}  check verdicts identical across {len(runs)} runs")
    print(f"{'PASS' if same_sim else 'FAIL'}  fake-clock results (H7, H8) identical")
    print(f"{'PASS' if all(reportable) else 'FAIL'}  every run reportable: {reportable}")
    for path in KEYS:
        vals = [dig(r["results"], path) for r in runs]
        print(f"      {'.'.join(path)}: {vals}")
    sys.exit(0 if same_verdicts and same_sim and all(reportable) else 1)


if __name__ == "__main__":
    main()
