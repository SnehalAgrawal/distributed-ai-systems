"""Starts actors and stand-ins, releases gates in a fixed order, and reads the stores afterwards."""

import json
import queue
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

from common import PHONE
from store import TABLE_STORE

PY = Path(__file__).resolve().parent
TIMEOUT = 30


class Problem(RuntimeError):
    """A run-validity failure: an actor or service didn't behave as the scenario expects."""


def _pump(stream, sink):
    for line in stream:
        sink(line)
    sink(None)


class Actor:
    def __init__(self, sdir, op, name, **args):
        self.name = name
        self.p = subprocess.Popen(
            [sys.executable, str(PY / "actor.py"), str(sdir), op, json.dumps({"name": name, **args})],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=PY,
        )
        self.q = queue.Queue()
        self.err = []
        self.chunks = []
        self.out_thread = threading.Thread(target=_pump, args=(self.p.stdout, self.q.put), daemon=True)
        self.out_thread.start()
        self.err_thread = threading.Thread(
            target=_pump, args=(self.p.stderr, lambda x: x and self.err.append(x)), daemon=True
        )
        self.err_thread.start()

    def _next(self):
        while True:
            try:
                line = self.q.get(timeout=TIMEOUT)
            except queue.Empty:
                raise Problem(f"{self.name}: no output within {TIMEOUT} s") from None
            if line is None:
                self.p.wait()
                self.err_thread.join(5)
                raise Problem(f"{self.name} exited ({self.p.returncode}): {''.join(self.err)[-800:]}")
            msg = json.loads(line)
            if msg["event"] == "chunk":
                self.chunks.append(msg["text"])
                continue
            return msg

    def _close(self):
        self.out_thread.join(5)
        self.err_thread.join(5)
        for stream in (self.p.stdin, self.p.stdout, self.p.stderr):
            if not stream.closed:
                stream.close()

    def wait_at(self, point):
        msg = self._next()
        if msg != {"event": "at", "point": point}:
            raise Problem(f"{self.name}: expected gate {point}, got {msg}")
        return self

    def go(self):
        self.p.stdin.write("go\n")
        self.p.stdin.flush()
        return self

    def send(self, cmd):
        self.p.stdin.write(json.dumps(cmd) + "\n")
        self.p.stdin.flush()
        return self._next()

    def done(self):
        msg = self._next()
        if msg["event"] != "done":
            raise Problem(f"{self.name}: expected done, got {msg}")
        self.p.stdin.close()
        rc = self.p.wait(TIMEOUT)
        self._close()
        if rc != 0 or self.err:
            raise Problem(f"{self.name}: exit {rc}, stderr {''.join(self.err)[-800:]}")
        return msg["result"]

    def kill(self):
        self.p.send_signal(signal.SIGKILL)
        rc = self.p.wait(TIMEOUT)
        self._close()
        if rc != -signal.SIGKILL:
            raise Problem(f"{self.name}: expected SIGKILL exit, got {rc}")
        return rc


def run(sdir, op, name, **args):
    return Actor(sdir, op, name, **args).done()


class Service:
    def __init__(self, script, sdir, port, *flags):
        self.name = script
        self.p = subprocess.Popen(
            [sys.executable, str(PY / script), str(sdir), str(port), *flags],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=PY,
        )
        line = self.p.stdout.readline().strip()
        if line != "ready":
            raise Problem(f"{script} did not start: {line!r} {self.p.stderr.read()[-800:]}")

    def stop(self):
        self.p.terminate()
        self.p.wait(TIMEOUT)
        err = self.p.stderr.read()
        self.p.stdout.close()
        self.p.stderr.close()
        if err.strip():
            raise Problem(f"{self.name} stderr: {err[-800:]}")


def port_free(port):
    """True unless something is listening. SO_REUSEADDR as the servers use it, so TIME_WAIT doesn't count."""
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def query(path, sql, args=()):
    db = sqlite3.connect(path)
    try:
        return db.execute(sql, args).fetchall()
    finally:
        db.close()


def raw_bytes_in(sdir):
    """Database files whose raw bytes contain the number (read without SQLite; addendum A2)."""
    needle = PHONE.encode()
    names = []
    for f in sorted(Path(sdir).iterdir()):
        if f.name.endswith((".db", ".db-wal")) and needle in f.read_bytes():
            names.append(f.name)
    return names


def holders(sdir):
    """Stores whose logical contents hold the number: every table, text file and log (PROTOCOL.md, E8)."""
    sdir = Path(sdir)
    found = set()
    for f in sorted(sdir.rglob("*")):
        if not f.is_file() or f.name.endswith(("-wal", "-shm")):
            continue
        if f.suffix == ".db":
            db = sqlite3.connect(f)
            tables = [
                t
                for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
                if t != "sqlite_sequence"
            ]
            for t in tables:
                if any(PHONE in str(v) for row in db.execute(f"SELECT * FROM {t}") for v in row):
                    found.add(TABLE_STORE.get(t, t) if f.name == "store.db" else f.stem)
            db.close()
        elif PHONE in f.read_text(errors="replace"):
            found.add("logs" if f.parent.name == "logs" else f.stem)
    return sorted(found)


def secure_delete_setting():
    db = sqlite3.connect(":memory:")
    try:
        return db.execute("PRAGMA secure_delete").fetchone()[0]
    finally:
        db.close()
