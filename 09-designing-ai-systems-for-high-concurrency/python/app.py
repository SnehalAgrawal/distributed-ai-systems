"""The app server: a separate asyncio process that admits chat turns and streams replies from the stand-in.

    python app.py --port 8521 --standin 8520 --design '<json>'

The design (one per run, from experiments.py) sets:
- admission: {"kind": "none" | "bounded" | "priority" | "per_user" | "per_tenant", ...parameters}
- on_disconnect: "drain" (keep reading the model's reply after the user left) or "cancel" (close the model connection)
- db: null, or {"mode": "held" | "released", "pool": N, "read_ms": .., "write_ms": .., "timeout_s": ..}

GET /chat?id=&user=&tenant=&priority=&tokens=&interval_ms=
GET /stats   JSON: one record per request, and the most concurrent streams seen per user
"""

import argparse
import asyncio
import json
import sys
import time
import traceback
from collections import defaultdict, deque

from common import CONFIG, HOST, close, open_get, raise_fd_limit, read_request, response_head, send_simple


class Refused(Exception):
    def __init__(self, status, retry_after):
        super().__init__(status)
        self.status, self.retry_after = status, retry_after


class NoLimit:
    async def admit(self, q):
        return None

    def release(self, q, token):
        pass


class Bounded:
    """At most max_in_flight at once; a request waits up to max_wait_s for a slot (FIFO), then is refused."""

    def __init__(self, max_in_flight, max_wait_s, retry_after_s, status=503):
        self.sem = asyncio.Semaphore(max_in_flight)
        self.max_wait, self.retry_after, self.status = max_wait_s, retry_after_s, status

    async def admit(self, q):
        try:
            await asyncio.wait_for(self.sem.acquire(), timeout=self.max_wait)
        except TimeoutError:
            raise Refused(self.status, self.retry_after) from None
        return True

    def release(self, q, token):
        self.sem.release()


class Priority:
    """Live turns wait up to max_wait_s and go before any waiting background work; background work is admitted only
    while fewer than background_admit_below calls are in flight, and is refused at once otherwise."""

    def __init__(self, max_in_flight, max_wait_s, background_admit_below, background_retry_after_s, retry_after_s=5):
        self.max, self.max_wait = max_in_flight, max_wait_s
        self.bg_below, self.bg_retry = background_admit_below, background_retry_after_s
        self.retry_after = retry_after_s
        self.in_flight = 0
        self.waiting = deque()  # futures of live turns, FIFO

    async def admit(self, q):
        if q.get("priority") == "background":
            if self.in_flight < self.bg_below:
                self.in_flight += 1
                return True
            raise Refused(503, self.bg_retry)
        if self.in_flight < self.max and not self.waiting:
            self.in_flight += 1
            return True
        fut = asyncio.get_running_loop().create_future()
        self.waiting.append(fut)
        try:
            await asyncio.wait_for(asyncio.shield(fut), timeout=self.max_wait)
            return True
        except TimeoutError:
            if fut.done():  # granted at the last moment: keep it
                return True
            fut.cancel()
            self.waiting.remove(fut)
            raise Refused(503, self.retry_after) from None

    def release(self, q, token):
        while self.waiting:
            fut = self.waiting.popleft()
            if not fut.done():
                fut.set_result(True)  # the slot passes straight to the first waiting live turn
                return
        self.in_flight -= 1


class PerUser:
    """At most max_streams concurrent streams per user, and a per-user token bucket charged each request's estimate."""

    def __init__(self, max_streams, bucket_tokens, refill_per_min, charge_input, charge_output, retry_after_s):
        self.max_streams, self.capacity = max_streams, bucket_tokens
        self.rate = refill_per_min / 60.0
        self.charge = charge_input + charge_output
        self.retry_after = retry_after_s
        self.streams = defaultdict(int)
        self.level, self.at = {}, {}

    def _refill(self, user, now):
        lvl = self.level.get(user, self.capacity)
        self.level[user] = min(self.capacity, lvl + (now - self.at.get(user, now)) * self.rate)
        self.at[user] = now

    async def admit(self, q):
        user, now = q["user"], time.monotonic()
        self._refill(user, now)
        if self.streams[user] >= self.max_streams or self.level[user] < self.charge:
            raise Refused(429, self.retry_after)
        self.level[user] -= self.charge
        self.streams[user] += 1
        return True

    def release(self, q, token):
        self.streams[q["user"]] -= 1


class PerTenant:
    def __init__(self, max_in_flight, max_wait_s, retry_after_s):
        self.args = (max_in_flight, max_wait_s, retry_after_s)
        self.by_tenant = {}

    def _get(self, tenant):
        if tenant not in self.by_tenant:
            self.by_tenant[tenant] = Bounded(*self.args)
        return self.by_tenant[tenant]

    async def admit(self, q):
        return await self._get(q["tenant"]).admit(q)

    def release(self, q, token):
        self._get(q["tenant"]).release(q, token)


