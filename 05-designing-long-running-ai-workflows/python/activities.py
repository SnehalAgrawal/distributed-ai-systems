"""Activities: everything that touches the world or can return something different next time.

Each one calls a stand-in over HTTP. Blocking calls run in a thread (asyncio.to_thread), so the
worker's event loop stays free to send heartbeats and receive cancellation.
"""

from __future__ import annotations

import asyncio
import sqlite3
import uuid

from temporalio import activity
from temporalio.exceptions import ApplicationError

from common import HTTPFailure, http, url

# Set by worker.py --refund-key. "recorded": use the key the workflow built from recorded data.
# "uuid": build a new key inside the activity on every attempt (W4c, the mistake).
REFUND_KEY_MODE = "recorded"


async def _call(method: str, service: str, path: str, body: dict | None = None) -> dict:
    return await asyncio.to_thread(http, method, url(service, path), body)


async def _generate(task: str, **fields) -> dict:
    try:
        return await _call("POST", "model", "/generate", {"task": task, **fields})
    except HTTPFailure as err:
        if err.status == 503:
            raise ApplicationError("model overloaded", type="ModelUnavailable") from None
        raise


@activity.defn
async def summarize_case(inp: dict) -> dict:
    reply = await _generate("summary", case_id=inp["case_id"], prompt_version=inp["prompt_version"])
    return {"text": reply["text"], "model_call": reply["call"], "prompt_version": inp["prompt_version"]}


@activity.defn
async def draft_confirmation(inp: dict) -> dict:
    reply = await _generate("confirmation", case_id=inp["case_id"])
    return {"text": reply["text"], "model_call": reply["call"]}


@activity.defn
async def extract_payments(inp: dict) -> dict:
    reply = await _generate("extract", case_id=inp["case_id"])
    return {"text": reply["text"], "model_call": reply["call"]}


@activity.defn
async def send_message(msg: dict) -> dict:
    """A message to finance or the customer. The key comes from the workflow, so a retry repeats it."""
    return await _call("POST", "comms", "/messages", msg)


@activity.defn
async def verify_approval(inp: dict) -> dict:
    """Check that the approval exists in the approval API's store and covers this charge and amount."""
    try:
        record = await _call("GET", "approvals", f"/approvals/{inp['approval_id']}")
    except HTTPFailure as err:
        if err.status == 404:
            return {"valid": False, "reason": "no such approval"}
        raise
    if record["case_id"] != inp["case_id"]:
        return {"valid": False, "reason": "approval is for another case"}
    if record["charge_id"] != inp["charge_id"] or record["amount_cents"] != inp["amount_cents"]:
        return {"valid": False, "reason": "approval does not cover this charge and amount"}
    if bool(record["approved"]) != bool(inp["approved"]):
        return {"valid": False, "reason": "signal does not match the stored decision"}
    return {"valid": True, "reviewer": record["reviewer"]}


@activity.defn
async def issue_refund(inp: dict) -> dict:
    body = dict(inp)
    if REFUND_KEY_MODE == "uuid":
        body["key"] = f"{inp['case_id']}:refund:{uuid.uuid4()}"
    reply = await _call("POST", "billing", "/refunds", body)
    return {"refund_id": reply["refund_id"], "billing_said_repeat": reply["repeat"], "attempt": activity.info().attempt}


@activity.defn
async def fraud_check(inp: dict) -> dict:
    charge = await _call("GET", "billing", f"/charges/{inp['charge_id']}")
    return {"charge_id": charge["id"], "status": charge["status"], "flagged": False}


@activity.defn
async def resolve_prompt(inp: dict) -> str:
    """W6f: the prompt version is read here, so its value is recorded in the history."""

    def read() -> str:
        with sqlite3.connect(inp["prompt_db"]) as db:
            return db.execute("SELECT version FROM prompt").fetchone()[0]

    return await asyncio.to_thread(read)


@activity.defn
async def summarize_history(inp: dict) -> dict:
    """A long activity: one model call per chunk, with progress saved in heartbeat details.

    inp["resume"] True: start from the last recorded heartbeat (W5a). False: start from 0 (W5b).
    """
    details = activity.info().heartbeat_details
    start, notes = 0, []
    if inp["resume"] and details:
        start, notes = details[0], list(details[1])
    for i in range(start, inp["chunks"]):
        reply = await _generate("chunk", case_id=inp["case_id"], chunk=i)
        notes.append(reply["text"])
        activity.heartbeat(i + 1, notes)
    return {"notes": len(notes), "started_at_chunk": start, "attempt": activity.info().attempt}


@activity.defn
async def summarize_validated(inp: dict) -> dict:
    """W10: a model call whose reply is validated. A summary without the amount can never pass."""
    reply = await _generate("summary", case_id=inp["case_id"], prompt_version="summary-v3")
    if "$300.00" not in reply["text"]:
        raise ApplicationError(f"summary has no amount (model call {reply['call']})", type="SummaryInvalid")
    return {"text": reply["text"], "model_call": reply["call"], "attempt": activity.info().attempt}


ALL = [
    summarize_case,
    draft_confirmation,
    extract_payments,
    send_message,
    verify_approval,
    issue_refund,
    fraud_check,
    resolve_prompt,
    summarize_history,
    summarize_validated,
]
