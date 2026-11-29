"""Unit and contract tests. The stand-in runs 50 times faster here; nothing in this file is a reported result.

    python -m unittest test_demo.py
"""

import asyncio
import socket
import tempfile
import threading
import time
import unittest

import hybrid_snippet
import jobs_api
import pipeline
import standin
import store
import sync_api
import worker
from common import CONFIG, JsonLog, http_json

FAST = 0.02


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://{CONFIG['host']}:{server.server_address[1]}"


class StandInCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.standin = standin.StandIn(CONFIG["model"]["concurrency_cap"], JsonLog(None), time_factor=FAST)
        cls.standin_server = standin.make_server(0, cls.standin)
        pipeline.MODEL_URL = serve(cls.standin_server)

    @classmethod
    def tearDownClass(cls):
        cls.standin_server.shutdown()
        cls.standin_server.server_close()

    def calls(self, run_id):
        return [c for c in self.standin.snapshot()["calls"] if c["run_id"] == run_id]


class TestPipeline(StandInCase):
    def test_call_plan(self):
        docs = {name: d for name, d in pipeline.DOCUMENTS.items()}
        self.assertEqual([pipeline.expected_calls(docs[n]) for n in ("small", "medium", "large")], [4, 8, 27])
        self.assertAlmostEqual(pipeline.expected_work_s(docs["small"]), 0.79)
        self.assertAlmostEqual(pipeline.expected_work_s(docs["medium"]), 2.05)
        self.assertAlmostEqual(pipeline.expected_work_s(docs["large"]), 7.85)

    def test_full_run_counts_calls(self):
        result = pipeline.run_pipeline("large", "t-full")
        self.assertEqual(len(self.calls("t-full")), 27)
        self.assertEqual(result["label"], "billing_dispute")
        self.assertIsNotNone(result["validation"])

    def test_stop_at_step_boundary(self):
        done = []
        with self.assertRaises(pipeline.Stopped) as ctx:
            pipeline.run_pipeline("large", "t-stop", on_step=lambda s, _o: done.append(s),
                                  should_stop=lambda: "cancelled" if "summarize" in done else None)
        self.assertEqual((ctx.exception.reason, ctx.exception.step), ("cancelled", "classify"))
        self.assertEqual(list(ctx.exception.outputs), ["extract", "summarize"])
        self.assertEqual(len(self.calls("t-stop")), 13)

    def test_5xx_is_retried_once_then_fails_the_step(self):
        with self.assertRaises(pipeline.StepFailed) as ctx:
            pipeline.run_pipeline("medium-fault", "t-fault")
        self.assertEqual(ctx.exception.step, "entities")
        chunk2 = [c for c in self.calls("t-fault") if c["step"] == "entities" and c["chunk"] == 2]
        self.assertEqual([c["attempt"] for c in chunk2], [1, 2])
        self.assertEqual(list(ctx.exception.outputs), ["extract", "summarize", "classify"])

    def test_deadline_starts_no_new_attempt(self):
        with self.assertRaises(pipeline.Stopped) as ctx:
            pipeline.run_pipeline("large", "t-deadline", deadline=time.monotonic() + 0.005)
        self.assertEqual(ctx.exception.reason, "deadline_exceeded")
        time.sleep(0.1)
        self.assertEqual(len(self.calls("t-deadline")), 1)

    def test_timeout_without_deadline_is_not_retried(self):
        """No deadline: the call times out after call_timeout_s, the step fails, and no second attempt is sent.
        (Mutation-checked: with timeouts made retryable, this test fails.)"""
        saved = pipeline.CONFIG["pipeline"]["call_timeout_s"]
        pipeline.CONFIG["pipeline"]["call_timeout_s"] = 0.0005  # far shorter than the stand-in's extract call
        try:
            with self.assertRaises(pipeline.StepFailed) as ctx:
                pipeline.run_pipeline("large", "t-timeout")
        finally:
            pipeline.CONFIG["pipeline"]["call_timeout_s"] = saved
        self.assertEqual(ctx.exception.step, "extract")
        time.sleep(0.1)
        self.assertEqual([c["attempt"] for c in self.calls("t-timeout")], [1])


