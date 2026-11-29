"""A worker process: runs one version of each workflow, and every activity, on the task queue.

    python worker.py --identity w1 [--dispute v1] [--timeout-probe none] [--refund-key recorded]

The harness kills it with SIGKILL and starts another, as a crash or a deploy would.
"""

from __future__ import annotations

import argparse
import asyncio
import signal

from temporalio.client import Client
from temporalio.worker import Worker

import activities
import dispute
import probes
from common import NAMESPACE, TASK_QUEUE, temporal_address


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--identity", required=True)
    parser.add_argument("--dispute", default="v1", choices=sorted(dispute.VERSIONS))
    parser.add_argument("--timeout-probe", default="24", choices=sorted(probes.TIMEOUT_PROBES))
    parser.add_argument("--refund-key", default="recorded", choices=["recorded", "uuid"])
    args = parser.parse_args()
    activities.REFUND_KEY_MODE = args.refund_key

    client = await Client.connect(temporal_address(), namespace=NAMESPACE)
    worker = Worker(
        client,
        task_queue=TASK_QUEUE,
        identity=args.identity,
        workflows=[dispute.VERSIONS[args.dispute], probes.TIMEOUT_PROBES[args.timeout_probe], *probes.ALL],
        activities=activities.ALL,
    )
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    async with worker:
        print(
            f"worker {args.identity} ready: dispute={args.dispute} timeout_probe={args.timeout_probe} "
            f"refund_key={args.refund_key}",
            flush=True,
        )
        await stop.wait()


if __name__ == "__main__":
    asyncio.run(main())
