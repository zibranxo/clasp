"""
tests/unit/test_graceful_drain.py
=================================
Tests for QueueManager.drain_gracefully() on server shutdown.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from unittest.mock import patch

import pytest

from clasp.api.detect import RequestType
from clasp.queue.manager import QueuedRequest, QueueManager, QueueShutdownError
from clasp.router.types import AnthropicRequest


class _FastProvider:
    name = "p1"
    provider_name = "p1"

    async def stream(self, request, key: str, key_index: int) -> AsyncIterator[str]:
        await asyncio.sleep(0.05)
        yield "data: drained\n\n"


def _make_req(loop: asyncio.AbstractEventLoop) -> QueuedRequest:
    areq = AnthropicRequest(
        body={"model": "m", "messages": [{"role": "user", "content": "hi"}]},
        type=next(iter(RequestType)),
        priority=0,
    )
    return QueuedRequest(
        request=areq,
        future=loop.create_future(),
        priority=0,
        enqueued_at=time.monotonic(),
    )


@pytest.mark.asyncio
async def test_drain_gracefully_completes_inflight_and_rejects_new():
    loop = asyncio.get_running_loop()
    qm = QueueManager(max_wait_seconds=5.0, drain_poll_interval=0.02)
    provider = _FastProvider()

    async def _select(*args, **kwargs):
        return provider, "k", 0

    drain_task = asyncio.create_task(qm.drain_task())
    try:
        req = _make_req(loop)
        with patch("clasp.router.selector.select", side_effect=_select):
            await qm.enqueue(req)
            aborted = await qm.drain_gracefully(timeout_seconds=2.0)

        assert aborted == 0
        assert req.future.done()
        assert req.future.result() == ["data: drained\n\n"]

        # New requests enqueued after drain starts fail immediately.
        late = _make_req(loop)
        await qm.enqueue(late)
        assert late.future.done()
        assert isinstance(late.future.exception(), QueueShutdownError)
    finally:
        drain_task.cancel()
        try:
            await drain_task
        except asyncio.CancelledError:
            pass


@pytest.mark.asyncio
async def test_drain_gracefully_aborts_stuck_requests_on_timeout():
    loop = asyncio.get_running_loop()
    qm = QueueManager(max_wait_seconds=30.0, drain_poll_interval=0.05)

    async def _never_available(*args, **kwargs):
        return None

    drain_task = asyncio.create_task(qm.drain_task())
    try:
        req = _make_req(loop)
        with patch("clasp.router.selector.select", side_effect=_never_available):
            await qm.enqueue(req)
            aborted = await qm.drain_gracefully(timeout_seconds=0.1)

        assert aborted == 1
        assert req.future.done()
        assert isinstance(req.future.exception(), QueueShutdownError)
    finally:
        drain_task.cancel()
        try:
            await drain_task
        except asyncio.CancelledError:
            pass