class TestJobContract(StandInCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = f"{self.tmp.name}/jobs.db"
        store.connect(self.db).close()
        self.servers = []

    def tearDown(self):
        for s in self.servers:
            s.shutdown()
            s.server_close()
        self.tmp.cleanup()

    def api(self, **overrides):
        server = jobs_api.make_server(0, self.db, "worker", dict(CONFIG["jobs"], **overrides))
        self.servers.append(server)
        return serve(server)

    def wait_terminal(self, base, location, timeout=5.0):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            code, _, body = http_json("GET", base + location)
            if code != 200 or body["status"] in store.TERMINAL:
                return code, body
            time.sleep(0.02)
        self.fail("job never finished")

    def test_unknown_job_is_404(self):
        self.assertEqual(http_json("GET", self.api() + "/jobs/nope")[0], 404)

    def test_running_job_has_retry_after_and_result_appears(self):
        base = self.api()
        stop = worker.start(self.db, 1)
        try:
            code, hdrs, body = http_json("POST", base + "/jobs", {"document_id": "large"})
            self.assertEqual((code, hdrs["Location"], hdrs["Retry-After"]), (202, f"/jobs/{body['job_id']}", "1"))
            time.sleep(0.05)
            code, hdrs, status = http_json("GET", base + hdrs["Location"])
            self.assertEqual((code, status["status"], hdrs.get("Retry-After")), (200, "running", "1"))
            code, final = self.wait_terminal(base, f"/jobs/{body['job_id']}")
            self.assertEqual((final["status"], final["progress"]["steps_done"]), ("succeeded", 5))
            self.assertIn("result", final)
        finally:
            stop.set()

    def test_expired_result_is_410(self):
        base = self.api(result_retention_s=0)
        stop = worker.start(self.db, 1)
        try:
            _, hdrs, _ = http_json("POST", base + "/jobs", {"document_id": "small"})
            code, _ = self.wait_terminal(base, hdrs["Location"])
            self.assertEqual(code, 410)
        finally:
            stop.set()

    def test_idempotency_key(self):
        base = self.api()
        key = {"Idempotency-Key": "k1"}
        first = http_json("POST", base + "/jobs", {"document_id": "small"}, key)
        again = http_json("POST", base + "/jobs", {"document_id": "small"}, key)
        other = http_json("POST", base + "/jobs", {"document_id": "medium"}, key)
        self.assertEqual((first[0], again[0], other[0]), (202, 202, 422))
        self.assertEqual(first[1]["Location"], again[1]["Location"])
        self.assertTrue(again[2]["duplicate"])

    def test_admission_429_and_duplicate_still_answered(self):
        base = self.api(queue_cap=1)  # no worker: the first job stays queued
        key = {"Idempotency-Key": "k2"}
        first = http_json("POST", base + "/jobs", {"document_id": "small"}, key)
        refused = http_json("POST", base + "/jobs", {"document_id": "small"})
        duplicate = http_json("POST", base + "/jobs", {"document_id": "small"}, key)
        self.assertEqual((first[0], refused[0], refused[1]["Retry-After"], duplicate[0]), (202, 429, "1", 202))
        conn = store.connect(self.db)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)

    def test_cancel_queued_and_finished(self):
        base = self.api()  # no worker
        _, hdrs, _ = http_json("POST", base + "/jobs", {"document_id": "small"})
        code, _, body = http_json("DELETE", base + hdrs["Location"])
        self.assertEqual((code, body["status"]), (202, "cancelled"))
        code, _, body = http_json("DELETE", base + hdrs["Location"])
        self.assertEqual((code, body["status"]), (409, "cancelled"))

    def test_hybrid_wait(self):
        base = self.api()
        stop = worker.start(self.db, 1)
        try:
            code, _, body = http_json("POST", base + "/jobs?wait=2", {"document_id": "small"})
            self.assertEqual((code, body["status"]), (200, "succeeded"))
            code, hdrs, body = http_json("POST", base + "/jobs?wait=0.01", {"document_id": "large"})
            self.assertEqual(code, 202)
            self.assertIn("Location", hdrs)
            self.assertNotIn(body["status"], store.TERMINAL)  # a 202 never reports a finished job
        finally:
            stop.set()

    def test_inprocess_job_cancelled_while_queued_never_runs(self):
        conn = store.connect(self.db)
        _, job = store.submit(conn, document_id="small", key=None, body_hash="h", steps_total=4, cap=10,
                              executor="inprocess")
        self.assertEqual(store.request_cancel(conn, job["id"]), ("queued", "cancelled"))
        jobs_api.start_inprocess(self.db, job)
        time.sleep(0.3)
        self.assertEqual(store.get(conn, job["id"])["status"], "cancelled")
        self.assertEqual(self.calls(job["id"]), [])

    def test_finish_never_overwrites_a_finished_job(self):
        conn = store.connect(self.db)
        _, job = store.submit(conn, document_id="small", key=None, body_hash="h", steps_total=4, cap=10,
                              executor="worker")
        store.request_cancel(conn, job["id"])
        self.assertFalse(store.finish(conn, job["id"], "succeeded", result={"x": 1}))
        self.assertEqual(store.get(conn, job["id"])["status"], "cancelled")

    def test_invalid_wait_is_400_and_stores_nothing(self):
        base = self.api()
        for bad in ("abc", "-1", "nan", "inf", "1e9"):
            self.assertEqual(http_json("POST", base + f"/jobs?wait={bad}", {"document_id": "small"})[0], 400)
        conn = store.connect(self.db)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)

    def test_hybrid_rereads_the_job_after_the_wait(self):
        """The wait loop checks once, then sleeps past the wait (worker_poll_s = 1.0); the job finishes meanwhile.
        The answer must come from the re-read: 200 with the final state, not a 202."""
        base = self.api(worker_poll_s=1.0)
        stop = worker.start(self.db, 1)
        try:
            code, _, body = http_json("POST", base + "/jobs?wait=0.5", {"document_id": "small"})
            self.assertEqual((code, body["status"]), (200, "succeeded"))
        finally:
            stop.set()

    def test_lost_model_connection_fails_the_step(self):
        """A model server that reads the request and closes the connection without answering."""
        listener = socket.create_server((CONFIG["host"], 0))
        port = listener.getsockname()[1]

        def drop():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                conn.recv(65536)
                conn.close()
        threading.Thread(target=drop, daemon=True).start()
        saved = pipeline.MODEL_URL
        pipeline.MODEL_URL = f"http://{CONFIG['host']}:{port}"
        server = sync_api.make_server(0, JsonLog(None))
        base = serve(server)  # started before any assertion, so tearDown's shutdown() can't block
        self.servers.append(server)
        try:
            with self.assertRaises(pipeline.StepFailed) as ctx:
                pipeline.run_pipeline("small", "t-lost")
            self.assertEqual(ctx.exception.step, "extract")
            code, _, body = http_json("POST", base + "/analyze", {"document_id": "small"})
            self.assertEqual((code, body["error"], body["failed_step"]), (502, "step_failed", "extract"))
        finally:
            pipeline.MODEL_URL = saved
            listener.close()

    def test_job_deadline(self):
        conn = store.connect(self.db)
        _, job = store.submit(conn, document_id="small", key=None, body_hash="h", steps_total=4, cap=10,
                              executor="worker")
        job = store.claim(conn)
        worker.run_job(conn, job, max_runtime_s=0)
        row = store.get(conn, job["id"])
        self.assertEqual((row["status"], row["error"], row["failed_step"]), ("failed", "deadline_exceeded", "extract"))


