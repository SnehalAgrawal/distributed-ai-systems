"""Process control and history helpers for the harness and the tests.

Every process is a real OS process: the Temporal dev server, the stand-ins, the approval API and
each worker. Workers are killed with SIGKILL, so nothing in them gets a chance to clean up.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from temporalio.api.enums.v1 import EventType
from temporalio.client import Client, WorkflowHistory

from common import NAMESPACE, TEMPORAL_BIN, http, port, temporal_address, url, wait_until

PY = sys.executable
HERE = Path(__file__).resolve().parent


def _spawn(name: str, cmd: list[str], directory: Path, env: dict | None = None) -> subprocess.Popen:
    directory.mkdir(parents=True, exist_ok=True)
    out = open(directory / f"{name}.out", "ab")  # noqa: SIM115 (closed with the process)
    err = open(directory / f"{name}.err", "ab")  # noqa: SIM115
    proc = subprocess.Popen(
        cmd, cwd=HERE, stdout=out, stderr=err, env={**os.environ, **(env or {})}, start_new_session=True
    )
    proc.lrw_name = name  # type: ignore[attr-defined]
    return proc


class Cluster:
    """One scenario's processes: a fresh dev server (its own db file), stand-ins, approvals, workers."""

    def __init__(self, directory: Path):
        self.dir = directory
        self.procs: list[subprocess.Popen] = []
        self.workers: dict[str, subprocess.Popen] = {}
        self.client: Client | None = None
        self.events: list[dict] = []  # harness actions with wall-clock times

    def note(self, what: str, **fields) -> None:
        self.events.append({"t": time.time(), "what": what, **fields})

    async def start(self, worker_env: dict | None = None) -> Client:
        self.dir.mkdir(parents=True, exist_ok=True)
        p = port("temporal")
        self.procs.append(
            _spawn(
                "temporal",
                [
                    str(TEMPORAL_BIN),
                    "server",
                    "start-dev",
                    "--headless",
                    "--ip",
                    "127.0.0.1",
                    "--port",
                    str(p),
                    "--http-port",
                    str(p + 1),
                    "--metrics-port",
                    str(p + 2),
                    "--db-filename",
                    str(self.dir / "temporal.db"),
                    "--namespace",
                    NAMESPACE,
                ],
                self.dir,
            )
        )
        self.procs.append(_spawn("standins", [PY, "standins.py", "--dir", str(self.dir)], self.dir))
        for service in ("model", "billing", "comms"):
            wait_until(lambda s=service: self._healthy(s), 30, what=f"{service} up")
        deadline = time.monotonic() + 60
        while True:
            try:
                self.client = await Client.connect(temporal_address(), namespace=NAMESPACE)
                await self.client.count_workflows()
                break
            except Exception:
                if time.monotonic() > deadline:
                    raise TimeoutError("temporal dev server did not start") from None
                await asyncio.sleep(0.2)
        self.procs.append(_spawn("approvals", [PY, "approvals.py", "--dir", str(self.dir)], self.dir))
        wait_until(lambda: self._healthy("approvals"), 30, what="approvals up")
        self.note("cluster started")
        return self.client

    @staticmethod
    def _healthy(service: str) -> bool:
        try:
            http("GET", url(service, "/health"), timeout=1)
            return True
        except Exception:
            return False

    def start_worker(self, identity: str, env: dict | None = None, **options: str) -> subprocess.Popen:
        cmd = [PY, "worker.py", "--identity", identity]
        for key, value in options.items():
            cmd += [f"--{key.replace('_', '-')}", value]
        proc = _spawn(f"worker-{identity}", cmd, self.dir, env)
        wait_until(
            lambda: b"ready" in (self.dir / f"worker-{identity}.out").read_bytes(), 30, what=f"worker {identity} ready"
        )
        self.workers[identity] = proc
        self.note("worker started", identity=identity, options=options)
        return proc

    def kill_worker(self, identity: str) -> float:
        proc = self.workers[identity]
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        t = time.time()
        self.note("worker killed", identity=identity, exit_code=proc.returncode)
        return t

    def stop_worker(self, identity: str) -> None:
        proc = self.workers[identity]
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()

    async def close(self) -> None:
        for identity in list(self.workers):
            self.stop_worker(identity)
        for proc in reversed(self.procs):
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
        (self.dir / "harness-events.json").write_text(json.dumps(self.events, indent=1))

    # stand-in state
    @staticmethod
    def state(service: str) -> dict:
        return http("GET", url(service, "/admin/state"))

    @staticmethod
    def configure(service: str, body: dict) -> None:
        http("POST", url(service, "/admin/config"), body)

    @staticmethod
    def release(service: str) -> None:
        http("POST", url(service, "/admin/release"), {})

    @staticmethod
    def messages(kind: str | None = None) -> list[dict]:
        rows = Cluster.state("comms")["messages"]
        return [m for m in rows if kind is None or m["kind"] == kind]


# history helpers


def event_name(event) -> str:
    raw = EventType.Name(event.event_type).removeprefix("EVENT_TYPE_")
    return "".join(part.capitalize() for part in raw.split("_"))


def _payload(payloads) -> object:
    try:
        return json.loads(payloads.payloads[0].data)
    except Exception:
        return None


def describe(event) -> str:
    """Event type, plus the activity and message kind for scheduled activities."""
    name = event_name(event)
    if name == "ActivityTaskScheduled":
        attrs = event.activity_task_scheduled_event_attributes
        label = f"{name}:{attrs.activity_type.name}"
        args = _payload(attrs.input)
        if isinstance(args, dict) and "kind" in args:
            label += f":{args['kind']}"
        return label
    if name == "WorkflowExecutionSignaled":
        return f"{name}:{event.workflow_execution_signaled_event_attributes.signal_name}"
    return name


def stable_sequence(history: WorkflowHistory) -> list[str]:
    """Event types without workflow-task events, whose number depends on timing and worker caches."""
    return [describe(e) for e in history.events if not event_name(e).startswith("WorkflowTask")]


def names(history: WorkflowHistory) -> list[str]:
    return [describe(e) for e in history.events]


async def history(client: Client, workflow_id: str) -> WorkflowHistory:
    return await client.get_workflow_handle(workflow_id).fetch_history()


async def wait_history(client: Client, workflow_id: str, predicate, timeout: float = 60, what: str = "event"):
    """Barrier on an observed history: poll until predicate(list of described events) is true."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            h = await history(client, workflow_id)
            found = predicate(names(h))
            if found:
                return h
        except Exception as err:  # the workflow may not exist yet
            if "not found" not in str(err).lower():
                raise
        if time.monotonic() > deadline:
            raise TimeoutError(f"barrier not reached within {timeout} s: {what}")
        await asyncio.sleep(0.1)


def count(seq: list[str], label: str) -> int:
    return sum(1 for s in seq if s == label or s.startswith(label + ":"))


def save_history(directory: Path, name: str, h: WorkflowHistory) -> None:
    (directory / f"history-{name}.json").write_text(h.to_json())


def workflow_task_failures(h: WorkflowHistory) -> list[str]:
    out = []
    for e in h.events:
        if event_name(e) == "WorkflowTaskFailed":
            attrs = e.workflow_task_failed_event_attributes
            out.append(f"{attrs.failure.message[:300]}")
    return out
