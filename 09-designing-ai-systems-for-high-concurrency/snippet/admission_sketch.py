import asyncio

MAX_IN_FLIGHT = 3  # model calls this server runs at once
MAX_WAIT = 2.0  # seconds a request may wait for a slot before it is shed

slots = asyncio.Semaphore(MAX_IN_FLIGHT)


async def fake_model_call(seconds):
    await asyncio.sleep(seconds)  # stands in for a streamed reply


async def handle(request_id, loop_start):
    try:
        await asyncio.wait_for(slots.acquire(), timeout=MAX_WAIT)
    except asyncio.TimeoutError:
        return f"{request_id}: shed after {asyncio.get_running_loop().time() - loop_start:.1f} s (busy, try again)"
    try:
        waited = asyncio.get_running_loop().time() - loop_start
        await fake_model_call(1.5)
        return f"{request_id}: admitted after {waited:.1f} s"
    finally:
        slots.release()


async def main():
    start = asyncio.get_running_loop().time()
    results = await asyncio.gather(*(handle(f"r{i}", start) for i in range(1, 8)))
    print("\n".join(results))


asyncio.run(main())
