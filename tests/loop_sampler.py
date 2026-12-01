"""A tiny event-loop lag sampler for tests that watch the loop while they run something."""

from __future__ import annotations

import asyncio
import time


class Sampler:
    """Sleeps 10 ms in a loop and records how late each wake-up was, in seconds."""

    def __init__(self) -> None:
        self.lags: list[float] = []
        self._running = True

    async def run(self) -> None:
        while self._running:
            start = time.perf_counter()
            await asyncio.sleep(0.01)
            self.lags.append(time.perf_counter() - start - 0.01)

    def stop(self) -> None:
        self._running = False
