"""Compare repeat runs: python compare.py ../runs/<a> ../runs/<b> ../runs/<c>

Prints whether the stable part of each report (every PASS/FAIL line and the counts that don't depend on timing)
is identical, line by line where it isn't, and the range of every measured number across the runs. Reads each
run's report.txt (write it with report.py first).
"""

import re
import sys
from pathlib import Path

NUMBER = r"-?\d+(?:\.\d+)?"


def sections(path):
    text = (Path(path) / "report.txt").read_text()
    stable = text.split("== Stable ==\n", 1)[1].split("\n\nStable digest:", 1)[0].splitlines()
    digest = " / ".join(re.findall(r"(?:^|\n)(?:Addendum (?:2 )?s|S)table digest: (\w+)", text))
    meas = text.split("== Measurements (vary between runs) ==\n", 1)[1].strip().splitlines()
    return stable, digest, meas


def main(paths):
    runs = [sections(p) for p in paths]
    print("Runs:", ", ".join(Path(p).name for p in paths))
    digests = [d for _, d, _ in runs]
    print("Stable digests:", *digests, sep="\n  ")
    if len(set(digests)) == 1:
        print("Stable output: identical in all runs")
    else:
        print("Stable output: DIFFERS")
        for i, lines in enumerate(zip(*(s for s, _, _ in runs))):
            if len(set(lines)) > 1:
                print(f"  line {i}:", *lines, sep="\n    ")
    print("\nRanges across runs (min-max of each number, in order of appearance):")
    for lines in zip(*(m for _, _, m in runs)):
        head, _, rest = lines[0].partition(":")
        numbers = [[float(x) for x in re.findall(NUMBER, line.partition(":")[2])] for line in lines]
        if len({len(n) for n in numbers}) != 1:
            print(f"  {head}: (not comparable number by number)", *lines, sep="\n    ")
            continue
        labels = re.sub(NUMBER, "{}", rest.replace("{", "{{").replace("}", "}}"))
        ranges = [f"{min(col):g}" if min(col) == max(col) else f"{min(col):g}-{max(col):g}" for col in zip(*numbers)]
        print(f"  {head}:" + labels.format(*ranges))


if __name__ == "__main__":
    main(sys.argv[1:])
