"""Start and stop the four services, each as its own OS process.

    python services.py up              start all four on ports 8440-8443 (logs and data in runs/live/)
    python services.py status          which are running, and their pids
    python services.py stop model      stop one (SIGTERM: it drains in-flight requests, then exits)
    python services.py start model     start it again (same data directory)
    python services.py down            stop all four (the app first)

The experiments use the Cluster class below on ports 8450-8453, with a fresh directory per experiment.
"""

import json
import os
import signal
import subprocess
import sys
import time

from shared.calls import call
from shared.config import DEMO, PYTHON_DIR, SERVICES, base_urls, load_config


class Cluster:
    """Four service processes for one experiment: data in <run_dir>/data, logs in <run_dir>/logs."""

    def __init__(self, run_dir, config, profile="experiments"):
        self.run_dir = run_dir
        self.config = config
        self.profile = profile
        self.urls = base_urls(config, profile)
        self.procs = {}
        self.exits = []  # [(service, exit status)] for every stop, in order
        os.makedirs(os.path.join(run_dir, "data"), exist_ok=True)
        os.makedirs(os.path.join(run_dir, "logs"), exist_ok=True)

    def start(self, name):
        log_path = os.path.join(self.run_dir, "logs", f"{name}.jsonl")
        stderr = open(os.path.join(self.run_dir, "logs", f"{name}.stderr"), "a")  # the child keeps its own copy
        self.procs[name] = subprocess.Popen(
            [
                sys.executable,
                "-m",
                f"{name}.server",
                "--profile",
                self.profile,
                "--data-dir",
                os.path.join(self.run_dir, "data", name),
                "--log",
                log_path,
            ],
            cwd=PYTHON_DIR,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
        )
        stderr.close()
        wait_healthy(self.urls[name], self.config["service"]["startup_timeout_s"], self.procs[name])

    def stop(self, name):
        proc = self.procs.pop(name)
        proc.send_signal(signal.SIGTERM)
        code = proc.wait(timeout=self.config["service"]["drain_timeout_s"] + 5)
        self.exits.append((name, code))
        return code

    def __enter__(self):
        for name in SERVICES:
            self.start(name)
        return self

    def __exit__(self, *exc):
        for name in reversed(SERVICES):
            if name in self.procs:
                self.stop(name)

    # --- talking to the services ------------------------------------------------------------------------------
    def request(self, name, method, path, body=None, timeout=10.0, **kw):
        return call(self.urls[name], method, path, body, timeout=timeout, **kw)

    def fault(self, name, rule):
        r = self.request(name, "POST", "/admin/faults", rule)
        assert r.ok, f"fault not set on {name}: {r}"

    def settings(self, name, values):
        r = self.request(name, "POST", "/admin/settings", values)
        assert r.ok, f"settings not changed on {name}: {r}"

    def stats(self, name):
        return self.request(name, "GET", "/admin/stats").body


def wait_healthy(url, timeout_s, proc=None):
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"{url}: the process exited with status {proc.returncode} during startup")
        if call(url, "GET", "/health", timeout=0.5).ok:
            return
        time.sleep(0.02)
    raise RuntimeError(f"{url}: not healthy after {timeout_s} s")


# --- the reader's command line ---------------------------------------------------------------------------------
LIVE = DEMO / "runs" / "live"
PIDS = LIVE / "pids.json"


def _pids():
    return json.loads(PIDS.read_text()) if PIDS.exists() else {}


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _start_live(name, config):
    (LIVE / "logs").mkdir(parents=True, exist_ok=True)
    stderr = open(LIVE / "logs" / f"{name}.stderr", "a")  # the child keeps its own copy
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            f"{name}.server",
            "--profile",
            "live",
            "--data-dir",
            str(LIVE / "data" / name),
            "--log",
            str(LIVE / "logs" / f"{name}.jsonl"),
        ],
        cwd=PYTHON_DIR,
        stdout=subprocess.DEVNULL,
        stderr=stderr,
        start_new_session=True,
    )
    stderr.close()
    wait_healthy(base_urls(config, "live")[name], config["service"]["startup_timeout_s"], proc)
    pids = _pids()
    pids[name] = proc.pid
    PIDS.write_text(json.dumps(pids))
    print(f"{name:10} started, pid {proc.pid}, {base_urls(config, 'live')[name]}")


def _stop_live(name, config):
    pid = _pids().get(name)
    if not pid or not _alive(pid):
        print(f"{name:10} not running")
        return
    os.kill(pid, signal.SIGTERM)
    end = time.monotonic() + config["service"]["drain_timeout_s"] + 5
    while _alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    print(f"{name:10} {'stopped' if not _alive(pid) else 'still running after the drain timeout'} (pid {pid})")
    pids = _pids()
    pids.pop(name, None)
    PIDS.write_text(json.dumps(pids))


def cli(argv):
    config = load_config()
    usage = "usage: python services.py up | down | status | stop <service> | start <service>"
    if not argv or argv[0] not in ("up", "down", "status", "stop", "start"):
        sys.exit(usage)
    cmd, names = argv[0], argv[1:]
    if cmd in ("stop", "start") and (len(names) != 1 or names[0] not in SERVICES):
        sys.exit(f"{usage}\nservices: {', '.join(SERVICES)}")
    if cmd == "up":
        for name in SERVICES:
            pid = _pids().get(name)
            if pid and _alive(pid):
                print(f"{name:10} already running, pid {pid}")
            else:
                _start_live(name, config)
        print(f"Logs: {LIVE / 'logs'}   (python timeline.py {LIVE / 'logs'} <request id>)")
    elif cmd == "down":
        for name in reversed(SERVICES):
            _stop_live(name, config)
    elif cmd == "status":
        for name in SERVICES:
            pid = _pids().get(name)
            up = pid and _alive(pid)
            healthy = up and call(base_urls(config, "live")[name], "GET", "/health", timeout=0.5).ok
            print(
                f"{name:10} {'running' if up else 'stopped':8} {'healthy' if healthy else '':8} "
                f"{base_urls(config, 'live')[name]}" + (f"  pid {pid}" if up else "")
            )
    elif cmd == "stop":
        _stop_live(names[0], config)
    elif cmd == "start":
        pid = _pids().get(names[0])
        if pid and _alive(pid):
            print(f"{names[0]:10} already running, pid {pid}")
        else:
            _start_live(names[0], config)


if __name__ == "__main__":
    cli(sys.argv[1:])
