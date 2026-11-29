"""Unit and contract tests. Everything runs in this process on free ports; the stand-in runs 50 times faster and
the lease is short. Nothing in this file is a reported result.

    python -m unittest test_demo.py
"""

import http.client
import json
import pathlib
import tempfile
import threading
import time
import unittest
from unittest import mock

import broker as broker_mod
import jobs_api
import pipeline
import reconciler as reconciler_mod
import standin
import store
import worker as worker_mod
from common import CONFIG, JsonLog, canonical_hash, http_json

FAST = 0.02
QUEUE, DLQ = CONFIG["broker"]["queue"], CONFIG["broker"]["dead_letter_queue"]
WCFG = {
    "threads": 1,
    "poll_s": 0.01,
    "heartbeat_every_s": 0.05,
    "heartbeat_extend_to_s": 0.3,
    "transient_default_delay_s": 0.05,
}


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://{CONFIG['host']}:{server.server_address[1]}"


def wait_for(fn, timeout=5.0, interval=0.01):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    return None


class Case(unittest.TestCase):
    """A stand-in shared by every test; a fresh broker, job database and API per test."""

    @classmethod
    def setUpClass(cls):
        cls.standin = standin.StandIn(CONFIG["model"]["concurrency_cap"], JsonLog(None), time_factor=FAST)
        cls.standin_server = standin.make_server(0, cls.standin)
        pipeline.MODEL_URL = serve(cls.standin_server)

    @classmethod
    def tearDownClass(cls):
        cls.standin_server.shutdown()
        cls.standin_server.server_close()

    def setUp(self, vt: float = 0.3, max_receives: int = 3, queue_cap: int = 12):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.db = str(self.dir / "jobs.db")
        store.connect(self.db).close()
        self.broker = broker_mod.Broker(
            str(self.dir / "queue.db"),
            JsonLog(None),
            visibility_timeout_s=vt,
            max_receives=max_receives,
            queue=QUEUE,
            dead_letter_queue=DLQ,
        )
        self.broker_server = broker_mod.make_server(0, self.broker)
        self.broker_url = serve(self.broker_server)
        self.api_server = jobs_api.make_server(
            0, self.db, self.broker_url, jobs_cfg={**CONFIG["jobs"], "queue_cap": queue_cap}
        )
        self.api = serve(self.api_server)
        self.stops: list[threading.Event] = []
        self.conn = store.connect(self.db)

    def tearDown(self):
        for s in self.stops:
            s.set()
        time.sleep(0.05)
        for srv in (self.api_server, self.broker_server):
            srv.shutdown()
            srv.server_close()
        self.conn.close()
        self.tmp.cleanup()

    def submit(self, doc="small", key=None):
        return http_json("POST", self.api + "/jobs", {"document_id": doc}, {"Idempotency-Key": key} if key else None)

    def worker(self, name="W1", **kw) -> worker_mod.Worker:
        return worker_mod.Worker(name, self.db, self.broker_url, cfg=WCFG, **kw)

    def run_workers(self, *workers):
        stop = worker_mod.start(list(workers))
        self.stops.append(stop)
        return stop

    def job(self, job_id):
        return store.get(self.conn, job_id)

    def calls(self, job_id):
        return [c for c in self.standin.snapshot()["calls"] if c["run_id"].startswith(job_id + ".e")]

    def terminal(self, job_id, timeout=5.0):
        return wait_for(lambda: self.job(job_id)["status"] in store.TERMINAL, timeout)


