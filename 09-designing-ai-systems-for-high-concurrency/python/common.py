"""Shared paths, config and a minimal HTTP/1.1 layer over asyncio streams (loopback only, Connection: close).

Every process timestamps with time.monotonic(), a system-wide clock on macOS, so times from the load generator, the
app and the stand-in can be compared.
"""

import asyncio
import json
import resource
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

DEMO = Path(__file__).resolve().parent.parent
DATA = DEMO / "data"


def load(name):
    return json.loads((DATA / name).read_text())


CONFIG = load("config.json")
PRED = load("predictions.json")
HOST = "127.0.0.1"


def raise_fd_limit(want=8192):
    """Hundreds of streams at once need more file descriptors than macOS's default soft limit of 256."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    target = want if hard == resource.RLIM_INFINITY else min(want, hard)
    if soft < target:
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))


async def read_request(reader):
    """Returns (path, query dict) or None if the peer closed before sending a request."""
    line = await reader.readline()
    if not line:
        return None
    _method, target, _version = line.decode().split(" ", 2)
    while True:
        h = await reader.readline()
        if h in (b"\r\n", b"\n", b""):
            break
    parts = urlsplit(target)
    return parts.path, dict(parse_qsl(parts.query))


def response_head(status, reason, headers=None):
    lines = [f"HTTP/1.1 {status} {reason}", "Connection: close", "Content-Type: text/plain"]
    lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


async def send_simple(writer, status, reason, body="", headers=None):
    data = body.encode()
    writer.write(response_head(status, reason, dict(headers or {}, **{"Content-Length": len(data)})) + data)
    try:
        await writer.drain()
    except (ConnectionError, OSError):
        pass
    close(writer)


def close(writer):
    try:
        writer.close()
    except (ConnectionError, OSError, RuntimeError):
        pass


async def open_get(port, path, params):
    """Opens a connection, sends a GET and reads the status line and headers.

    Returns (reader, writer, status, headers)."""
    reader, writer = await asyncio.open_connection(HOST, port)
    writer.write(f"GET {path}?{urlencode(params)} HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode())
    await writer.drain()
    status_line = await reader.readline()
    if not status_line:
        raise ConnectionError("closed before a status line")
    status = int(status_line.split()[1])
    headers = {}
    while True:
        h = await reader.readline()
        if h in (b"\r\n", b"\n", b""):
            break
        k, _, v = h.decode().partition(":")
        headers[k.strip().lower()] = v.strip()
    return reader, writer, status, headers


async def get_json(port, path, params=None):
    reader, writer, status, _ = await open_get(port, path, params or {})
    body = await reader.read()
    close(writer)
    if status != 200:
        raise RuntimeError(f"{path}: HTTP {status}")
    return json.loads(body)


def percentile(values, p):
    """Nearest-rank percentile (the smallest value with at least p of the data at or below it); None if empty."""
    if not values:
        return None
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(-(-p * len(s) // 1)) - 1))
    return s[k]
