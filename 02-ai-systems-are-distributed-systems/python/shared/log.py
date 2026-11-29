"""Structured logs: one JSON object per line, one file per service.

Every line carries the wall-clock time twice (`t`, seconds since the epoch, for merging logs; `ts`, for people),
the service, the event and, where there is one, the request id. Callers pass only what is safe to keep: lengths,
ids, versions, outcomes. Question, answer and prompt text are never passed in, so they can't be written out.
"""

import json
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path


class JsonLog:
    def __init__(self, service, path=None, echo=False):
        self.service = service
        self.path = path
        self.echo = echo
        self._lock = threading.Lock()
        self._file = open(path, "a", encoding="utf-8") if path else None  # closed in close()

    def __call__(self, event, **fields):
        now = time.time()
        record = {
            "t": round(now, 6),
            "ts": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="milliseconds"),
            "service": self.service,
            "event": event,
        }
        record.update({k: v for k, v in fields.items() if v is not None})
        line = json.dumps(record, separators=(",", ":"))
        with self._lock:
            if self._file:
                self._file.write(line + "\n")
                self._file.flush()
            if self.echo:
                print(line, file=sys.stderr, flush=True)

    def close(self):
        with self._lock:
            if self._file:
                self._file.close()
                self._file = None


def read_logs(log_dir):
    """Every line of every *.jsonl file in a directory, sorted by time."""
    records = []
    for path in sorted(Path(log_dir).glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
    return sorted(records, key=lambda r: r["t"])