class TestSubmission(Case):
    def test_submit_creates_a_job_and_one_message(self):
        status, hdrs, body = self.submit()
        self.assertEqual(status, 202)
        self.assertEqual(hdrs["Location"], f"/jobs/{body['job_id']}")
        self.assertEqual(hdrs["Retry-After"], str(CONFIG["jobs"]["retry_after_s"]))
        self.assertEqual(self.job(body["job_id"])["status"], "queued")
        self.assertEqual(self.broker.stats(QUEUE)["total"], 1)
        status, hdrs, view = http_json("GET", f"{self.api}/jobs/{body['job_id']}")
        self.assertEqual((status, view["status"], hdrs.get("Retry-After")), (200, "queued", "1"))

    def test_idempotency_key(self):
        a = self.submit(key="k1")
        b = self.submit(key="k1")
        self.assertEqual(a[2]["job_id"], b[2]["job_id"])
        self.assertTrue(b[2]["duplicate"])
        self.assertEqual(self.broker.stats(QUEUE)["total"], 1)  # the duplicate sends nothing
        self.assertEqual(self.submit("medium", key="k1")[0], 422)

    def test_unknown_job_is_404(self):
        self.assertEqual(http_json("GET", f"{self.api}/jobs/nope")[0], 404)

    def test_failed_send_marks_the_job_and_answers_503(self):
        api = jobs_api.make_server(0, self.db, "http://127.0.0.1:9")  # nothing listens on port 9
        url = serve(api)
        try:
            status, _, body = http_json("POST", url + "/jobs", {"document_id": "small"})
            self.assertEqual(status, 503)
            job = self.job(body["job_id"])
            self.assertEqual((job["status"], job["failure_kind"]), ("failed", "enqueue_failed"))
        finally:
            api.shutdown()
            api.server_close()

    def test_producer_window_retry_returns_a_job_that_never_runs(self):
        # The row exists (as if the API died after the insert and before the send); the retry is a duplicate.
        outcome, job = store.submit(
            self.conn,
            document_id="small",
            key="k-window",
            steps_total=4,
            cap=12,
            body_hash=canonical_hash({"document_id": "small"}),
        )
        self.assertEqual(outcome, "created")
        self.run_workers(self.worker())
        status, _, body = self.submit(key="k-window")
        self.assertEqual((status, body["job_id"], body["duplicate"]), (202, job["id"], True))
        time.sleep(0.3)
        self.assertEqual(self.job(job["id"])["status"], "queued")
        self.assertEqual(self.broker.stats(QUEUE)["total"], 0)
        self.assertEqual(self.job(job["id"])["deliveries"], 0)


class TestAdmission(Case):
    def setUp(self):
        super().setUp(queue_cap=2)

    def test_429_at_the_cap_creates_nothing(self):
        self.assertEqual([self.submit()[0] for _ in range(3)], [202, 202, 429])
        self.assertEqual(self.broker.stats(QUEUE)["total"], 2)


