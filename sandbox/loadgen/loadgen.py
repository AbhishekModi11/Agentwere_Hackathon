"""R11.1: Send steady synthetic order traffic to the local demo service."""

import asyncio
import math
import os
import random

import httpx


async def send(client: httpx.AsyncClient, order_id: int) -> None:
    try:
        await client.get("/work", params={"order_id": order_id})
    except httpx.RequestError as error:
        print(f"Sandbox work request failed: {type(error).__name__}", flush=True)


async def main() -> None:
    rate = float(os.getenv("REQUESTS_PER_SECOND", "10"))
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError("REQUESTS_PER_SECOND must be finite and positive")
    rng = random.Random(42)
    async with (
        httpx.AsyncClient(
            base_url="http://demo-service:8000", timeout=2, trust_env=False
        ) as client,
        asyncio.TaskGroup() as tasks,
    ):
        loop = asyncio.get_running_loop()
        next_request = loop.time()
        while True:
            tasks.create_task(send(client, rng.randrange(1_000_000)))
            next_request = max(next_request + 1 / rate, loop.time())
            await asyncio.sleep(next_request - loop.time())


if __name__ == "__main__":
    asyncio.run(main())
