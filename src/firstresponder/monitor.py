"""Replay and stream locally persisted trace events (R8)."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

from firstresponder.schemas.trace_events import TraceEvent
from firstresponder.trace import TraceWriter


class LiveTrace:
    """Send recent history and ordered updates without blocking trace writers."""

    def __init__(self, trace: TraceWriter, path: Path) -> None:
        self.path = path
        self._clients: dict[
            asyncio.Queue[TraceEvent | None], asyncio.AbstractEventLoop
        ] = {}
        trace.subscribe(self._publish)

    def _publish(self, event: TraceEvent) -> None:
        # Subscribers also run from worker threads. Queue delivery belongs to the loop.
        for queue, loop in self._clients.copy().items():
            if not loop.is_closed():
                loop.call_soon_threadsafe(self._enqueue, queue, event)

    @staticmethod
    def _enqueue(queue: asyncio.Queue[TraceEvent | None], event: TraceEvent) -> None:
        if queue.full():
            # A stalled client reconnects and replays from disk.
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(None)
        else:
            queue.put_nowait(event)

    async def stream(self) -> AsyncIterator[str]:
        queue: asyncio.Queue[TraceEvent | None] = asyncio.Queue(maxsize=256)
        self._clients[queue] = asyncio.get_running_loop()
        seen: set[tuple[str, int]] = set()
        try:
            yield "retry: 1000\n\n"
            history = await asyncio.to_thread(TraceWriter.read, self.path)
            for item in history[-200:]:
                seen.add((item.run_id, item.seq))
                yield self._frame(item)
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    return
                key = (item.run_id, item.seq)
                if key not in seen:
                    seen.add(key)
                    yield self._frame(item)
        finally:
            self._clients.pop(queue, None)

    @staticmethod
    def _frame(event: TraceEvent) -> str:
        return f"data: {event.model_dump_json(exclude_none=True)}\n\n"
