"""The model stand-in: a separate HTTP server that plays the model provider.

Copied from 03-synchronous-vs-asynchronous-ai-workflows (code freeze v2) and extended:
- simulated sampling: the summary carries a tag derived from the call's run_id (`<job>.e<execution>`), so two
  executions of one job return different results, the way a model's output can differ between two calls with the
  same input. A fixture, labelled as one;
- fault fixtures from data/documents.json: rate_limited (429 + Retry-After for the document's first N calls),
  context_length_exceeded (400), malformed_output (200 with an output that fails validation);
- every call is logged when it arrives as well as when it ends, so a harness can act while a call is in flight.

Each call sleeps for its configured duration (a test fixture, not a latency claim). At most model.concurrency_cap
calls run at once; the rest wait inside the stand-in for a slot.

    python standin.py [--port N] [--log PATH]
"""

import argparse
import hashlib
import pathlib
import threading
import time

import pipeline
from common import CONFIG, DOCUMENTS, JsonHandler, JsonLog, Server


def sample_tag(run_id: str) -> str:
    return hashlib.sha256(run_id.encode()).hexdigest()[:6]


def scripted_output(document_id: str, step: str, chunk: int, run_id: str) -> dict:
    doc = DOCUMENTS[document_id]
    pages = CONFIG["model"]["chunk_pages"]
    if step == "extract":
        return {"title": doc["title"], "pages": doc["pages"]}
    if step == "summarize":
        first, last = (chunk - 1) * pages + 1, min(chunk * pages, doc["pages"])
        return {"summary": f"[pages {first}-{last}: summary of '{doc['title']}' (sample {sample_tag(run_id)})]"}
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
        self.arrivals: list[dict] = []
        self.per_document: dict[str, int] = {}
        self.in_flight = self.waiting = self.max_in_flight = self.max_waiting = 0

    def decide(self, req: dict, nth: int) -> tuple[int, dict, dict, float]:
        """(status, body, headers, duration) for this call. nth is the document's call number, from 1."""
        doc = DOCUMENTS[req["document_id"]]
        fault = doc.get("fault") or {}
        rejected = CONFIG["model"]["durations_s"]["rejected_call"]
        normal = pipeline.call_duration(req["step"], doc)
        if fault.get("kind") == "rate_limited" and nth <= fault["first_n_calls"]:
            return 429, {"error": "rate_limited"}, {"Retry-After": fault["retry_after_s"]}, rejected
        if doc["pages"] > CONFIG["model"]["context_limit_pages"]:
            return 400, {"error": "context_length_exceeded"}, {}, rejected
        if fault.get("kind") == "malformed_output" and fault["step"] == req["step"]:
            return 200, {"output": fault["output"]}, {}, normal
        return (
            200,
            {"output": scripted_output(req["document_id"], req["step"], req["chunk"], req["run_id"])},
            {},
            normal,
        )

    def call(self, req: dict) -> tuple[int, dict, dict]:
        arrived = time.monotonic()
        with self.lock:
            nth = self.per_document[req["document_id"]] = self.per_document.get(req["document_id"], 0) + 1
            self.arrivals.append(
                {"run_id": req["run_id"], "step": req["step"], "chunk": req["chunk"], "arrived": arrived}
            )
        self.log.write(event="arrived", run_id=req["run_id"], step=req["step"], chunk=req["chunk"])
        status, body, headers, duration = self.decide(req, nth)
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
            time.sleep(duration * self.time_factor)
        finally:
            with self.lock:
                self.in_flight -= 1
            self.slots.release()
        record = {
            "run_id": req["run_id"],
            "document_id": req["document_id"],
            "step": req["step"],
            "chunk": req["chunk"],
            "attempt": req["attempt"],
            "status": status,
            "arrived": arrived,
            "started": started,
            "ended": time.monotonic(),
        }
        with self.lock:
            self.calls.append(record)
        self.log.write(event="call", **record)
        return status, body, headers

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "calls": list(self.calls),
                "arrivals": list(self.arrivals),
                "max_in_flight": self.max_in_flight,
                "max_waiting": self.max_waiting,
            }


def make_server(port: int, standin: StandIn) -> Server:
    class Handler(JsonHandler):
        def do_POST(self):
            if self.path != "/call":
                self.send_json(404, {"error": "not found"})
                return
            status, body, headers = standin.call(self.read_json())
            self.send_json(status, body, headers)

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
    server = make_server(
        args.port, StandIn(CONFIG["model"]["concurrency_cap"], JsonLog(pathlib.Path(args.log) if args.log else None))
    )
    server.serve_forever()
