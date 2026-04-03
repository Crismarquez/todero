"""Per-conversation async message queue with global concurrency control.

Translated from NanoClaw's group-queue.ts pattern.
Each conversation gets its own FIFO queue. A global semaphore
limits how many agent invocations run concurrently.
"""

import asyncio
from collections import defaultdict
from typing import Any, Awaitable, Callable

from todero.channels.base import IncomingMessage


AgentHandler = Callable[[IncomingMessage], Awaitable[None]]


class MessageQueue:
    """Per-conversation message queue with global concurrency limit."""

    def __init__(self, max_concurrent: int = 5) -> None:
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._queues: dict[str, asyncio.Queue[IncomingMessage]] = defaultdict(asyncio.Queue)
        self._workers: dict[str, asyncio.Task[None]] = {}
        self._handler: AgentHandler | None = None
        self._active_count: int = 0

    def set_handler(self, handler: AgentHandler) -> None:
        self._handler = handler

    async def enqueue(self, message: IncomingMessage) -> None:
        """Add a message to the per-conversation queue."""
        key = f"{message.channel_type}:{message.channel_id}"
        self._queues[key].put_nowait(message)
        if key not in self._workers or self._workers[key].done():
            self._workers[key] = asyncio.create_task(self._process_queue(key))

    def is_busy(self) -> bool:
        """Return True if any agent invocation is currently running."""
        return self._active_count > 0

    async def _process_queue(self, key: str) -> None:
        """Process messages for a single conversation sequentially."""
        queue = self._queues[key]
        while not queue.empty():
            msg = await queue.get()
            async with self._semaphore:
                self._active_count += 1
                try:
                    if self._handler:
                        await self._handler(msg)
                except Exception as e:
                    import structlog
                    structlog.get_logger().error(
                        "agent_handler_error", error=str(e), channel=key
                    )
                finally:
                    self._active_count -= 1
            queue.task_done()

    async def shutdown(self) -> None:
        """Cancel all worker tasks."""
        for task in self._workers.values():
            task.cancel()
        self._workers.clear()
