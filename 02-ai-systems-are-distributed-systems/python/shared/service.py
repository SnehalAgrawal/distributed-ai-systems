"""What every service has in common.

- An HTTP server bound to 127.0.0.1 only, one thread per request, HTTP/1.0 (one request per connection).
- JSON in and out, the caller's `X-Request-Id` and `X-Attempt` read from the headers and logged.
- Fault injection, applied to a counted number of requests per operation, set through `/admin/faults`.
- Explicit runtime settings, read and changed through `/admin/settings` (each change is logged).
- A graceful shutdown: on SIGTERM the service stops accepting connections (new callers get "connection
  refused"), lets the requests already in flight finish, closes its files and exits 0.

A subclass lists its routes and implements them. A route returns (status, body) or (status, body, headers), or
RESET to close the connection without replying.
"""

import argparse
import json
import os
import re
import select
import signal
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from shared.config import base_urls, load_config
from shared.log import JsonLog

RESET = object()  # a route's way of saying: close the connection, send nothing

GENERIC_MODES = {"error", "delay", "drip", "drip_all"}  # applied by the base, not by the route
FAULT_MODES = {
    "error": "reply with `status` before doing any work",
    "delay": "wait `seconds`, then handle the request normally",
    "drip": "handle normally, then send the reply body one byte every `seconds`",
    "drip_all": "handle normally, then send the whole reply (status line, headers, body) one byte every `seconds`",
    "slow": "(model) generation takes `seconds`",
    "commit_then_reset": "(payments) commit, then close the connection without replying",
    "commit_then_delay": "(payments) commit, then wait `seconds` before replying",
}


class HttpError(Exception):
    def __init__(self, status, error, **detail):
        super().__init__(error)
        self.status, self.error, self.detail = status, error, detail


@dataclass
class Request:
    method: str
    path: str
    params: dict
    query: dict
    body: dict
    headers: object  # http.client.HTTPMessage: .get() ignores case
    request_id: str
    attempt: int
    fault: dict | None
    handler: BaseHTTPRequestHandler
    log_extra: dict = field(default_factory=dict)  # fields the route adds to the "served" log line

    def client_gone(self):
        return peer_closed(self.handler.connection)


def peer_closed(sock):
    """True if the caller has closed its end: the socket is readable and a peek returns no bytes."""
    try:
        readable, _, _ = select.select([sock], [], [], 0)
        return bool(readable) and sock.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True


class Faults:
    """Rules like {"op": "refund", "mode": "commit_then_reset", "times": 1}. Each request takes at most one."""

    def __init__(self):
        self._rules = []
        self._lock = threading.Lock()

    def add(self, rule):
        if rule.get("mode") not in FAULT_MODES or not rule.get("op"):
            raise HttpError(400, "invalid_fault", modes=sorted(FAULT_MODES))
        rule = {
            "op": rule["op"],
            "mode": rule["mode"],
            "times": rule.get("times"),
            "seconds": rule.get("seconds"),
            "status": rule.get("status", 503),
            "applied": 0,
        }
        with self._lock:
            self._rules.append(rule)
        return rule

    def take(self, op):
        with self._lock:
            for rule in self._rules:
                if rule["op"] in (op, "*") and (rule["times"] is None or rule["applied"] < rule["times"]):
                    rule["applied"] += 1
                    return dict(rule)
        return None

    def clear(self):
        with self._lock:
            self._rules.clear()

    def snapshot(self):
        with self._lock:
            return [dict(r) for r in self._rules]


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def process_request(self, request, client_address):
        self.service._enter()  # counted before the thread starts, so a shutdown can't miss it
        try:
            super().process_request(request, client_address)
        except Exception:
            self.service._leave()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.service._leave()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "demo"

    def log_message(self, *args):  # the service writes its own JSON log
        pass

    def do_GET(self):
        self.server.service._dispatch(self, "GET")

    def do_POST(self):
        self.server.service._dispatch(self, "POST")

    def do_PUT(self):
        self.server.service._dispatch(self, "PUT")

    def do_DELETE(self):
        self.server.service._dispatch(self, "DELETE")

    def finish(self):
        try:
            super().finish()
        except OSError:  # the caller went away, or a route reset the connection
            pass


