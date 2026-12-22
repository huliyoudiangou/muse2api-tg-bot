from __future__ import annotations

import asyncio

import pytest

from muse2api_bot.concurrency import TaskLimiter


async def test_timeout_and_cancellation_do_not_consume_slots() -> None:
    limiter = TaskLimiter(1)

    async def wait() -> None:
        async with limiter.slot():
            pytest.fail("cancelled waiter started")

    async with limiter.slot(0) as acquired:
        assert acquired and limiter.busy
        async with limiter.slot(0.01) as accepted:
            assert not accepted
        waiter = asyncio.create_task(wait())
        await asyncio.sleep(0)
        assert limiter.waiting == 1
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert (limiter.waiting, limiter.active) == (0, 1)
    assert not limiter.busy
    assert limiter.active == 0


async def test_failed_worker_frees_slot_and_does_not_swallow_request_timeout() -> None:
    limiter = TaskLimiter(1)
    with pytest.raises(TimeoutError, match="upstream"):
        async with limiter.slot(0.1):
            raise TimeoutError("upstream")
    async with limiter.slot(0) as acquired:
        assert acquired and limiter.active == 1
