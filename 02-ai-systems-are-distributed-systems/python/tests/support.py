"""Test helpers: the services started in this process (threads, ports picked by the OS), in a temporary directory."""

import shutil
import socket
import tempfile
from pathlib import Path

from app.server import AppService
from model.server import ModelService
from payments.server import PaymentsService
from retrieval.server import RetrievalService
from shared.calls import call
from shared.config import load_config

CLASSES = {"retrieval": RetrievalService, "model": ModelService, "payments": PaymentsService, "app": AppService}


class Stack:
    """Start some or all services in threads. Use as a context manager; everything is removed afterwards."""

    def __init__(self, names=("retrieval", "model", "payments", "app"), config=None):
        self.names = names
        self.config = config or load_config()
        self.dir = Path(tempfile.mkdtemp(prefix="demo02-test-"))
        self.services, self.urls = {}, {}

    def __enter__(self):
        for name in ("retrieval", "model", "payments", "app"):
            if name in self.names:
                svc = CLASSES[name](self.config, self.dir / name, self.dir / f"{name}.jsonl", urls=dict(self.urls))
                self.urls[name] = f"http://127.0.0.1:{svc.start(0)}"
                self.services[name] = svc
        return self

    def __exit__(self, *exc):
        for name in reversed(list(self.services)):
            self.services[name].stop(drain_timeout_s=5)
        shutil.rmtree(self.dir, ignore_errors=True)

    def request(self, name, method, path, body=None, timeout=5.0, **kw):
        return call(self.urls[name], method, path, body, timeout=timeout, **kw)

    def log_text(self):
        return "".join(p.read_text() for p in self.dir.glob("*.jsonl"))


def unused_port():
    """A port nothing listens on: bind, read the number, close."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
