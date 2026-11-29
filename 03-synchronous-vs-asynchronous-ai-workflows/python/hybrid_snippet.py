"""The hybrid snippet from the article, byte for byte (the code block under "The Job Is the Source of Truth").

In-process only: the job lives in this process's memory. test_demo.py checks the three behaviours the article
states: an inline answer when the work finishes in time, a 202 while the job keeps running, and a failure reported
inline.
"""

import asyncio
import uuid

JOBS: dict[str, dict] = {}            # stands in for a database table of jobs


async def run_job(job_id: str, work) -> None:
    job = JOBS[job_id]
    job["status"] = "running"
    try:
        job["result"] = await work()
        job["status"] = "succeeded"
    except Exception as exc:          # the failure is recorded, not lost with the connection
        job["status"], job["error"] = "failed", str(exc)


async def submit(work, wait_seconds: float = 8.0):
    """Answer inline if the work finishes within wait_seconds; otherwise return 202 and a status URL.
    Either way the job keeps running and its result is stored."""
    job_id = str(uuid.uuid4())
    JOBS[job_id] = {"status": "queued"}
    task = asyncio.create_task(run_job(job_id, work))
    JOBS[job_id]["task"] = task       # keep a reference so the task isn't garbage-collected
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=wait_seconds)
    except asyncio.TimeoutError:
        return 202, {"Location": f"/jobs/{job_id}", "Retry-After": "5"}
    job = JOBS[job_id]
    if job["status"] == "succeeded":
        return 200, {"result": job["result"]}
    return 500, {"error": job["error"]}
