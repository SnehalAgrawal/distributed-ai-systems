"""A stand-in load balancer with an idle timeout, in front of both APIs.

If the upstream sends no byte for proxy.idle_timeout_s, the proxy answers the client 504 and closes the upstream
connection. It doesn't tell the upstream application anything else. Not any vendor's load balancer.

    python proxy.py [--port N] [--log PATH] [--idle-timeout S]
"""

import argparse
import http.client
import pathlib
import time

from common import CONFIG, JsonHandler, JsonLog, Server

FORWARD_HEADERS = ("Content-Type", "Idempotency-Key", "X-Request-Id")
RELAY_HEADERS = ("Location", "Retry-After")


def make_server(port: int, upstreams: dict[str, tuple[str, int]], idle_timeout_s: float, log: JsonLog) -> Server:
    class Handler(JsonHandler):
        def _forward(self):
            prefix = "/" + self.path.lstrip("/").split("/")[0].split("?")[0]
            if prefix not in upstreams:
                self.send_json(404, {"error": "no route", "by": "proxy"})
                return
            host, upstream_port = upstreams[prefix]
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            headers = {k: self.headers[k] for k in FORWARD_HEADERS if self.headers.get(k)}
            started = time.monotonic()
            conn = http.client.HTTPConnection(host, upstream_port, timeout=idle_timeout_s)
            try:  # the timeout applies to each wait for bytes: an idle timeout, not a total one
                conn.request(self.command, self.path, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
            except TimeoutError:
                conn.close()
                log.write(event="upstream_idle_timeout", method=self.command, path=self.path,
                          run_id=self.headers.get("X-Request-Id"), waited=time.monotonic() - started)
                self.send_json(504, {"error": "upstream idle timeout", "by": "proxy"})
                return
            except OSError as err:
                conn.close()
                log.write(event="upstream_unreachable", method=self.command, path=self.path, error=repr(err))
                self.send_json(502, {"error": "upstream unreachable", "by": "proxy"})
                return
            conn.close()
            log.write(event="relayed", method=self.command, path=self.path, status=resp.status,
                      run_id=self.headers.get("X-Request-Id"), waited=time.monotonic() - started)
            try:
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.getheader("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(data)))
                for key in RELAY_HEADERS:
                    if resp.getheader(key):
                        self.send_header(key, resp.getheader(key))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        do_GET = do_POST = do_DELETE = _forward

    return Server((CONFIG["host"], port), Handler)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=CONFIG["ports"]["proxy"])
    ap.add_argument("--log", default=None)
    ap.add_argument("--idle-timeout", type=float, default=CONFIG["proxy"]["idle_timeout_s"])
    args = ap.parse_args()
    host = CONFIG["host"]
    upstreams = {"/analyze": (host, CONFIG["ports"]["sync_api"]), "/jobs": (host, CONFIG["ports"]["jobs_api"])}
    make_server(args.port, upstreams, args.idle_timeout,
                JsonLog(pathlib.Path(args.log) if args.log else None)).serve_forever()