class Service:
    name = "service"
    settings_types = {}  # setting name -> type accepted by /admin/settings

    def __init__(self, config, data_dir, log_path=None, echo=False, urls=None):
        self.config = config
        self.urls = urls or {}  # base URL of every other service, passed in explicitly
        self.data_dir = str(data_dir)
        os.makedirs(self.data_dir, exist_ok=True)
        self.log = JsonLog(self.name, log_path, echo)
        self.faults = Faults()
        self.settings = {}
        self.in_flight = 0
        self._flight_lock = threading.Lock()
        self._server = None
        self._thread = None
        self._routes = [(m, re.compile(f"^{p}$"), op, fn) for m, p, op, fn in self.routes()]

    # --- for subclasses ---------------------------------------------------------------------------------------
    def routes(self):
        """[(method, path regex with named groups, op name, function(request, **groups))]"""
        return []

    def stats(self):
        return {}

    def close(self):
        pass

    # --- lifecycle --------------------------------------------------------------------------------------------
    def start(self, port):
        """Bind 127.0.0.1:port (0 = any free port) and serve in a background thread. Returns the port."""
        self._server = _Server(("127.0.0.1", port), _Handler)
        self._server.service = self
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, name=f"{self.name}-accept", daemon=True
        )
        self._thread.start()
        port = self._server.server_address[1]
        self.log(
            "service.started",
            port=port,
            pid=os.getpid(),
            python=sys.version.split()[0],
            settings=self.settings,
            config=self.config.get(self.name),
        )
        return port

    def stop(self, drain_timeout_s=None):
        """Stop accepting, let in-flight requests finish (up to the drain timeout), close. True if fully drained."""
        drain = self.config["service"]["drain_timeout_s"] if drain_timeout_s is None else drain_timeout_s
        self.log("service.stopping", in_flight=self.in_flight)
        self._server.shutdown()  # the accept loop ends
        self._server.server_close()  # the listening socket closes: new connections are refused from here on
        end = time.monotonic() + drain
        while self.in_flight > 0 and time.monotonic() < end:
            time.sleep(0.01)
        left = self.in_flight
        self.close()
        self.log("service.stopped", drained=left == 0, in_flight_left=left)
        self.log.close()
        return left == 0

    def _enter(self):
        with self._flight_lock:
            self.in_flight += 1

    def _leave(self):
        with self._flight_lock:
            self.in_flight -= 1

    # --- request handling -------------------------------------------------------------------------------------
    def _dispatch(self, handler, method):
        t0 = time.monotonic()
        url = urlsplit(handler.path)
        path = url.path
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        request_id = handler.headers.get("X-Request-Id") or "-"
        try:
            attempt = int(handler.headers.get("X-Attempt") or 1)
        except ValueError:
            attempt = 1
        op, status, client_gone, req = None, None, None, None
        try:
            length = int(handler.headers.get("Content-Length") or 0)
            raw = handler.rfile.read(length) if length else b""
            try:
                body = json.loads(raw) if raw else {}
            except ValueError:
                raise HttpError(400, "invalid_json") from None
            if not isinstance(body, dict):
                raise HttpError(400, "invalid_json")
            if path == "/health" or path.startswith("/admin/"):
                status, payload, headers = self._admin(handler, method, path, body)
                self._send(handler, status, payload, headers)
                if path != "/health":
                    self.log("admin", op=f"{method} {path}", status=status)
                return
            fn, params = None, {}
            for m, pattern, route_op, route_fn in self._routes:
                match = pattern.match(path)
                if match and m == method:
                    fn, params, op = route_fn, match.groupdict(), route_op
                    break
            if fn is None:
                raise HttpError(404, "not_found")
            fault = self.faults.take(op)
            if fault:
                self.log(
                    "fault.applied",
                    request_id=request_id,
                    op=op,
                    mode=fault["mode"],
                    seconds=fault["seconds"],
                    status=fault["status"] if fault["mode"] == "error" else None,
                )
            if fault and fault["mode"] == "error":
                status = fault["status"]
                self._send(handler, status, {"error": "injected_fault", "service": self.name}, {})
                return
            if fault and fault["mode"] == "delay":
                time.sleep(fault["seconds"])
            req = Request(
                method,
                path,
                params,
                query,
                body,
                handler.headers,
                request_id,
                attempt,
                fault if fault and fault["mode"] not in GENERIC_MODES else None,
                handler,
            )
            result = fn(req, **params)
            if result is RESET:
                status = "reset"
                handler.close_connection = True
                try:
                    handler.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return
            status, payload = result[0], result[1]
            headers = result[2] if len(result) > 2 else {}
            client_gone = req.client_gone()
            drip = fault["seconds"] if fault and fault["mode"] in ("drip", "drip_all") else None
            whole = bool(fault and fault["mode"] == "drip_all")
            if not self._send(handler, status, payload, headers, drip, whole):
                client_gone = True
        except HttpError as e:
            status = e.status
            self._send(handler, e.status, {"error": e.error, **e.detail}, {})
        except Exception as e:  # a bug: log it, answer 500, keep serving
            status = 500
            # the exception's type only: its message could carry request text (PROTOCOL-ADDENDUM-1, A5)
            self.log("error", request_id=request_id, op=op, error=type(e).__name__)
            self._send(handler, 500, {"error": "internal_error"}, {})
        finally:
            if op is not None:
                fields = {
                    "request_id": request_id,
                    "op": op,
                    "attempt": attempt,
                    "status": status,
                    "duration_ms": round((time.monotonic() - t0) * 1000, 1),
                    "client_gone": client_gone,
                }
                extra = req.log_extra if req else {}
                fields.update({k if k not in fields else f"route_{k}": v for k, v in extra.items()})
                self.log("served", **fields)

    def _send(self, handler, status, payload, headers, drip=None, whole=False):
        data = json.dumps(payload).encode()
        if whole:  # fault mode drip_all: even the status line and headers arrive one byte at a time
            head = [
                f"HTTP/1.0 {status} {HTTPStatus(status).phrase}",
                "Content-Type: application/json",
                f"Content-Length: {len(data)}",
                *(f"{k}: {v}" for k, v in headers.items()),
            ]
            raw = ("\r\n".join(head) + "\r\n\r\n").encode() + data
            try:
                for i in range(len(raw)):
                    handler.wfile.write(raw[i : i + 1])
                    time.sleep(drip)
                return True
            except OSError:
                return False
        try:
            handler.send_response(status)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(data)))
            for k, v in headers.items():
                handler.send_header(k, str(v))
            handler.end_headers()
            if drip is None:
                handler.wfile.write(data)
            else:  # fault mode drip: the reply arrives one byte at a time
                for i in range(len(data)):
                    handler.wfile.write(data[i : i + 1])
                    time.sleep(drip)
            return True
        except OSError:
            return False

    def _admin(self, handler, method, path, body):
        if handler.client_address[0] != "127.0.0.1":
            return 403, {"error": "loopback_only"}, {}
        if path == "/health" and method == "GET":
            return 200, {"service": self.name, "status": "ok", "pid": os.getpid()}, {}
        if path == "/admin/faults":
            if method == "POST":
                rule = self.faults.add(body)
                self.log("faults.changed", rule=rule)
                return 200, {"faults": self.faults.snapshot()}, {}
            if method == "DELETE":
                self.faults.clear()
                self.log("faults.changed", cleared=True)
            return 200, {"faults": self.faults.snapshot()}, {}
        if path == "/admin/settings":
            if method == "POST":
                for key, value in body.items():
                    expected = self.settings_types.get(key)
                    if expected is None or not isinstance(value, expected):
                        raise HttpError(400, "invalid_setting", setting=key, allowed=sorted(self.settings_types))
                self.settings.update(body)
                self.on_settings_changed(body)
                self.log("settings.changed", settings=body)
            return 200, {"settings": self.settings}, {}
        if path == "/admin/stats" and method == "GET":
            return 200, {"in_flight": self.in_flight, **self.stats()}, {}
        raise HttpError(404, "not_found")

    def on_settings_changed(self, changed):
        pass


def main(service_class):
    """Run one service as its own process: python -m <service>.server --profile experiments --data-dir ... --log ..."""
    ap = argparse.ArgumentParser(description=f"Run the {service_class.name} service on 127.0.0.1.")
    ap.add_argument("--profile", default="live", help="port profile in data/config.json: live, experiments, tests")
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--log", help="JSON Lines log file (default: stderr only)")
    ap.add_argument("--config", help="configuration file (default: data/config.json)")
    args = ap.parse_args()
    config = load_config(args.config)
    service = service_class(config, args.data_dir, args.log, echo=not args.log, urls=base_urls(config, args.profile))
    service.start(config["ports"][args.profile][service_class.name])
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    while not stop.wait(0.1):
        pass
    sys.exit(0 if service.stop() else 1)