class TestBroker(Case):
    def setUp(self):
        super().setUp(vt=0.2, max_receives=2)

    def test_lease_expiry_and_redelivery(self):
        mid = self.broker.send(QUEUE, "m")
        first = self.broker.receive(QUEUE)
        self.assertIsNone(self.broker.receive(QUEUE))  # leased
        time.sleep(0.25)
        second = self.broker.receive(QUEUE)
        self.assertEqual((second["message_id"], second["receive_count"]), (mid, 2))
        self.assertNotEqual(first["receipt"], second["receipt"])

    def test_only_the_current_receipt_extends_or_deletes(self):
        self.broker.send(QUEUE, "m")
        first = self.broker.receive(QUEUE)
        time.sleep(0.25)
        second = self.broker.receive(QUEUE)
        self.assertEqual(self.broker.change_visibility(QUEUE, first["message_id"], first["receipt"], 1)[0], 409)
        self.assertEqual(self.broker.delete(QUEUE, first["message_id"], first["receipt"]), (409, "receipt_not_current"))
        self.assertEqual(self.broker.delete(QUEUE, second["message_id"], second["receipt"])[0], 200)
        self.assertEqual(self.broker.delete(QUEUE, second["message_id"], second["receipt"]), (404, "message_not_found"))

    def test_visibility_can_be_shortened_to_retry_sooner(self):
        self.broker.send(QUEUE, "m")
        m = self.broker.receive(QUEUE)
        self.assertEqual(self.broker.change_visibility(QUEUE, m["message_id"], m["receipt"], 0)[0], 200)
        self.assertIsNotNone(self.broker.receive(QUEUE))

    def test_moves_to_the_dead_letter_queue_after_max_receives(self):
        self.broker.send(QUEUE, "m")
        for _ in range(2):
            self.assertIsNotNone(self.broker.receive(QUEUE, 0.01))
            time.sleep(0.02)
        self.assertIsNone(self.broker.receive(QUEUE))  # the third attempt moves it instead
        dead = self.broker.receive(DLQ)
        self.assertEqual((dead["body"], dead["source_receive_count"]), ("m", 2))

    def test_no_limit_means_no_dead_letter_queue(self):
        b = broker_mod.Broker(
            str(self.dir / "q2.db"),
            JsonLog(None),
            visibility_timeout_s=0.01,
            max_receives=0,
            queue=QUEUE,
            dead_letter_queue=DLQ,
        )
        b.send(QUEUE, "m")
        for i in range(5):
            self.assertEqual(b.receive(QUEUE)["receive_count"], i + 1)
            time.sleep(0.02)

    def test_concurrent_receivers_never_hold_the_same_message(self):
        for i in range(30):
            self.broker.send(QUEUE, str(i))
        got, lock = [], threading.Lock()

        def drain():
            while True:
                m = self.broker.receive(QUEUE, 10)
                if m is None:
                    return
                with lock:
                    got.append(m["body"])

        threads = [threading.Thread(target=drain) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(got, key=int), [str(i) for i in range(30)])


