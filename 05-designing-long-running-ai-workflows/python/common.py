"""Shared configuration, paths and small HTTP helpers.

Nothing in this module runs inside a workflow. Workflows get every value they need as input,
so that it is recorded in the event history.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path

DEMO = Path(__file__).resolve().parent.parent
DATA = DEMO / "data"
TOOLS = DEMO / ".tools"
RUNS = DEMO / "runs"
RESULTS = DEMO / "results"
TEMPORAL_BIN = TOOLS / "temporal"

CONFIG = json.loads((DATA / "config.json").read_text())
CASE = json.loads((DATA / "case.json").read_text())

TASK_QUEUE = CONFIG["task_queue"]
NAMESPACE = CONFIG["namespace"]


def port_offset() -> int:
    """Tests run on the configured ports + tests_offset, so they never meet a running demo."""
    return int(os.environ.get("LRW_PORT_OFFSET", "0"))


def port(name: str) -> int:
    return CONFIG["ports"][name] + port_offset()


def temporal_address() -> str:
    return f"127.0.0.1:{port('temporal')}"


def url(service: str, path: str) -> str:
    return f"http://127.0.0.1:{port(service)}{path}"


def case_hours(hours: float) -> timedelta:
    """Case time to real time: 1 hour of case time = seconds_per_hour real seconds."""
    return timedelta(seconds=hours * CONFIG["time_scale"]["seconds_per_hour"])


class HTTPFailure(Exception):
    def __init__(self, status: int, body: dict):
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body


def http(method: str, target: str, body: dict | None = None, timeout: float = 30.0) -> dict:
    """One JSON request. Raises HTTPFailure on a 4xx/5xx reply, URLError on no reply."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(target, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as err:
        try:
            payload = json.loads(err.read() or b"{}")
        except ValueError:
            payload = {}
        raise HTTPFailure(err.code, payload) from None


def wait_until(predicate, timeout: float, interval: float = 0.05, what: str = "condition"):
    """Poll until predicate() returns a truthy value. Raises TimeoutError (a barrier miss makes a run invalid)."""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() > deadline:
            raise TimeoutError(f"barrier not reached within {timeout} s: {what}")
        time.sleep(interval)


def workflow_settings() -> dict:
    """Everything the workflows need, passed as input so it is recorded in the history."""
    sph = CONFIG["time_scale"]["seconds_per_hour"]
    return {
        "seconds_per_hour": sph,
        "waits_hours": CONFIG["waits_hours"],
        "activities": CONFIG["activities"],
    }
