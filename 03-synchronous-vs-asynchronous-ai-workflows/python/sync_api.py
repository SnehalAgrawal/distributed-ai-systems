"""Implementation A, synchronous: POST /analyze runs the pipeline inside the request and answers with the result.

Demo switches in the query string:
  deadline=<s>        a server-side deadline: no model call starts after it; the server answers 504 itself
  check_disconnect=1  at each step boundary, stop if the client has closed its connection

The run id is the X-Request-Id header if the client sends one (the harness does, to count calls per request).

    python sync_api.py [--port N] [--log PATH]
"""

import argparse
import pathlib
import select
import socket
import time
import uuid
from urllib.parse import parse_qs, urlparse

from common import CONFIG, DOCUMENTS, JsonHandler, JsonLog, Server
from pipeline import StepFailed, Stopped, run_pipeline


def client_gone(sock: socket.socket) -> bool:
    """True if the client has closed its side. The request body has been read, so a readable socket that returns
    no bytes on a peek means the peer sent FIN (or reset the connection)."""
    readable, _, _ = select.select([sock], [], [], 0)
    if not readable:
        return False
    try:
        return sock.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True


def make_server(port: int, log: JsonLog) -> Server:
    class Handler(JsonHandler):
        def do_POST(self):
            url = urlparse(self.path)
            if url.path != "/analyze":
                self.send_json(404, {"error": "not found"})
                return
            body = self.read_json()
            document_id = body.get("document_id")
            if document_id not in DOCUMENTS:
                self.send_json(404, {"error": "unknown document"})
                return
            query = parse_qs(url.query)
            run_id = self.headers.get("X-Request-Id") or uuid.uuid4().hex[:12]
            received = time.monotonic()
            deadline = received + float(query["deadline"][0]) if "deadline" in query else None
            should_stop = None
            if query.get("check_disconnect") == ["1"]:
                def should_stop():
                    return "client_gone" if client_gone(self.connection) else None
            log.write(event="received", run_id=run_id, document_id=document_id, deadline=query.get("deadline"))
            try:
                result = run_pipeline(document_id, run_id, should_stop=should_stop, deadline=deadline,
                                      on_step=lambda step, _o: log.write(event="step_done", run_id=run_id, step=step))
            except Stopped as stop:
                log.write(event="stopped", run_id=run_id, reason=stop.reason, step=stop.step,
                          completed=list(stop.outputs))
                if stop.reason == "deadline_exceeded":
                    ok = self.send_json(504, {"error": "deadline_exceeded", "by": "app",
                                              "completed_steps": list(stop.outputs), "stopped_in": stop.step})
                    log.write(event="response_written", run_id=run_id, status=504, ok=ok)
                return  # client_gone: there is nobody to answer
            except StepFailed as fail:
                log.write(event="failed", run_id=run_id, step=fail.step, completed=list(fail.outputs))
                ok = self.send_json(502, {"error": "step_failed", "by": "app", "failed_step": fail.step,
                                          "detail": fail.detail})
                log.write(event="response_written", run_id=run_id, status=502, ok=ok)
                return
            log.write(event="completed", run_id=run_id)
            ok = self.send_json(200, {"result": result})
            log.write(event="response_written", run_id=run_id, status=200, ok=ok)

    return Server((CONFIG["host"], port), Handler)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=CONFIG["ports"]["sync_api"])
    ap.add_argument("--log", default=None)
    args = ap.parse_args()
    make_server(args.port, JsonLog(pathlib.Path(args.log) if args.log else None)).serve_forever()