class TestWorker(Case):
    def test_a_worker_consumes_stores_then_acknowledges(self):
        self.run_workers(self.worker())
        job_id = self.submit()[2]["job_id"]
        self.assertTrue(self.terminal(job_id))
        job = self.job(job_id)
        self.assertEqual((job["status"], job["attempts"], job["result_execution"]), ("succeeded", 1, 1))
        self.assertEqual(len(self.calls(job_id)), 4)
        self.assertTrue(wait_for(lambda: self.broker.stats(QUEUE)["total"] == 0))
        path = [
            r["to_status"]
            for r in self.conn.execute("SELECT to_status FROM transitions WHERE job_id = ? ORDER BY t", (job_id,))
        ]
        self.assertEqual(path, ["queued", "running", "succeeded"])

    def test_several_jobs_several_workers(self):
        self.run_workers(self.worker("W1"), self.worker("W2"), self.worker("W3"))
        ids = [self.submit("medium")[2]["job_id"] for _ in range(6)]
        for j in ids:
            self.assertTrue(self.terminal(j))
        rows = self.conn.execute("SELECT job_id, worker FROM deliveries").fetchall()
        self.assertEqual(sorted(r["job_id"] for r in rows), sorted(ids))  # one delivery each
        self.assertGreaterEqual(len({r["worker"] for r in rows}), 2)

    def test_no_calls_while_no_worker_runs(self):
        ids = [self.submit()[2]["job_id"] for _ in range(3)]
        time.sleep(0.3)
        self.assertEqual({self.job(j)["status"] for j in ids}, {"queued"})
        self.assertEqual(self.broker.stats(QUEUE)["visible"], 3)
        self.assertEqual(sum(len(self.calls(j)) for j in ids), 0)
        self.run_workers(self.worker())
        for j in ids:
            self.assertTrue(self.terminal(j))

    def test_transient_failure_is_retried_after_the_delay(self):
        self.run_workers(self.worker())
        job_id = self.submit("rate-limited")[2]["job_id"]
        self.assertTrue(self.terminal(job_id, timeout=5))
        job = self.job(job_id)
        self.assertEqual((job["status"], job["attempts"], job["last_error_kind"]), ("succeeded", 2, "transient"))
        outcomes = [r["outcome"] for r in self.conn.execute("SELECT outcome FROM deliveries ORDER BY id")]
        self.assertEqual(outcomes, ["retry_delayed", "executed"])

    def test_permanent_failure_is_acknowledged_at_once(self):
        self.run_workers(self.worker())
        job_id = self.submit("oversized")[2]["job_id"]
        self.assertTrue(self.terminal(job_id))
        job = self.job(job_id)
        self.assertEqual((job["status"], job["failure_kind"], job["attempts"]), ("failed", "permanent", 1))
        self.assertTrue(wait_for(lambda: self.broker.stats(QUEUE)["total"] == 0))

    def test_redelivery_of_a_finished_job_makes_no_model_call(self):
        self.run_workers(self.worker())
        job_id = self.submit()[2]["job_id"]
        self.assertTrue(self.terminal(job_id))
        before = len(self.calls(job_id))
        self.broker.send(QUEUE, json.dumps({"job_id": job_id}))  # the same job delivered again
        self.assertTrue(
            wait_for(
                lambda: (
                    self.job(job_id)["deliveries"] == 2
                    and self.conn.execute("SELECT outcome FROM deliveries ORDER BY id DESC LIMIT 1").fetchone()[
                        "outcome"
                    ]
                )
            )
        )
        last = self.conn.execute("SELECT outcome FROM deliveries ORDER BY id DESC LIMIT 1").fetchone()["outcome"]
        self.assertEqual((last, len(self.calls(job_id)), self.job(job_id)["attempts"]), ("already_done", before, 1))

    def test_superseded_execution_stops_before_its_next_call(self):
        job_id = self.submit("large")[2]["job_id"]
        msg = self.broker.receive(QUEUE, 30)
        w = self.worker(heartbeat=False)
        out = []
        t = threading.Thread(target=lambda: out.append(w.handle(store.connect(self.db), msg)))
        t.start()
        wait_for(lambda: len(self.calls(job_id)) >= 3)
        store.claim(self.conn, job_id, "other", conditional=True)  # someone else now owns the job
        t.join(5)
        self.assertEqual(out, ["superseded"])
        self.assertLess(len(self.calls(job_id)), 27)

    def test_cancelled_while_queued_is_acknowledged_without_executing(self):
        job_id = self.submit()[2]["job_id"]
        self.assertEqual(http_json("DELETE", f"{self.api}/jobs/{job_id}")[2]["status"], "cancelled")
        self.run_workers(self.worker())
        self.assertTrue(wait_for(lambda: self.broker.stats(QUEUE)["total"] == 0))
        self.assertEqual((self.job(job_id)["status"], len(self.calls(job_id))), ("cancelled", 0))


class TestLease(Case):
    def setUp(self):
        super().setUp(vt=0.2)

    def test_heartbeat_keeps_the_message_invisible_and_a_lost_lease_is_noticed(self):
        self.broker.send(QUEUE, "m")
        m = self.broker.receive(QUEUE)
        w = worker_mod.Worker(
            "W1", self.db, self.broker_url, cfg={**WCFG, "heartbeat_every_s": 0.05, "heartbeat_extend_to_s": 0.2}
        )
        stop, lost = threading.Event(), threading.Event()
        beat = threading.Thread(target=w._beat, args=(m, "j", stop, lost))
        beat.start()
        time.sleep(0.5)
        self.assertIsNone(self.broker.receive(QUEUE))  # still leased, long after 0.2 s
        stop.set()
        beat.join()
        time.sleep(0.25)
        self.assertIsNotNone(self.broker.receive(QUEUE))  # someone else has it now
        stop2 = threading.Event()
        threading.Thread(target=w._beat, args=(m, "j", stop2, lost), daemon=True).start()
        self.assertTrue(wait_for(lost.is_set, 1))
        stop2.set()


