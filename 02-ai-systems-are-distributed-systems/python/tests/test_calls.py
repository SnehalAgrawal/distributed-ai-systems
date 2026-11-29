"""The HTTP client's error categories (against real sockets) and the retry policy (with a fake clock)."""

import socket
import threading
import time
import unittest

from shared.calls import CallResult, Deadline, call, call_with_retries
from tests.support import Stack, unused_port

POLICY = {"timeout_s": 1.0, "attempts": 3, "backoff_s": [0.1, 0.2]}


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def result(category=None, seconds=0.0):
    return CallResult(
        category is None,
        200 if category is None else None,
        {} if category is None else None,
        category,
        seconds,
        "yes" if category is None else "maybe",
    )


class Categories(unittest.TestCase):
    def test_refused_never_reached(self):
        r = call(f"http://127.0.0.1:{unused_port()}", "GET", "/health", timeout=1.0)
        self.assertEqual((r.ok, r.category, r.reached), (False, "connection_refused", "no"))

    def test_timeout_reset_5xx_4xx(self):
        with Stack(("model", "payments")) as s:
            s.request("model", "POST", "/admin/faults", {"op": "generate", "mode": "slow", "seconds": 0.6, "times": 1})
            body = {
                "question": "refund",
                "sources": [{"article_id": "a", "version": 1, "title": "T", "body": "A refund."}],
            }
            r = s.request("model", "POST", "/generate", body, timeout=0.2)
            self.assertEqual((r.category, r.reached), ("timeout", "maybe"))

            s.request("payments", "POST", "/admin/faults", {"op": "refund", "mode": "commit_then_reset", "times": 1})
            r = s.request("payments", "POST", "/refunds", {"charge_id": "PAY-5006", "amount_cents": 100})
            self.assertEqual((r.category, r.reached), ("connection_reset", "maybe"))
            held = s.request("payments", "GET", "/refunds").body["refunds"]
            self.assertEqual(len(held), 1, "the refund committed although the caller got no reply")

            s.request("model", "POST", "/admin/faults", {"op": "generate", "mode": "error", "status": 503, "times": 1})
            r = s.request("model", "POST", "/generate", body)
            self.assertEqual((r.status, r.category), (503, "http_5xx"))

            r = s.request("model", "POST", "/generate", {"question": "x"})
            self.assertEqual((r.status, r.category), (400, "http_4xx"))


class Watchdog(unittest.TestCase):
    def test_a_dripped_reply_is_cut_at_the_attempt_timeout(self):
        # ADDENDUM-1, A3: the socket timeout alone would wait for every byte; the watchdog ends the attempt.
        with Stack(("model",)) as s:
            s.request("model", "POST", "/admin/faults", {"op": "generate", "mode": "drip", "seconds": 0.05})
            body = {"question": "refund", "sources": [{"article_id": "a", "version": 1, "title": "T", "body": "x."}]}
            r = s.request("model", "POST", "/generate", body, timeout=0.6)
            self.assertEqual((r.category, r.reached), ("timeout", "maybe"))
            self.assertLess(r.duration_s, 0.8)

    def test_a_cut_during_the_headers_is_a_timeout_not_a_reply(self):
        # ADDENDUM-2, B1: in v2 this came back ok=True with an empty body
        with Stack(("model",)) as s:
            s.request("model", "POST", "/admin/faults", {"op": "generate", "mode": "drip_all", "seconds": 0.05})
            body = {"question": "refund", "sources": [{"article_id": "a", "version": 1, "title": "T", "body": "x."}]}
            r = s.request("model", "POST", "/generate", body, timeout=0.5)
            self.assertEqual((r.ok, r.category, r.reached), (False, "timeout", "maybe"))

    def test_a_cut_reply_without_a_length_is_a_timeout(self):
        # ADDENDUM-2, B1: in v2 this was invalid_response, reached=yes
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]

        def serve():
            conn, _ = server.accept()
            conn.recv(65536)
            conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n")
            try:
                for byte in b'{"text": "a slow reply"}':
                    conn.sendall(bytes([byte]))
                    time.sleep(0.1)
            except OSError:
                pass
            conn.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            r = call(f"http://127.0.0.1:{port}", "GET", "/", timeout=0.5)
            self.assertEqual((r.ok, r.category, r.reached), (False, "timeout", "maybe"))
        finally:
            thread.join(5)
            server.close()

    def test_a_fast_reply_is_not_cut(self):
        with Stack(("model",)) as s:
            body = {"question": "refund", "sources": [{"article_id": "a", "version": 1, "title": "T", "body": "x."}]}
            self.assertTrue(s.request("model", "POST", "/generate", body, timeout=1.0).ok)


class RetryPolicy(unittest.TestCase):
    def run_policy(self, outcomes, deadline_s=10.0, retry_on=None):
        clock = FakeClock()
        seen, logged = [], []

        def attempt(n, timeout):
            seen.append((n, round(timeout, 3), clock.now))
            category, seconds = outcomes[n - 1]
            clock.now += seconds
            return result(category, seconds)

        kw = {"retry_on": retry_on} if retry_on else {}
        results, stopped = call_with_retries(
            attempt,
            POLICY,
            Deadline(deadline_s, clock),
            log=lambda event, **f: logged.append((event, f)),
            dependency="model",
            op="generate",
            request_id="r1",
            min_attempt_s=0.05,
            sleep=clock.sleep,
            **kw,
        )
        return results, stopped, seen, logged

    def test_transient_then_ok(self):
        results, stopped, seen, _ = self.run_policy([("http_5xx", 0.0), ("http_5xx", 0.0), (None, 0.2)])
        self.assertEqual([r.category for r in results], ["http_5xx", "http_5xx", None])
        self.assertEqual([round(t, 6) for _, _, t in seen], [0.0, 0.1, 0.3])  # backoff 0.1, then 0.2
        self.assertFalse(stopped)

    def test_bounded_attempts(self):
        results, _, _, _ = self.run_policy([("http_5xx", 0.0)] * 3)
        self.assertEqual(len(results), 3)

    def test_not_retried_when_not_retryable(self):
        results, _, _, _ = self.run_policy([("http_4xx", 0.0)] * 3)
        self.assertEqual(len(results), 1)

    def test_deadline_cuts_the_last_timeout(self):
        _, _, seen, _ = self.run_policy([("timeout", 1.0), ("timeout", 1.0), ("timeout", 0.2)], deadline_s=2.5)
        self.assertEqual([timeout for _, timeout, _ in seen], [1.0, 1.0, 0.2])

    def test_no_attempt_without_time_left(self):
        results, stopped, _, logged = self.run_policy([("timeout", 1.0), ("timeout", 1.0)], deadline_s=2.12)
        self.assertEqual(len(results), 2)
        self.assertTrue(stopped)
        self.assertIn("dependency.skipped", [e for e, _ in logged])


if __name__ == "__main__":
    unittest.main()
