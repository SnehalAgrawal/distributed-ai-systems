"""When did the 24 synchronous S8a pipelines complete on the server? Not a check: a reading of the reported runs'
logs, added after the first reported runs (PROTOCOL-ADDENDUM-2, F7) because the README and the article quote it.

    python after_freeze.py ../runs/<a> ../runs/<b> ../runs/<c>    # writes results/after-freeze.txt
"""

import json
import pathlib
import sys

from common import DEMO, read_log

if __name__ == "__main__":
    lines = ["S8a: server-side completion of the 24 synchronous pipelines, in seconds after the first request "
             "arrived (demo time; x10 for the article). The client got the proxy's 504 at about 6 s.", ""]
    for run in sys.argv[1:]:
        run_dir = pathlib.Path(run)
        events = read_log(run_dir / "S8" / "sync" / "sync_api.jsonl")
        first = min(e["t"] for e in events if e["event"] == "received")
        done = sorted(e["t"] - first for e in events if e["event"] == "completed")
        started = json.loads((run_dir / "observations.json").read_text())["environment"]["started_utc"]
        lines.append(f"{started}: {len(done)} completed; first at {done[0]:.2f} s, last at {done[-1]:.2f} s")
    text = "\n".join(lines) + "\n"
    (DEMO / "results" / "after-freeze.txt").write_text(text)
    print(text)
