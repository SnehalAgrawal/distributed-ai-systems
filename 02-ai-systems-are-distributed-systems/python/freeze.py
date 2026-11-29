"""Write results/freeze.json: the SHA-256 of the code, before the first reported run.

    python freeze.py ["note"]

The inputs (PROTOCOL.md, PROTOCOL-ADDENDUM-1.md and data/) are frozen separately, in results/freeze-inputs.json.
The first input freeze, taken before any code existed, is results/freeze-inputs-v1.json. run.py checks the current
input and code manifests on every run.
"""

import json
import sys
from datetime import datetime, timezone

from run import CODE, sha256
from shared.config import DEMO

if __name__ == "__main__":
    out = {
        "frozen_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "note": (
            sys.argv[1]
            if len(sys.argv) > 1
            else "Code frozen before the first reported run. run.py compares these hashes on every run."
        ),
        "files": {f: sha256(f) for f in CODE},
    }
    (DEMO / "results" / "freeze.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))