class TestStoreAndReconciler(Case):
    def new_job(self):
        return store.submit(self.conn, document_id="small", key=None, body_hash="h", steps_total=4, cap=12)[1]["id"]

    def test_a_stale_version_cannot_write(self):
        j = self.new_job()
        e1, v1 = store.claim(self.conn, j, "A", conditional=True)
        e2, v2 = store.claim(self.conn, j, "B", conditional=True)
        self.assertFalse(store.complete(self.conn, j, {"r": 1}, actor="A", execution=e1, version=v1))
        self.assertTrue(store.complete(self.conn, j, {"r": 2}, actor="B", execution=e2, version=v2))
        writes = [(r["actor"], r["accepted"]) for r in self.conn.execute("SELECT * FROM writes ORDER BY t")]
        self.assertEqual(writes, [("A", 0), ("B", 1)])

    def test_the_naive_consumer_overwrites(self):
        j = self.new_job()
        e1, v1 = store.claim(self.conn, j, "A", conditional=False)
        self.assertTrue(store.complete(self.conn, j, {"r": 1}, actor="A", execution=e1, version=v1, conditional=False))
        self.assertIsNone(
            store.claim(self.conn, j, "C", conditional=True)
        )  # the idempotent claim refuses a finished job
        e2, v2 = store.claim(self.conn, j, "B", conditional=False)  # the naive one takes it: succeeded -> running
        self.assertEqual(self.job(j)["status"], "running")
        self.assertTrue(store.complete(self.conn, j, {"r": 2}, actor="B", execution=e2, version=v2, conditional=False))
        self.assertTrue(store.complete(self.conn, j, {"r": 3}, actor="A", execution=e1, version=v1, conditional=False))
        self.assertEqual(self.job(j)["result"], {"r": 3})  # a stale execution's write, accepted

    def test_reconciler_fails_a_live_job_and_leaves_a_finished_one(self):
        live, done = self.new_job(), self.new_job()
        e, v = store.claim(self.conn, done, "A", conditional=True)
        store.complete(self.conn, done, {"r": 1}, actor="A", execution=e, version=v)
        self.assertEqual(store.reconcile_dead_letter(self.conn, "m1", live, 3), "failed")
        self.assertEqual(store.reconcile_dead_letter(self.conn, "m1", live, 3), "duplicate")
        self.assertEqual(store.reconcile_dead_letter(self.conn, "m2", done, 3), "left_terminal")
        self.assertEqual((self.job(live)["status"], self.job(live)["failure_kind"]), ("failed", "dead_lettered"))
        self.assertEqual(self.job(done)["status"], "succeeded")


class TestPoison(Case):
    def setUp(self):
        super().setUp(vt=0.1, max_receives=2)

    def test_poison_goes_to_the_dead_letter_queue_and_the_job_is_failed(self):
        self.run_workers(self.worker(heartbeat=False))
        rec = reconciler_mod.Reconciler(self.db, self.broker_url, poll_s=0.01)
        stop = threading.Event()
        self.stops.append(stop)
        threading.Thread(target=rec.loop, args=(stop,), daemon=True).start()
        job_id = self.submit("poison")[2]["job_id"]
        self.assertTrue(self.terminal(job_id, timeout=5))
        job = self.job(job_id)
        self.assertEqual((job["status"], job["failure_kind"], job["attempts"]), ("failed", "dead_lettered", 2))
        self.assertTrue(job["last_error"].startswith("OutputInvalid"))
        row = self.conn.execute("SELECT * FROM dead_letters WHERE job_id = ?", (job_id,)).fetchone()
        self.assertEqual((row["source_receive_count"], row["deliveries"]), (2, 2))


