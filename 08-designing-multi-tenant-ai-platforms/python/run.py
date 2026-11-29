"""Run T1-T3 into runs/<UTC timestamp>/ and check the results.

python run.py                      every scenario (reportable once the code is frozen)
python run.py --negative-control   the three negative controls; the report must FAIL and the run exit 1. It also
                                   runs the normal configuration and lists the checks that fail only under the
                                   controls (PROTOCOL-ADDENDUM-1.md expects 12 of them).

A normal run also runs the post-freeze checks of PROTOCOL-ADDENDUM-1.md, -2.md and -3.md (sensitivity.py). They are reported in their
own section and never change the exit code.
"""

import datetime
import json
import platform
import sys

import freeze
import report as report_module
import scenarios
import sensitivity
from common import DEMO
from report import report

EXPECTED_CONTROL_FAILURES = (
    ["T1 all correct"] + [f"T1 {name}" for name in report_module.PRED["t1"]["ablations"]] + ["P3.4 D4_lanes_fifo"]
)


def main():
    negative = "--negative-control" in sys.argv
    problems, code_frozen = freeze.check()
    if problems:
        sys.exit("refusing to run: " + "; ".join(problems))
    if negative:
        scenarios.NEG.update(a=True, b=True, c=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    rdir = DEMO / "runs" / stamp
    rdir.mkdir(parents=True)
    results = {}
    for name in ("t1", "t2", "t3"):
        print(f"{name} ...", flush=True)
        results[name] = getattr(scenarios, name)()
    if not negative:
        print("post-freeze checks ...", flush=True)
        results["post_freeze"] = sensitivity.run()
    env = {"python": platform.python_version(), "macos": platform.mac_ver()[0]}
    (rdir / "results.json").write_text(json.dumps(results, indent=1, sort_keys=True) + "\n")
    (rdir / "environment.json").write_text(json.dumps(env, indent=1) + "\n")
    text, failed = report(results)
    kind = "NEGATIVE CONTROL" if negative else ("reportable (code frozen)" if code_frozen else "development run")
    if negative:
        scenarios.NEG.update(a=False, b=False, c=False)
        print("normal configuration, for comparison ...", flush=True)
        _, normal_failed = report({name: getattr(scenarios, name)() for name in ("t1", "t2", "t3")})
        only = [f for f in failed if f not in normal_failed]
        verdict = "as expected" if only == EXPECTED_CONTROL_FAILURES else "UNEXPECTED"
        text += (
            f"\n{len(only)} check(s) pass in the normal configuration and fail under the controls ({verdict}; "
            f"PROTOCOL-ADDENDUM-1.md expects {len(EXPECTED_CONTROL_FAILURES)}): {', '.join(only)}\n"
            f"failing in both: {', '.join(f for f in failed if f in normal_failed) or 'none'}\n"
        )
    else:
        lines, mismatches = sensitivity.report(results["post_freeze"])
        text += (
            "\nPost-freeze checks (PROTOCOL-ADDENDUM-1.md, -2.md and -3.md; outcomes known from the review's probes or an"
            " exploratory run, except addendum 2's seeds 2 and 3, which had not been run; not predictions;"
            " they do not change the exit code):\n" + "\n".join(lines) + "\n"
        )
        if mismatches:
            text += f"post-freeze expectations not met: {', '.join(mismatches)}\n"
    header = f"run {stamp}; {kind}\n\n"
    (rdir / ("negative-control.txt" if negative else "report.txt")).write_text(header + text)
    print(header + text)
    if failed:
        print(f"{len(failed)} check(s) failed: {', '.join(failed)}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
