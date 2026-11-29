"""The model stand-in: a separate HTTP server that plays the model provider.

Each call sleeps for its configured duration (a test fixture, not a latency claim) and returns scripted output
derived from the document fixture. At most model.concurrency_cap calls run at once; the rest wait inside the
stand-in for a slot. Every call it receives is logged, so call counts come from the receiver.

    python standin.py [--port N] [--log PATH]
"""

import argparse
import pathlib
import threading
import time

import pipeline
from common import CONFIG, DOCUMENTS, JsonHandler, JsonLog, Server


def scripted_output(document_id: str, step: str, chunk: int) -> dict:
    doc = DOCUMENTS[document_id]
    pages = CONFIG["model"]["chunk_pages"]
    if step == "extract":
        return {"title": doc["title"], "pages": doc["pages"]}
    if step == "summarize":
        first, last = (chunk - 1) * pages + 1, min(chunk * pages, doc["pages"])
        return {"summary": f"[pages {first}-{last}: summary of '{doc['title']}']"}
    if step == "classify":
        return {"label": doc["label"]}
    if step == "entities":  # every entity is found in the first chunk; the others find none
        return {"entities": doc["entities"] if chunk == 1 else {}}
    if step == "validate":
        return {"amounts_checked": doc["entities"].get("amounts", []), "matches_billing": True}
    raise ValueError(step)


class StandIn:
    def __init__(self, cap: int, log: JsonLog, time_factor: float = 1.0):
        self.slots = threading.BoundedSemaphore(cap)
        self.lock = threading.Lock()
        self.log, self.time_factor = log, time_factor
        self.calls: list[dict] = []
        self.in_flight = self.waiting = self.max_in_flight = self.max_waiting = 0

    def call(self, req: dict) -> tuple[int, dict]:
        doc = DOCUMENTS[req["document_id"]]
        arrived = time.monotonic()
        if not self.slots.acquire(blocking=False):  # no free slot: this call waits inside the stand-in
            with self.lock:
                self.waiting += 1
                self.max_waiting = max(self.max_waiting, self.waiting)
            self.slots.acquire()
            with self.lock:
                self.waiting -= 1
        with self.lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        started = time.monotonic()
        try:
            time.sleep(pipeline.call_duration(req["step"], doc) * self.time_factor)
            fault = doc.get("fault")
            if fault and fault["step"] == req["step"] and fault["chunk"] == req["chunk"]:
                status, body = fault["status"], {"error": "injected fault"}
            else:
                status, body = 200, {"output": scripted_output(req["document_id"], req["step"], req["chunk"])}
        finally:
            with self.lock:
                self.in_flight -= 1
            self.slots.release()
        record = {"run_id": req["run_id"], "document_id": req["document_id"], "step": req["step"],
                  "chunk": req["chunk"], "attempt": req["attempt"], "status": status,
                  "arrived": arrived, "started": started, "ended": time.monotonic()}
        with self.lock:
            self.calls.append(record)
        self.log.write(event="call", **record)
        return status, body

    def snapshot(self) -> dict:
        with self.lock:
            return {"calls": list(self.calls), "max_in_flight": self.max_in_flight, "max_waiting": self.max_waiting}


def make_server(port: int, standin: StandIn) -> Server:
    class Handler(JsonHandler):
        def do_POST(self):
            if self.path != "/call":
                self.send_json(404, {"error": "not found"})
                return
            status, body = standin.call(self.read_json())
            self.send_json(status, body)

        def do_GET(self):
            if self.path != "/calls":
                self.send_json(404, {"error": "not found"})
                return
            self.send_json(200, standin.snapshot())

    return Server((CONFIG["host"], port), Handler)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=CONFIG["ports"]["standin"])
    ap.add_argument("--log", default=None)
    args = ap.parse_args()
    server = make_server(args.port, StandIn(CONFIG["model"]["concurrency_cap"],
                                            JsonLog(pathlib.Path(args.log) if args.log else None)))
    server.serve_forever()