class TestAddendum2(Case):
    """The tests added by PROTOCOL-ADDENDUM-2.md: guards the review's mutations showed no unit test caught (M06,
    M17, M18, M19, M20, M22, M25), and the cancellation and submission defects D1-D5."""

    def take(self, doc="small", vt=30.0):
        job_id = self.submit(doc)[2]["job_id"]
        return job_id, self.broker.receive(QUEUE, vt)

    def handle(self, msg, fake=None, **kw):
        w = self.worker(**{"heartbeat": False, **kw})
        if fake is None:
            return w.handle(store.connect(self.db), msg)
        with mock.patch.object(worker_mod, "run_pipeline", fake):
            return w.handle(store.connect(self.db), msg)

    def supersede(self, job_id):
        store.claim(store.connect(self.db), job_id, "other", conditional=True)

    def path(self, job_id):
        return [
            r["to_status"]
            for r in self.conn.execute("SELECT to_status FROM transitions WHERE job_id = ? ORDER BY t", (job_id,))
        ]

    def test_the_result_is_stored_before_the_message_is_deleted(self):  # M18
        job_id, msg = self.take()
        seen, original = [], store.complete

        def complete(*a, **kw):
            seen.append(self.broker.stats(QUEUE)["total"])
            return original(*a, **kw)

        with mock.patch.object(store, "complete", complete):
            self.assertEqual(self.handle(msg, lambda *a, **kw: {"r": 1}), "executed")
        self.assertEqual(seen, [1])  # the message still existed when the result was written
        self.assertEqual(self.broker.stats(QUEUE)["total"], 0)

    def test_a_stale_final_write_is_refused(self):  # M19
        job_id, msg = self.take()

        def run(*a, **kw):
            self.supersede(job_id)  # another worker claims the job during the last call
            return {"r": "stale"}

        self.assertEqual(self.handle(msg, run), "write_refused")
        self.assertIsNone(self.job(job_id)["result"])
        self.assertEqual(self.broker.stats(QUEUE)["total"], 1)  # the stale worker acknowledged nothing

    def test_stale_step_writes_change_nothing(self):  # M20
        job_id, msg = self.take()

        def run(document_id, run_id, *, before_call, on_start, on_step):
            self.supersede(job_id)
            on_start("summarize")
            on_step("summarize", {"stale": True})
            raise pipeline.Stopped("superseded", "entities", {})

        self.assertEqual(self.handle(msg, run), "superseded")
        steps = self.conn.execute("SELECT COUNT(*) FROM steps WHERE job_id = ?", (job_id,)).fetchone()[0]
        self.assertEqual((steps, self.job(job_id)["current_step"]), (0, None))

    def test_a_stale_requeue_is_refused(self):  # M25
        job_id, msg = self.take()

        def run(*a, **kw):
            self.supersede(job_id)
            raise pipeline.TransientFailure("extract", "429", 0.05)

        self.assertEqual(self.handle(msg, run), "write_refused")
        job = self.job(job_id)
        self.assertEqual((job["status"], job["owner"]), ("running", "other"))
        self.assertNotIn("queued", self.path(job_id)[1:])

    def test_a_transient_failure_delays_the_retry(self):  # M17
        job_id, msg = self.take()

        def run(*a, **kw):
            raise pipeline.TransientFailure("extract", "429", 0.4)

        self.assertEqual(self.handle(msg, run), "retry_delayed")
        self.assertIsNone(self.broker.receive(QUEUE))  # hidden for the delay
        self.assertIsNotNone(wait_for(lambda: self.broker.receive(QUEUE), 1.0, 0.02))  # back after it, not 30 s

    def test_a_lost_lease_alone_stops_the_work(self):  # M06: ack early with the heartbeat on
        job_id, msg = self.take("large")
        self.assertEqual(self.handle(msg, ack="early", heartbeat=True), "lease_lost")
        self.assertLess(len(self.calls(job_id)), 27)

    def test_a_redelivery_of_a_finished_job_is_acknowledged(self):  # M22
        job_id, msg = self.take()
        self.assertEqual(self.handle(msg), "executed")
        self.broker.send(QUEUE, json.dumps({"job_id": job_id}))
        self.assertEqual(self.handle(self.broker.receive(QUEUE, 30)), "already_done")
        self.assertEqual(self.broker.stats(QUEUE)["total"], 0)

    def test_d1_a_cancel_whose_owner_died_is_finished_by_the_next_worker(self):
        job_id, _ = self.take("large", vt=0.1)
        store.claim(self.conn, job_id, "W-dead", conditional=True)  # the owner claims, then dies
        self.assertEqual(http_json("DELETE", f"{self.api}/jobs/{job_id}")[2]["status"], "cancel_requested")
        msg = wait_for(lambda: self.broker.receive(QUEUE, 30), 1.0)  # its lease expired: redelivered
        self.assertEqual(self.handle(msg), "cancelled")
        job = self.job(job_id)
        self.assertEqual((job["status"], job["attempts"]), ("cancelled", 1))
        self.assertEqual(self.path(job_id), ["queued", "running", "cancel_requested", "cancelled"])
        self.assertEqual(self.broker.stats(QUEUE)["total"], 0)
        self.assertEqual(http_json("DELETE", f"{self.api}/jobs/{job_id}")[0], 409)
        self.assertEqual(len(self.calls(job_id)), 0)

    def test_d2_a_failed_call_does_not_undo_a_cancel(self):
        for failure in (pipeline.TransientFailure("extract", "429", 0.05), ValueError("malformed label")):
            with self.subTest(failure=type(failure).__name__):
                job_id, msg = self.take()

                def run(*a, job_id=job_id, failure=failure, **kw):
                    http_json("DELETE", f"{self.api}/jobs/{job_id}")  # the cancel arrives during the call
                    raise failure

                self.assertEqual(self.handle(msg, run), "cancelled")
                job = self.job(job_id)
                self.assertEqual((job["status"], job["attempts"]), ("cancelled", 1))
                self.assertEqual(self.path(job_id), ["queued", "running", "cancel_requested", "cancelled"])
                self.assertEqual(self.broker.stats(QUEUE)["total"], 0)

    def test_d3_a_failed_send_answers_503_without_retry_after_and_the_same_key_409(self):
        api = jobs_api.make_server(0, self.db, "http://127.0.0.1:9")  # nothing listens on port 9
        url = serve(api)
        try:
            first = http_json("POST", url + "/jobs", {"document_id": "small"}, {"Idempotency-Key": "k-503"})
            self.assertEqual(first[0], 503)
            self.assertNotIn("Retry-After", first[1])
            retry = http_json("POST", url + "/jobs", {"document_id": "small"}, {"Idempotency-Key": "k-503"})
            self.assertEqual((retry[0], retry[2]["job_id"], retry[2]["status"]), (409, first[2]["job_id"], "failed"))
        finally:
            api.shutdown()
            api.server_close()

    def test_d4_a_send_that_reached_the_broker_is_not_marked_failed(self):
        outcome, job = store.submit(self.conn, document_id="small", key=None, body_hash="h", steps_total=4, cap=12)
        store.claim(self.conn, job["id"], "W1", conditional=True)  # a worker took it while the send timed out
        self.assertFalse(store.mark_enqueue_failed(self.conn, job["id"], "broker unreachable: TimeoutError"))
        self.assertEqual(self.job(job["id"])["status"], "running")
        self.assertEqual(self.path(job["id"]), ["queued", "running"])
        j2 = store.submit(self.conn, document_id="small", key=None, body_hash="h", steps_total=4, cap=12)[1]["id"]
        self.assertTrue(store.mark_enqueue_failed(self.conn, j2, "broker answered 500"))
        self.assertEqual(self.path(j2), ["queued", "failed"])

    def test_d5_a_malformed_body_is_400(self):
        host, port = CONFIG["host"], self.api_server.server_address[1]
        for raw in (b"[1,2]", b"{not json"):
            with self.subTest(raw=raw):
                c = http.client.HTTPConnection(host, port, timeout=5)
                c.request("POST", "/jobs", body=raw, headers={"Content-Type": "application/json"})
                resp = c.getresponse()
                self.assertEqual(resp.status, 400)
                self.assertIn("JSON object", json.loads(resp.read())["error"])
                c.close()


if __name__ == "__main__":
    unittest.main()
