"""Measure the time the gateway adds to a call: direct stdio server against HTTP gateway."""

import statistics
import sys
import tempfile
import time
from pathlib import Path

import anyio
from mcp import Client, StdioServerParameters

from mcp_gateway.demo import connect, demo_config, lock, serve

CALLS = 200


async def timed(client: Client, tool: str) -> list[float]:
    times = []
    for _ in range(CALLS):
        start = time.perf_counter()
        result = await client.call_tool(tool, {"customer": "Ana"})
        assert not result.is_error
        times.append((time.perf_counter() - start) * 1000)
    return sorted(times)


async def main() -> None:
    params = StdioServerParameters(command=sys.executable, args=["-m", "mcp_gateway.demo_server"])
    async with Client(params) as client:
        direct = await timed(client, "search_orders")
    with tempfile.TemporaryDirectory() as folder:
        config = demo_config(Path(folder), "a" * 40, "b" * 40)
        config.clients[0].calls_per_minute = 10_000
        await lock(config)
        async with serve(config) as url, connect(url, "a" * 40) as client:
            through = await timed(client, "shop__search_orders")
    for name, times in (("direct", direct), ("gateway", through)):
        median, p95 = statistics.median(times), times[int(CALLS * 0.95)]
        print(f"{name:<8} median {median:.1f} ms, p95 {p95:.1f} ms")


anyio.run(main)
