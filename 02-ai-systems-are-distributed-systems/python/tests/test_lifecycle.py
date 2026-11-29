"""A real process: SIGTERM while a request is in flight. The request finishes, the process exits 0, new callers
are refused. Uses the "tests" port profile (8460-8463)."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from services import wait_healthy
from shared.calls import call
from shared.config import PYTHON_DIR, base_urls, load_config


class GracefulShutdown(unittest.TestCase):
    def test_drain_then_exit_0(self):
        config = load_config()
        url = base_urls(config, "tests")["payments"]
        tmp = tempfile.mkdtemp(prefix="demo02-life-")
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "payments.server",
                "--profile",
                "tests",
                "--data-dir",
                tmp,
                "--log",
                os.path.join(tmp, "payments.jsonl"),
            ],
            cwd=PYTHON_DIR,
        )
        try:
            wait_healthy(url, 5, proc)
            call(url, "POST", "/admin/faults", {"op": "refund", "mode": "delay", "seconds": 0.5, "times": 1}, timeout=2)
            replies = []
            sender = threading.Thread(
                target=lambda: replies.append(
                    call(url, "POST", "/refunds", {"charge_id": "PAY-5006", "amount_cents": 2500}, timeout=5)
                )
            )
            sender.start()
            time.sleep(0.2)  # the request is now in flight (sleeping in its delay)
            proc.send_signal(signal.SIGTERM)
            time.sleep(0.1)
            refused = call(url, "GET", "/health", timeout=1)
            sender.join()
            self.assertEqual(proc.wait(timeout=10), 0)
            self.assertEqual(refused.category, "connection_refused")
            self.assertEqual(replies[0].status, 201, "the in-flight request was allowed to finish")
        finally:
            if proc.poll() is None:
                proc.kill()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