def make_admission(spec):
    kind = spec["kind"]
    args = {k: v for k, v in spec.items() if k != "kind"}
    return {"none": NoLimit, "bounded": Bounded, "priority": Priority, "per_user": PerUser, "per_tenant": PerTenant}[
        kind
    ](**args)


class App:
    def __init__(self, design, standin_port):
        self.design = design
        self.admission = make_admission(design["admission"])
        self.cancel = design.get("on_disconnect", "drain") == "cancel"
        self.db = design.get("db")
        self.pool = asyncio.Semaphore(self.db["pool"]) if self.db else None
        self.standin = standin_port
        self.records = []
        self.tasks = set()
        self.streams_now = defaultdict(int)
        self.streams_max = defaultdict(int)

    async def db_step(self, ms):
        await asyncio.sleep(ms / 1000.0)

    async def take_connection(self):
        try:
            await asyncio.wait_for(self.pool.acquire(), timeout=self.db["timeout_s"])
        except TimeoutError:
            raise Refused(503, 1) from None

    async def handle(self, reader, writer):
        # asyncio's server drops its reference to a handler task when the client's connection is lost; without one
        # of our own, a reply still being drained after the user left can be garbage-collected mid-stream
        task = asyncio.current_task()
        self.tasks.add(task)
        try:
            await self._handle(reader, writer)
        except Exception:  # a handler error must show in the log, not vanish with the task
            traceback.print_exc()
            sys.stdout.flush()
        finally:
            self.tasks.discard(task)

    async def _handle(self, reader, writer):
        req = await read_request(reader)
        if req is None:
            close(writer)
            return
        path, q = req
        if path == "/stats":
            await send_simple(
                writer, 200, "OK", json.dumps({"records": self.records, "streams_max": dict(self.streams_max)})
            )
            return
        rec = {
            "id": q.get("id"),
            "user": q.get("user"),
            "tenant": q.get("tenant"),
            "priority": q.get("priority"),
            "arrival": time.monotonic(),
            "admitted": None,
            "refused": None,
            "first_token": None,
            "end": None,
            "user_left": None,
            "upstream_completed": False,
            "db_timeout": False,
        }
        self.records.append(rec)
        try:
            token = await self.admission.admit(q)
        except Refused as r:
            rec["refused"] = r.status
            await send_simple(writer, r.status, "Refused", "busy, try again\n", {"Retry-After": r.retry_after})
            rec["end"] = time.monotonic()
            return
        rec["admitted"] = time.monotonic()
        user = q.get("user")
        self.streams_now[user] += 1
        self.streams_max[user] = max(self.streams_max[user], self.streams_now[user])
        holding = False
        try:
            if self.db:
                try:
                    await self.take_connection()
                except Refused as r:
                    rec["db_timeout"] = True
                    rec["refused"] = r.status
                    await send_simple(writer, r.status, "Refused", "busy, try again\n", {"Retry-After": r.retry_after})
                    return
                holding = True
                await self.db_step(self.db["read_ms"])
                if self.db["mode"] == "released":
                    self.pool.release()
                    holding = False
            await self.relay(q, rec, reader, writer)
            if self.db:
                if not holding:
                    try:
                        await self.take_connection()
                    except Refused:
                        rec["db_timeout"] = True
                        return
                    holding = True
                await self.db_step(self.db["write_ms"])
        finally:
            if holding:
                self.pool.release()
            self.streams_now[user] -= 1
            self.admission.release(q, token)
            rec["end"] = time.monotonic()
            close(writer)

    async def relay(self, q, rec, reader, writer):
        params = {"id": q["id"], "tokens": q["tokens"], "interval_ms": q["interval_ms"]}
        up_reader, up_writer, status, _ = await open_get(self.standin, "/generate", params)
        user_left = asyncio.ensure_future(reader.read(1))  # completes when the user closes the connection
        sending = True
        try:
            writer.write(response_head(200, "OK"))
            while True:
                line = await up_reader.readline()
                if not line:
                    rec["upstream_completed"] = True
                    return
                if sending and user_left.done():
                    sending = False
                    rec["user_left"] = time.monotonic()
                    if self.cancel:
                        return  # closing the model connection in finally is the cancel
                if sending:
                    if rec["first_token"] is None:
                        rec["first_token"] = time.monotonic()
                    writer.write(line)
                    try:
                        await writer.drain()
                    except (ConnectionError, OSError):
                        sending = False
                        rec["user_left"] = time.monotonic()
                        if self.cancel:
                            return
        finally:
            user_left.cancel()
            close(up_writer)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=CONFIG["ports"]["app"])
    ap.add_argument("--standin", type=int, default=CONFIG["ports"]["standin"])
    ap.add_argument("--design", required=True)
    args = ap.parse_args()
    raise_fd_limit()
    app = App(json.loads(args.design), args.standin)
    server = await asyncio.start_server(app.handle, HOST, args.port, backlog=1024)
    print(f"app ready on {args.port}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
