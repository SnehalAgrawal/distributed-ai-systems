"""The Analyze document pipeline: extract -> summarize -> classify -> entities -> validate (optional).

Every step calls the model stand-in over HTTP. Summarize and entities make one call per chunk of pages; the other
steps make one call. The same function runs inside a synchronous request, a background thread, or a worker process.
"""

import http.client
import math
import time
import urllib.error

from common import CONFIG, DOCUMENTS, http_json, service_url

STEPS = ["extract", "summarize", "classify", "entities", "validate"]
PER_CHUNK = {"summarize", "entities"}
MODEL_URL = service_url("standin")  # tests point this at their own stand-in


class StepFailed(Exception):
    """A model call failed after its attempts. Carries the outputs of the steps that completed."""

    def __init__(self, step: str, detail: str, outputs: dict):
        super().__init__(f"{step}: {detail}")
        self.step, self.detail, self.outputs = step, detail, outputs


class Stopped(Exception):
    """The pipeline stopped on purpose: client_gone, cancelled or deadline_exceeded. `step` is the step that
    did not start (or, for a deadline, the step that was running)."""

    def __init__(self, reason: str, step: str, outputs: dict):
        super().__init__(f"{reason} before/during {step}")
        self.reason, self.step, self.outputs = reason, step, outputs


class _Deadline(Exception):
    pass


def steps_for(doc: dict) -> list[str]:
    return STEPS if doc.get("validate") else STEPS[:4]


def chunk_count(doc: dict) -> int:
    return math.ceil(doc["pages"] / CONFIG["model"]["chunk_pages"])


def calls_in_step(step: str, doc: dict) -> int:
    return chunk_count(doc) if step in PER_CHUNK else 1


def call_duration(step: str, doc: dict) -> float:
    """The configured duration of one call: a test fixture, not a claim about model latency."""
    d = CONFIG["model"]["durations_s"]
    return {"extract": d["extract_base"] + d["extract_per_page"] * doc["pages"],
            "summarize": d["summarize_per_chunk"], "classify": d["classify"],
            "entities": d["entities_per_chunk"], "validate": d["validate"]}[step]


def expected_calls(doc: dict) -> int:
    return sum(calls_in_step(s, doc) for s in steps_for(doc))


def expected_work_s(doc: dict) -> float:
    return sum(calls_in_step(s, doc) * call_duration(s, doc) for s in steps_for(doc))


def call_model(run_id: str, document_id: str, step: str, chunk: int, deadline: float | None = None) -> dict:
    """One model call. A 5xx is retried (pipeline.max_attempts in all); a timeout or a connection error is not,
    and fails the call. With a deadline, no attempt starts after it, and the attempt in flight gets the remaining
    time as its timeout."""
    p = CONFIG["pipeline"]
    for attempt in range(1, p["max_attempts"] + 1):
        timeout = p["call_timeout_s"]
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _Deadline()
            timeout = min(timeout, remaining)
        try:
            status, _, body = http_json("POST", MODEL_URL + "/call", {
                "run_id": run_id, "document_id": document_id, "step": step, "chunk": chunk, "attempt": attempt,
            }, timeout=timeout)
        except TimeoutError as err:  # not retried: a call that timed out may still be running at the provider
            if deadline is not None:
                raise _Deadline() from err
            raise RuntimeError(f"model call timed out for {step} chunk {chunk} (attempt {attempt}, not retried)") from err
        except urllib.error.URLError as err:
            if deadline is not None and isinstance(err.reason, TimeoutError):
                raise _Deadline() from err
            raise RuntimeError(f"model unreachable for {step} chunk {chunk}: {err.reason}") from err
        except (OSError, http.client.HTTPException) as err:  # the connection was lost while reading the reply
            raise RuntimeError(f"model connection lost for {step} chunk {chunk}: {err!r} (not retried)") from err
        if status == 200:
            return body["output"]
        if 500 <= status < 600 and attempt < p["max_attempts"]:
            time.sleep(p["retry_backoff_s"])
            continue
        raise RuntimeError(f"model returned {status} for {step} chunk {chunk} (attempt {attempt})")
    raise AssertionError("unreachable")


def combine(step: str, outputs: list[dict]) -> dict:
    if step == "summarize":
        return {"summary": " ".join(o["summary"] for o in outputs)}
    if step == "entities":
        merged: dict[str, list] = {}
        for o in outputs:
            for kind, values in o["entities"].items():
                merged.setdefault(kind, []).extend(values)
        return {"entities": merged}
    return outputs[0]


def assemble(document_id: str, outputs: dict) -> dict:
    """The result holds content only (no request or job id), so a sync run and a job can be compared by hash."""
    return {"document_id": document_id, "title": outputs["extract"]["title"],
            "summary": outputs["summarize"]["summary"], "label": outputs["classify"]["label"],
            "entities": outputs["entities"]["entities"], "validation": outputs.get("validate")}


def run_pipeline(document_id: str, run_id: str, *, should_stop=None, on_start=None, on_step=None,
                 deadline: float | None = None) -> dict:
    """Run every step in order. should_stop() is asked at each step boundary and returns a reason or None.
    on_start(step) and on_step(step, output) let a caller record progress."""
    doc = DOCUMENTS[document_id]
    outputs: dict[str, dict] = {}
    for step in steps_for(doc):
        reason = should_stop() if should_stop else None
        if reason:
            raise Stopped(reason, step, outputs)
        if on_start:
            on_start(step)
        results = []
        for chunk in range(1, calls_in_step(step, doc) + 1):
            try:
                results.append(call_model(run_id, document_id, step, chunk, deadline))
            except _Deadline as err:
                raise Stopped("deadline_exceeded", step, outputs) from err
            except RuntimeError as err:
                raise StepFailed(step, str(err), outputs) from err
        outputs[step] = combine(step, results)
        if on_step:
            on_step(step, outputs[step])
    return assemble(document_id, outputs)
