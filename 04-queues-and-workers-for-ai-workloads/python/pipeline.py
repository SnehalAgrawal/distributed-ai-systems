"""The Analyze document pipeline: extract -> summarize -> classify -> entities -> validate (optional).

Copied from 03-synchronous-vs-asynchronous-ai-workflows (code freeze v2) and changed for queue workers:
- the stop check runs before every model call, not only at step boundaries (a worker that has lost its job should
  not pay for one more call than it must);
- failures are classified: TransientFailure (429, a 5xx after the retry, a timeout or an unreachable model),
  PermanentFailure (any other 4xx), and anything else (for example OutputInvalid) is unexpected;
- 03's server-side deadline is gone: it belonged to the synchronous API, which this demo doesn't have.

Every step calls the model stand-in over HTTP. Summarize and entities make one call per chunk of pages; the other
steps make one call.
"""

import http.client
import math
import time
import urllib.error

from common import CONFIG, DOCUMENTS, http_json, service_url

STEPS = ["extract", "summarize", "classify", "entities", "validate"]
PER_CHUNK = {"summarize", "entities"}
MODEL_URL = service_url("standin")  # tests point this at their own stand-in


class TransientFailure(Exception):
    """Worth retrying later: the provider said so (429, with its Retry-After if it sent one), or the call failed in
    a way that usually changes nothing outside this system (a 5xx after the in-call retry, a timeout)."""

    def __init__(self, step: str, detail: str, retry_after_s: float | None = None):
        super().__init__(f"{step}: {detail}")
        self.step, self.detail, self.retry_after_s = step, detail, retry_after_s


class PermanentFailure(Exception):
    """Retrying can't help: the request itself is wrong for this model (a 4xx other than 429)."""

    def __init__(self, step: str, detail: str):
        super().__init__(f"{step}: {detail}")
        self.step, self.detail = step, detail


class OutputInvalid(Exception):
    """The model answered 200, but the output fails validation. Raised after the paid call. Not classified: the
    worker treats it as an unexpected failure."""


class Stopped(Exception):
    """The pipeline stopped on purpose before a call: superseded, lease_lost or cancelled. `step` is the step whose
    call did not start."""

    def __init__(self, reason: str, step: str, outputs: dict):
        super().__init__(f"{reason} before a call in {step}")
        self.reason, self.step, self.outputs = reason, step, outputs


def steps_for(doc: dict) -> list[str]:
    return STEPS if doc.get("validate") else STEPS[:4]


def chunk_count(doc: dict) -> int:
    return math.ceil(doc["pages"] / CONFIG["model"]["chunk_pages"])


def calls_in_step(step: str, doc: dict) -> int:
    return chunk_count(doc) if step in PER_CHUNK else 1


def call_duration(step: str, doc: dict) -> float:
    """The configured duration of one call: a test fixture, not a claim about model latency."""
    d = CONFIG["model"]["durations_s"]
    return {
        "extract": d["extract_base"] + d["extract_per_page"] * doc["pages"],
        "summarize": d["summarize_per_chunk"],
        "classify": d["classify"],
        "entities": d["entities_per_chunk"],
        "validate": d["validate"],
    }[step]


def expected_calls(doc: dict) -> int:
    return sum(calls_in_step(s, doc) for s in steps_for(doc))


def expected_work_s(doc: dict) -> float:
    return sum(calls_in_step(s, doc) * call_duration(s, doc) for s in steps_for(doc))


def call_model(run_id: str, document_id: str, step: str, chunk: int) -> dict:
    """One model call. A 5xx is retried once (pipeline.max_attempts in all) inside the call; a 429 is not, because
    the retry belongs to the queue, after the delay the provider asked for."""
    p = CONFIG["pipeline"]
    for attempt in range(1, p["max_attempts"] + 1):
        try:
            status, headers, body = http_json(
                "POST",
                MODEL_URL + "/call",
                {
                    "run_id": run_id,
                    "document_id": document_id,
                    "step": step,
                    "chunk": chunk,
                    "attempt": attempt,
                },
                timeout=p["call_timeout_s"],
            )
        except TimeoutError as err:  # a call that timed out may still be running at the provider: not retried here
            raise TransientFailure(step, f"model call timed out (chunk {chunk})") from err
        except urllib.error.URLError as err:
            raise TransientFailure(step, f"model unreachable (chunk {chunk}): {err.reason}") from err
        except (OSError, http.client.HTTPException) as err:  # ported from 03 v3: the connection was lost mid-reply
            raise TransientFailure(step, f"model connection lost (chunk {chunk}): {err!r}") from err
        if status == 200:
            return body["output"]
        if status == 429:
            retry_after = headers.get("Retry-After")
            raise TransientFailure(
                step,
                f"429 {(body or {}).get('error', 'rate limited')} (chunk {chunk})",
                float(retry_after) if retry_after else None,
            )
        if 500 <= status < 600:
            if attempt < p["max_attempts"]:
                time.sleep(p["retry_backoff_s"])
                continue
            raise TransientFailure(step, f"model returned {status} (chunk {chunk}, attempt {attempt})")
        raise PermanentFailure(step, f"{status} {(body or {}).get('error', 'rejected')} (chunk {chunk})")
    raise AssertionError("unreachable")


def validate_output(step: str, output: dict) -> None:
    if step == "classify" and output.get("label") not in CONFIG["model"]["allowed_labels"]:
        raise OutputInvalid(f"classify returned a label outside the allowed set: {output.get('label')!r}")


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
    """The result holds content only (no job or execution id). The summary carries the stand-in's sample tag."""
    return {
        "document_id": document_id,
        "title": outputs["extract"]["title"],
        "summary": outputs["summarize"]["summary"],
        "label": outputs["classify"]["label"],
        "entities": outputs["entities"]["entities"],
        "validation": outputs.get("validate"),
    }


def run_pipeline(document_id: str, run_id: str, *, before_call=None, on_start=None, on_step=None) -> dict:
    """Run every step in order. before_call() is asked before every model call and returns a reason to stop or
    None. on_start(step) and on_step(step, output) let a caller record progress."""
    doc = DOCUMENTS[document_id]
    outputs: dict[str, dict] = {}
    for step in steps_for(doc):
        if on_start:
            on_start(step)
        results = []
        for chunk in range(1, calls_in_step(step, doc) + 1):
            reason = before_call() if before_call else None
            if reason:
                raise Stopped(reason, step, outputs)
            output = call_model(run_id, document_id, step, chunk)
            validate_output(step, output)
            results.append(output)
        outputs[step] = combine(step, results)
        if on_step:
            on_step(step, outputs[step])
    return assemble(document_id, outputs)