class TestAsyncAwaitIsNotABackgroundJob(unittest.TestCase):
    """An async def handler that awaits the work still holds its caller until the work is done. What it changes is
    how many waiting callers one thread can hold, not how long each one waits."""

    def test_caller_waits_for_the_whole_pipeline(self):
        work_s = 0.3

        async def handle(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            await asyncio.sleep(work_s)  # the awaited pipeline
            writer.write(b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nok")
            await writer.drain()
            writer.close()

        async def client(port):
            t0 = time.monotonic()
            reader, writer = await asyncio.open_connection(CONFIG["host"], port)
            writer.write(b"POST /analyze HTTP/1.0\r\n\r\n")
            await writer.drain()
            await reader.read()
            writer.close()
            return time.monotonic() - t0

        async def main():
            server = await asyncio.start_server(handle, CONFIG["host"], 0)
            port = server.sockets[0].getsockname()[1]
            waits = await asyncio.gather(*(client(port) for _ in range(5)))
            server.close()
            return waits

        waits = asyncio.run(main())
        self.assertTrue(all(w >= work_s for w in waits), waits)  # every caller waited for the work
        self.assertLess(max(waits), 2 * work_s, waits)            # and one thread held all five at once


class TestHybridSnippet(unittest.TestCase):
    def test_three_behaviours(self):
        async def main():
            async def quick():
                await asyncio.sleep(0.02)
                return "brief"

            async def slow():
                await asyncio.sleep(0.3)
                return "brief"

            async def broken():
                raise RuntimeError("model unavailable")

            inline = await hybrid_snippet.submit(quick, wait_seconds=0.2)
            accepted = await hybrid_snippet.submit(slow, wait_seconds=0.05)
            job_id = accepted[1]["Location"].rsplit("/", 1)[1]
            running = hybrid_snippet.JOBS[job_id]["status"]
            await asyncio.sleep(0.4)
            failed = await hybrid_snippet.submit(broken, wait_seconds=0.2)
            return inline, accepted, running, hybrid_snippet.JOBS[job_id]["status"], failed

        inline, accepted, running, later, failed = asyncio.run(main())
        self.assertEqual(inline, (200, {"result": "brief"}))
        self.assertEqual((accepted[0], accepted[1]["Retry-After"], running, later), (202, "5", "running", "succeeded"))
        self.assertEqual(failed, (500, {"error": "model unavailable"}))


if __name__ == "__main__":
    unittest.main()

