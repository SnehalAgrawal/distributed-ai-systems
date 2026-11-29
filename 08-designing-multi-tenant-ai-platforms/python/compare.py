"""Compare reported runs: results.json must be byte-identical.

python compare.py runs/<stamp1> runs/<stamp2> runs/<stamp3>
"""

import hashlib
import sys
from pathlib import Path


def main():
    digests = [hashlib.sha256((Path(p) / "results.json").read_bytes()).hexdigest() for p in sys.argv[1:]]
    same = len(set(digests)) == 1
    print(
        f"{'PASS' if same else 'FAIL'}  results.json identical across {len(digests)} runs: {digests[0][:16]}"
        + ("" if same else " " + str(digests))
    )
    sys.exit(0 if same else 1)


if __name__ == "__main__":
    main()
