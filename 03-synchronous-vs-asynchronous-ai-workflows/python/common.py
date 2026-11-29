"""Shared paths, configuration, and small HTTP and logging helpers. Standard library only."""

import hashlib
import json
import pathlib
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEMO = pathlib.Path(__file__).resolve().parent.parent
CONFIG = json.loads((DEMO / "data" / "config.json").read_text())
DOCUMENTS = json.loads((DEMO / "data" / "documents.json").read_text())["documents"]


def service_url(name: str) -> str:
    return f"http://{CONFIG['host']}:{CONFIG['ports'][name]}"


def canonical_hash(obj) -> str:
    """SHA-256 of canonical JSON: the same content always gives the same hash."""
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def http_json(method: str, url: str, body=None, headers=None, timeout: float = 30.0):
    """Send one request. Returns (status, headers, parsed JSON body). HTTP error statuses are returned, not raised;
    connection errors and timeouts are raised."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), _parse(resp.read())
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers), _parse(err.read())


def _parse(raw: bytes):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw.decode(errors="replace")}


class JsonLog:
    """Append-only JSON lines, one event per line, safe across threads. Times are time.monotonic(), which on one
    machine is one clock for every process."""

    def __init__(self, path: pathlib.Path | None):
        self.path = path
        self.lock = threading.Lock()

    def write(self, **event) -> None:
        if self.path is None:
            return
        event = {"t": time.monotonic(), **event}
        with self.lock, open(self.path, "a") as fh:
            fh.write(json.dumps(event, sort_keys=True) + "\n")


def read_log(path: pathlib.Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


class Server(ThreadingHTTPServer):
    """A thread per request. daemon_threads: don't wait for request threads on shutdown. A larger listen backlog
    than the default 5, because S8 opens 24 connections at once."""

    daemon_threads = True
    request_queue_size = 128


class JsonHandler(BaseHTTPRequestHandler):
    """HTTP/1.0: one request per connection, so a closed connection always means the client is gone."""

    def log_message(self, *args) -> None:  # keep stdout quiet; each service writes its own JSON log
        pass

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length)) if length else {}

    def send_json(self, status: int, body, headers=None) -> bool:
        """Write a JSON response. Returns False if the write failed. A first write to a connection the peer has
        closed can still succeed (the kernel accepts it), so True doesn't prove the client received anything."""
        data = json.dumps(body).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for key, value in (headers or {}).items():
                self.send_header(key, str(value))
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError):
            return False
