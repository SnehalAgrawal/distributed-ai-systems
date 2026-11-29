"""The load generator: a separate process. Open loop by default.

Each scheduled request is sent at its scheduled time, whether or not earlier replies have arrived, and every time is
measured from the scheduled send, not the actual one. So a slow server can't make the generator send less and record
the slow period as fewer, faster requests (coordinated omission). The send lag (actual - scheduled) is recorded so a
run can tell whether the generator itself fell behind.

    python loadgen.py SPEC.json OUT.json

SPEC: {"port": .., "requests": [{"id", "at", "user", "tenant", "priority", "tokens", "interval_ms",
       "patience_s"?, "disconnect_after_tokens"?}], "workers"?: {...}, "closed_loop"?: {...}}
- workers: closed-loop callers by design (svc_sync): N loops that send the next request when the last one ends,
  and wait Retry-After after a refusal, until duration_s.
- closed_loop: the negative control's generator: N users, each sending its next request only after the last reply,
  until the requests run out; it records times from the actual send, as a naive generator does.
"""

import asyncio
import json
import sys
import time

from common import close, open_get, raise_fd_limit


async def one(port, r, scheduled, out, closed_loop=False):
    rec = {
        "id": r["id"],
        "user": r["user"],
        "tenant": r["tenant"],
        "priority": r.get("priority", "live"),
        "scheduled": scheduled,
        "sent": None,
        "status": None,
        "retry_after": None,
        "first_token": None,
        "end": None,
        "tokens": 0,
        "complete": False,
        "left": False,
        "error": None,
    }
    out.append(rec)
    now = time.monotonic()
    if scheduled > now:
        await asyncio.sleep(scheduled - now)
    rec["sent"] = time.monotonic()
    if closed_loop:
        rec["scheduled"] = rec["sent"]  # what a closed-loop generator records
    patience = r.get("patience_s")
    deadline = rec["scheduled"] + patience if patience else None
    stop_after = r.get("disconnect_after_tokens")
    params = {k: r[k] for k in ("id", "user", "tenant", "tokens", "interval_ms")}
    params["priority"] = rec["priority"]
    writer = None

    async def body():
        nonlocal writer
        reader, writer, status, headers = await open_get(port, "/chat", params)
        rec["status"] = status
        if status != 200:
            rec["retry_after"] = float(headers.get("retry-after", 0) or 0)
            rec["end"] = time.monotonic()
            return
        while True:
            line = await reader.readline()
            if not line:
                break
            if rec["first_token"] is None:
                rec["first_token"] = time.monotonic()
            rec["tokens"] += 1
            if stop_after and rec["tokens"] >= stop_after:
                rec["left"] = True  # the user closes the tab
                rec["end"] = time.monotonic()
                return
        rec["end"] = time.monotonic()
        rec["complete"] = rec["tokens"] == int(r["tokens"])

    try:
        if deadline:
            await asyncio.wait_for(body(), timeout=max(0.0, deadline - time.monotonic()))
        else:
            await body()
    except TimeoutError:
        rec["left"] = True  # out of patience: the user gives up and closes the connection
        rec["end"] = time.monotonic()
    except (ConnectionError, OSError) as e:
        rec["error"] = type(e).__name__
        rec["end"] = time.monotonic()
    finally:
        if writer is not None:
            close(writer)
    return rec


async def worker(port, w, i, t0, out):
    """A closed-loop caller (svc_sync's threads): next request as soon as the last ends; waits Retry-After if refused."""
    n = 0
    end = t0 + w["duration_s"]
    await asyncio.sleep(max(0.0, t0 - time.monotonic()))
    while time.monotonic() < end:
        n += 1
        r = dict(w["request"], id=f"{w['request']['user']}-{i}-{n}")
        rec = await one(port, r, time.monotonic(), out)
        if rec["status"] in (429, 503):
            await asyncio.sleep(rec["retry_after"] or 1.0)
        elif rec["status"] is None:
            await asyncio.sleep(0.1)


async def closed_users(port, c, requests, t0, out):
    queue = list(requests)

    async def user():
        while queue:
            r = queue.pop(0)
            await one(port, r, max(time.monotonic(), t0), out, closed_loop=True)

    await asyncio.gather(*(user() for _ in range(c["users"])))


async def main():
    spec = json.loads(open(sys.argv[1]).read())
    raise_fd_limit()
    port = spec["port"]
    t0 = time.monotonic() + 0.5
    out = []
    tasks = []
    if spec.get("closed_loop"):
        tasks.append(closed_users(port, spec["closed_loop"], spec["requests"], t0, out))
    else:
        tasks += [one(port, r, t0 + r["at"], out) for r in spec["requests"]]
    w = spec.get("workers")
    if w:
        tasks += [worker(port, w, i, t0, out) for i in range(w["count"])]
    await asyncio.gather(*tasks)
    json.dump({"t0": t0, "records": out}, open(sys.argv[2], "w"))


if __name__ == "__main__":
    asyncio.run(main())
