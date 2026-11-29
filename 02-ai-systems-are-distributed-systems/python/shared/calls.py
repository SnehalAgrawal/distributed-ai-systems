"""Calling another service, and what can come back.

A call to another process has more outcomes than a function call. `call()` never raises for a network problem;
it returns a `CallResult` whose `category` says which one happened:

    connection_refused  nothing was listening: the request never reached the service
    timeout             no reply within the timeout: the service may be working, may have finished, may never start
    connection_reset    the connection closed without a complete reply: the service may have done the work
    http_5xx            the service replied with an error
    http_4xx            the service rejected the request
    invalid_response    a reply arrived but wasn't the JSON the caller expects

`reached` records what the caller can know about whether the request got there: "no" only for a refused
connection; "yes" when a reply came back; "maybe" otherwise. A timeout or a reset is not a failure of the
operation. It is the absence of an answer.

`call_with_retries()` adds bounded attempts, backoff and one deadline that every attempt's timeout must fit in.

A timeout passed to urllib limits silence: each blocking socket operation may wait that long, so a reply that arrives
a byte at a time never trips it. Each attempt therefore also has a watchdog that shuts the socket down when the
attempt's time is up (PROTOCOL-ADDENDUM-1, A3). An attempt cut that way is a timeout.
"""

import http.client
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

RETRYABLE = frozenset({"connection_refused", "timeout", "connection_reset", "http_5xx"})

_local = threading.local()  # the current attempt's watchdog, per calling thread


class _Watchdog:
    """Shuts the attempt's socket down when its time is up, whatever the socket is doing."""

    def __init__(self, seconds):
        self.fired = False
        self.done = False
        self.sock = None
        self._lock = threading.Lock()
        self._timer = threading.Timer(seconds, self._cut)
        self._timer.daemon = True

    def start(self):
        self._timer.start()

    def cancel(self):
        self._timer.cancel()

    def attach(self, sock):
        with self._lock:
            self.sock = sock
            if self.fired:
                self._shutdown()

    def _cut(self):
        with self._lock:
            if self.done:  # the reply was already fully read: nothing to cut
                return
            self.fired = True
            self._shutdown()

    def finish(self):
        """Mark the reply as read. True if the watchdog had already cut it (ADDENDUM-2, B1)."""
        with self._lock:
            self.done = True
            return self.fired

    def _shutdown(self):
        if self.sock is not None:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class _WatchedConnection(http.client.HTTPConnection):
    def connect(self):
        super().connect()
        watch = getattr(_local, "watch", None)
        if watch is not None:
            watch.attach(self.sock)


class _WatchedHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_WatchedConnection, req)


# No proxies: every call stays on 127.0.0.1 whatever HTTP_PROXY says. Every connection is watched.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _WatchedHandler)


@dataclass
class CallResult:
    ok: bool
    status: int | None
    body: dict | None
    category: str | None  # None when ok
    duration_s: float
    reached: str  # "no", "maybe" or "yes"
    headers: dict = field(default_factory=dict)  # lowercase names
    error: str | None = None


def classify_exception(exc):
    """The category of a network exception raised by urllib or http.client."""
    if isinstance(exc, urllib.error.URLError) and not isinstance(exc, urllib.error.HTTPError):
        exc = exc.reason if isinstance(exc.reason, BaseException) else exc
    if isinstance(exc, ConnectionRefusedError):
        return "connection_refused", "no"
    if isinstance(exc, TimeoutError):  # socket.timeout is TimeoutError from Python 3.10
        return "timeout", "maybe"
    if isinstance(
        exc,
        (
            ConnectionResetError,
            BrokenPipeError,
            ConnectionAbortedError,
            http.client.RemoteDisconnected,
            http.client.IncompleteRead,
            http.client.BadStatusLine,
        ),
    ):
        return "connection_reset", "maybe"
    if isinstance(exc, http.client.HTTPException):
        return "invalid_response", "yes"
    return "network_error", "maybe"


