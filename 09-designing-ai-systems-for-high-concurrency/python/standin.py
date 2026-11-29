"""The model stand-in: a separate process that streams n tokens per request at a fixed interval. No inference.

Token k is written at start + k × interval (an absolute schedule, so sleep overshoot doesn't accumulate). With --cap N,
at most N generations run at once and the rest wait here, FIFO (asyncio.Semaphore wakes waiters in order). If a write
fails because the caller closed the connection, generation stops: that is what cancelling a call looks like here.

    python standin.py --port 8520 [--cap N]

GET /generate?id=&tokens=&interval_ms=   streams "tok k" lines
GET /stats                               JSON: one record per request, and in-flight samples
"""

import argparse
import asyncio
import json
import time

from common import CONFIG, HOST, close, raise_fd_limit, read_request, response_head, send_simple


class StandIn:
    def __init__(self, cap, sample_s):
        self.slots = asyncio.Semaphore(cap) if cap else None
        self.records = []
        self.tasks = set()
        self.active = 0
        self.samples = []  # (t, generations in progress)
        self.sample_s = sample_s

    async def sampler(self):
        while True:
            self.samples.append((time.monotonic(), self.active))
            await asyncio.sleep(self.sample_s)

    async def handle(self, reader, writer):
        task = asyncio.current_task()  # keep a reference: asyncio's server drops its own when the caller disconnects
        self.tasks.add(task)
        try:
            await self._handle(reader, writer)
        finally:
            self.tasks.discard(task)

    async def _handle(self, reader, writer):
        req = await read_request(reader)
        if req is None:
            close(writer)
            return
        path, q = req
        if path == "/stats":
            await send_simple(writer, 200, "OK", json.dumps({"records": self.records, "samples": self.samples}))
            return
        rec = {
            "id": q.get("id"),
            "arrival": time.monotonic(),
            "start": None,
            "end": None,
            "generated": 0,
            "closed_early": False,
        }
        self.records.append(rec)
        n, interval = int(q["tokens"]), float(q["interval_ms"]) / 1000.0
        if self.slots:
            await self.slots.acquire()
        self.active += 1
        eof = asyncio.ensure_future(reader.read(1))  # completes when the caller closes its side
        try:
            start = rec["start"] = time.monotonic()
            writer.write(response_head(200, "OK"))
            for k in range(1, n + 1):
                delay = start + k * interval - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                if eof.done() or writer.is_closing():  # the caller left: stop before generating token k
                    raise ConnectionResetError("caller left")
                rec["generated"] = k
                writer.write(f"tok {k}\n".encode())
                await writer.drain()
        except (ConnectionError, OSError):
            rec["closed_early"] = True
        finally:
            rec["end"] = time.monotonic()
            eof.cancel()
            self.active -= 1
            if self.slots:
                self.slots.release()
            close(writer)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=CONFIG["ports"]["standin"])
    ap.add_argument("--cap", type=int, default=0)
    ap.add_argument("--sample-ms", type=float, default=20.0)
    args = ap.parse_args()
    raise_fd_limit()
    s = StandIn(args.cap, args.sample_ms / 1000.0)
    server = await asyncio.start_server(s.handle, HOST, args.port, backlog=1024)
    asyncio.get_running_loop().create_task(s.sampler())
    print(f"standin ready on {args.port} cap={args.cap}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
