"""One pool of generation slots shared by chat, vision and media workers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class TaskLimiter:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._slots = asyncio.BoundedSemaphore(limit)
        self.active = 0
        self.waiting = 0

    @property
    def busy(self) -> bool:
        return self._slots.locked()

    @asynccontextmanager
    async def slot(self, timeout: float | None = None) -> AsyncIterator[bool]:
        """Media waits indefinitely; a timed-out question never starts a request."""
        if timeout == 0 and self.busy:
            yield False
            return
        self.waiting += 1
        try:
            async with asyncio.timeout(timeout):
                await self._slots.acquire()
        except TimeoutError:
            acquired = False
        else:
            acquired = True
        finally:
            self.waiting -= 1

        if not acquired:
            yield False
            return
        self.active += 1
        try:
            yield True
        finally:
            self.active -= 1
            self._slots.release()