def _parse(raw):
    try:
        body = json.loads(raw) if raw else {}
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def call(base_url, method, path, body=None, *, timeout, request_id=None, attempt=1, headers=None):
    """One HTTP request with a timeout. Returns a CallResult; never raises for network or HTTP errors."""
    hdrs = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    if request_id:
        hdrs["X-Request-Id"] = request_id
    hdrs["X-Attempt"] = str(attempt)
    hdrs.update(headers or {})
    req = urllib.request.Request(base_url + path, data=data, headers=hdrs, method=method)
    watch = _Watchdog(timeout)
    _local.watch = watch
    t0 = time.monotonic()
    watch.start()
    try:
        return _attempt(req, timeout, watch, t0)
    finally:
        watch.cancel()
        _local.watch = None


def _attempt(req, timeout, watch, t0):
    """One request. If the watchdog cut it at any point (status line, headers or body), it is a timeout: whatever
    http.client made of the cut connection (an exception, an empty body, an error status) is not a reply (B1)."""

    def cut():
        return CallResult(False, None, None, "timeout", time.monotonic() - t0, "maybe", error="watchdog")

    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            raw, status = resp.read(), resp.status
            was_cut = watch.finish()  # right after the read, so a timer firing later can't count
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        except (OSError, http.client.HTTPException):
            raw = b""
        if watch.finish():
            return cut()
        category = "http_5xx" if e.code >= 500 else "http_4xx"
        return CallResult(
            False,
            e.code,
            _parse(raw),
            category,
            time.monotonic() - t0,
            "yes",
            {k.lower(): v for k, v in (e.headers or {}).items()},
        )
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        if watch.finish():
            return cut()
        category, reached = classify_exception(e)
        return CallResult(False, None, None, category, time.monotonic() - t0, reached, error=type(e).__name__)
    if was_cut:
        return cut()
    parsed = _parse(raw) if raw else None  # every service replies with a JSON object; an empty body isn't one
    if parsed is None:
        return CallResult(False, status, None, "invalid_response", time.monotonic() - t0, "yes", resp_headers)
    return CallResult(True, status, parsed, None, time.monotonic() - t0, "yes", resp_headers)


class Deadline:
    """One budget for a whole request. Every attempt's timeout is cut to what is left of it."""

    def __init__(self, seconds, clock=time.monotonic):
        self.clock = clock
        self.end = clock() + seconds

    def remaining(self):
        return self.end - self.clock()


def call_with_retries(
    attempt_fn,
    policy,
    deadline,
    *,
    log,
    dependency,
    op,
    request_id,
    min_attempt_s,
    retry_on=RETRYABLE,
    sleep=time.sleep,
):
    """Run attempt_fn(attempt, timeout) -> CallResult up to policy["attempts"] times.

    Retries only categories in retry_on, waits policy["backoff_s"] between attempts, and never starts an attempt
    with less than min_attempt_s of the deadline left. Logs every attempt. Returns (results, stopped_by_deadline).
    """
    results = []
    for n in range(1, policy["attempts"] + 1):
        remaining = deadline.remaining()
        if remaining < min_attempt_s:
            log(
                "dependency.skipped",
                request_id=request_id,
                dependency=dependency,
                op=op,
                attempt=n,
                error_category="deadline_exceeded",
                remaining_ms=round(max(remaining, 0) * 1000, 1),
            )
            return results, True
        timeout = min(policy["timeout_s"], remaining)
        r = attempt_fn(n, timeout)
        results.append(r)
        log(
            "dependency.call",
            request_id=request_id,
            dependency=dependency,
            op=op,
            attempt=n,
            timeout_s=round(timeout, 3),
            duration_ms=round(r.duration_s * 1000, 1),
            outcome="ok" if r.ok else "error",
            error_category=r.category,
            status=r.status,
            reached=r.reached,
        )
        if r.ok or r.category not in retry_on or n == policy["attempts"]:
            return results, False
        backoff = policy["backoff_s"][min(n - 1, len(policy["backoff_s"]) - 1)]
        log(
            "retry.backoff",
            request_id=request_id,
            dependency=dependency,
            op=op,
            attempt=n,
            backoff_ms=round(backoff * 1000, 1),
        )
        sleep(max(0.0, min(backoff, deadline.remaining())))
    return results, False
