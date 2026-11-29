"""Unit tests: python -m unittest test_demo -v"""

import asyncio
import subprocess
import sys
import time
import unittest
from pathlib import Path

import app as app_module
import sim
from common import get_json, open_get, percentile, read_request

PY = Path(__file__).resolve().parent


class Helpers(unittest.TestCase):
    def test_percentile_nearest_rank(self):
        self.assertEqual(percentile([1, 2, 3, 4], 0.5), 2)
        self.assertEqual(percentile(list(range(1, 101)), 0.95), 95)
        self.assertIsNone(percentile([], 0.5))

    def test_read_request(self):
        async def go():
            r = asyncio.StreamReader()
            r.feed_data(b"GET /chat?id=x&user=u_1 HTTP/1.1\r\nHost: h\r\n\r\n")
            return await read_request(r)

        self.assertEqual(asyncio.run(go()), ("/chat", {"id": "x", "user": "u_1"}))


class Admission(unittest.TestCase):
    def test_per_user_stream_cap_and_bucket(self):
        async def go():
            pu = app_module.PerUser(2, 480, 0, 200, 40, 1)  # room for two requests, no refill
            q = {"user": "svc_sync"}
            await pu.admit(q)
            await pu.admit(q)
            with self.assertRaises(app_module.Refused):  # third stream at once
                await pu.admit(q)
            pu.release(q, True)
            with self.assertRaises(app_module.Refused):  # a slot is free, but the bucket is empty
                await pu.admit(q)

        asyncio.run(go())

    def test_priority_keeps_slots_for_live_turns(self):
        async def go():
            p = app_module.Priority(10, 1.0, 7, 30)
            live, bg = {"priority": "live"}, {"priority": "background"}
            for _ in range(7):
                await p.admit(live)
            with self.assertRaises(app_module.Refused):  # 7 in flight: background refused at once
                await p.admit(bg)
            for _ in range(3):
                await p.admit(live)
            waiter = asyncio.ensure_future(p.admit(live))  # 10 in flight: a live turn waits
            await asyncio.sleep(0.01)
            self.assertFalse(waiter.done())
            p.release(live, True)  # the freed slot goes to the waiting live turn
            self.assertTrue(await waiter)
            self.assertEqual(p.in_flight, 10)

        asyncio.run(go())

    def test_bounded_refuses_after_max_wait(self):
        async def go():
            b = app_module.Bounded(1, 0.05, 5)
            await b.admit({})
            t0 = time.monotonic()
            with self.assertRaises(app_module.Refused):
                await b.admit({})
            return time.monotonic() - t0

        self.assertGreaterEqual(asyncio.run(go()), 0.05)


class Simulations(unittest.TestCase):
    def test_h7_close_to_arithmetic(self):
        r = sim.h7()
        self.assertAlmostEqual(r["wait_all"]["slow_share"], 1 - 0.95**5, delta=0.005)
        self.assertLess(sim.h7(correlated=True)["wait_all"]["slow_share"], 0.06)

    def test_h8_deterministic(self):
        self.assertEqual(sim.h8("ramped"), sim.h8("ramped"))
        self.assertEqual(sim.h8("release_all")["backlog_left"], 0)


class EndToEnd(unittest.TestCase):
    """Starts the stand-in on port 8529 and checks that closing the connection stops generation."""

    def test_disconnect_stops_generation(self):
        p = subprocess.Popen([sys.executable, "-u", "standin.py", "--port", "8529"], cwd=PY, stdout=subprocess.DEVNULL)
        try:
            time.sleep(0.5)

            async def go():
                reader, writer, status, _ = await open_get(
                    8529, "/generate", {"id": "t", "tokens": 40, "interval_ms": 10}
                )
                for _ in range(3):
                    await reader.readline()
                writer.close()
                await asyncio.sleep(0.2)
                return status, await get_json(8529, "/stats")

            status, stats = asyncio.run(go())
            self.assertEqual(status, 200)
            self.assertLessEqual(stats["records"][0]["generated"], 6)
            self.assertTrue(stats["records"][0]["closed_early"])
        finally:
            p.terminate()
            p.wait()


if __name__ == "__main__":
    unittest.main()
