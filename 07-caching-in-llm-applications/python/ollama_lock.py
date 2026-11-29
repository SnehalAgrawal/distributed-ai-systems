"""The shared Ollama lock and isolation checks used on the author's machine (other sessions share the server).

- The lock is a directory, `${TMPDIR:-/tmp}/snehalagrawal-ollama.lock`, created atomically with mkdir and held for
  the whole run, with an owner.json inside. If it exists, wait; never take it over.
- Before taking it: 60 s with no other client connected to port 11434 and no change to the server log.
- After the run: the server-log lines written during the run are counted, so another client's requests (even to
  the same model) would show up as extra lines.

On a machine with no other Ollama users, `python run.py --no-lock` skips the lock; the isolation counts are still
recorded.
"""

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

from common import CONFIG

C6 = CONFIG["c6"]
LOCK = Path(os.environ.get("TMPDIR", tempfile.gettempdir())) / C6["lock"]["dir"]
SERVER_LOG = Path(C6["lock"]["server_log"]).expanduser()


def clients():
    """Established TCP connections to port 11434 from processes other than the Ollama server itself."""
    out = subprocess.run(["lsof", "-nP", "-iTCP:11434", "-sTCP:ESTABLISHED"], capture_output=True, text=True).stdout
    rows = [line.split() for line in out.splitlines()[1:]]
    return [r for r in rows if r and r[0].lower() != "ollama"]


def log_size():
    return SERVER_LOG.stat().st_size if SERVER_LOG.exists() else 0


def log_lines_since(offset):
    if not SERVER_LOG.exists():
        return []
    with SERVER_LOG.open("rb") as f:
        f.seek(offset)
        return f.read().decode("utf-8", "replace").splitlines()


def wait_quiet(quiet_s, timeout_s=1800):
    """Wait until quiet_s seconds pass with no other client and no server-log change."""
    started = time.time()
    last_change, size = time.time(), log_size()
    while time.time() - started < timeout_s:
        if clients() or log_size() != size:
            last_change, size = time.time(), log_size()
        elif time.time() - last_change >= quiet_s:
            return round(time.time() - started, 1)
        time.sleep(2)
    raise SystemExit("Ollama never went quiet; not running C6")


def acquire(purpose, timeout_s=3600):
    started = time.time()
    while True:
        try:
            LOCK.mkdir()
            break
        except FileExistsError:
            if time.time() - started > timeout_s:
                raise SystemExit(f"lock {LOCK} still held; not running C6") from None
            time.sleep(5)
    (LOCK / "owner.json").write_text(
        json.dumps(
            {
                "owner": "distributed-ai-systems/07 (#49)",
                "purpose": purpose,
                "pid": os.getpid(),
                "since": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            }
        )
    )
    return round(time.time() - started, 1)


def release():
    owner = LOCK / "owner.json"
    if owner.exists() and json.loads(owner.read_text()).get("pid") == os.getpid():
        owner.unlink()
        LOCK.rmdir()
