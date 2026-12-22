"""
clasp/queue/manager.py

Priority queue + background drain loop for requests that couldn't be served
immediately (every provider in the chain was disabled, circuit-broken,
cooling, or out of rate-limit headroom).

Priority levels (lower = served first): 0=INTERACTIVE, 1=TOOL_USE,
2=BACKGROUND. `asyncio.PriorityQueue` orders by the first tuple element, so
`enqueue()` pushes `(priority, enqueued_at, queued_request)` — the
`enqueued_at` timestamp is the tiebreaker, giving FIFO order within the same
priority tier.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from loguru import logger

from clasp.ratelimit.cooldown import CooldownManager
from clasp.router.types import AnthropicRequest, SelectorConfig

if TYPE_CHECKING:
    from clasp.providers.registry import ProviderRegistry


class QueueTimeoutError(Exception):
    """Raised (via the future) when a queued request waits longer than
    `max_wait_seconds` without any provider becoming available."""

    def __init__(self, message: str = "All providers rate-limited. Try again shortly."):
        super().__init__(message)


class QueueShutdownError(QueueTimeoutError):
    """Raised when a queued request is rejected or aborted due to server shutdown."""

    def __init__(self, message: str = "Server shutting down."):
        super().__init__(message)


@dataclass
class QueuedRequest:
    request: AnthropicRequest
    future: "asyncio.Future"
    priority: int
    enqueued_at: float


class QueueManager:
    """Holds the priority queue and runs the background drain loop."""

    def __init__(self, max_wait_seconds: float = 180.0, drain_poll_interval: float = 1.0) -> None:
        self.max_wait_seconds = max_wait_seconds
        self.drain_poll_interval = drain_poll_interval
        self._q: "asyncio.PriorityQueue[tuple[int, float, int, QueuedRequest]]" = (
            asyncio.PriorityQueue()
        )
        self._seq: int = 0  # monotonic tiebreaker — prevents QueuedRequest comparison
        self._draining: bool = False
        self._pending: dict[int, QueuedRequest] = {}

    @property
    def is_draining(self) -> bool:
        return self._draining

    async def enqueue(self, req: QueuedRequest) -> None:
        """Add *req* to the priority queue, to be picked up by drain_task()."""
        if self._draining:
            if not req.future.done():
                req.future.set_exception(QueueShutdownError())
            logger.info("request rejected — queue is draining for shutdown")
            return
        self._seq += 1
        self._pending[self._seq] = req
        await self._q.put((req.priority, req.enqueued_at, self._seq, req))
        logger.info(
            "request queued",
            priority=req.priority,
            queue_size=self._q.qsize(),
        )

    async def drain_gracefully(self, timeout_seconds: float = 10.0) -> int:
        """
        Stop accepting new queued requests and give already-queued items up to
        *timeout_seconds* to finish via ``drain_task()``.

        Any requests still unresolved when the deadline expires are failed
        cleanly with ``QueueShutdownError`` so SSE clients receive an error
        event instead of an abrupt TCP disconnect. Returns the number of
        unfinished requests aborted at timeout.
        """
        self._draining = True
        remaining_count = len(self._pending)
        if remaining_count:
            logger.info(
                "queue graceful drain started",
                pending=remaining_count,
                timeout_seconds=timeout_seconds,
            )
            try:
                await asyncio.wait_for(self._q.join(), timeout=timeout_seconds)
            except asyncio.TimeoutError:
                logger.warning(
                    "queue graceful drain timed out; aborting remaining requests",
                    pending=len(self._pending),
                )

        aborted = 0
        for req in list(self._pending.values()):
            if not req.future.done():
                req.future.set_exception(QueueShutdownError())
                aborted += 1
        self._pending.clear()
        return aborted

    def qsize(self) -> int:
        return self._q.qsize()

    @property
    def depth(self) -> int:
        return self._q.qsize()

    async def drain_task(
        self,
        *,
        config: SelectorConfig | None = None,
        registry: "ProviderRegistry | None" = None,
        cooldown_mgr: CooldownManager | None = None,
    ) -> None:
        """
        Background coroutine. Runs forever. Dispatches queued requests as
        providers recover.

        Parameters mirror `router.selector.select()`'s injectable
        collaborators so the same `config`/`registry`/`cooldown_mgr`
        instances used by `queue.absorber.on_upstream_429()` are also used
        here — important for tests, where each test builds its own
        isolated set of fakes rather than relying on process-wide
        singletons.
        """
        from clasp.router import selector  # noqa: PLC0415

        while True:
            try:
                _priority, _ts, seq, req = await self._q.get()
                selection = None
                while selection is None:
                    selection = await selector.select(
                        req.request,
                        config=config,
                        registry=registry,
                        cooldown_mgr=cooldown_mgr,
                    )
                    if selection is None:
                        if time.monotonic() - req.enqueued_at > self.max_wait_seconds:
                            if not req.future.done():
                                req.future.set_exception(QueueTimeoutError())
                            self._pending.pop(seq, None)
                            self._q.task_done()
                            break
                        await asyncio.sleep(self.drain_poll_interval)
                else:
                    provider, key, key_idx = selection
                    chunks: list[str] = []
                    from clasp.providers.base import stream_outcome_var  # noqa: PLC0415

                    drain_outcome: dict = {}
                    tok = stream_outcome_var.set(drain_outcome)
                    served_ok = False
                    try:
                        async for chunk in provider.stream(
                            req.request, key=key, key_index=key_idx
                        ):
                            raw = chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
                            chunks.append(raw)
                        served_ok = True
                        if not req.future.done():
                            req.future.set_result(chunks)
                    except Exception as e:  # noqa: BLE001
                        if not req.future.done():
                            req.future.set_exception(e)
                    finally:
                        stream_outcome_var.reset(tok)
                        if registry is not None:
                            served_name = drain_outcome.get("served_provider")
                            served_idx = drain_outcome.get("served_key_index")
                            if served_ok and not drain_outcome.get("failed_event"):
                                if served_name is not None and served_idx is not None:
                                    sp = registry.get_key_pool(served_name)
                                    if sp is not None:
                                        await sp.record_success(served_idx)
                                elif not drain_outcome.get("had_429"):
                                    orig_name = getattr(
                                        provider, "name", getattr(provider, "provider_name", "")
                                    )
                                    op = registry.get_key_pool(orig_name)
                                    if op is not None:
                                        await op.record_success(key_idx)
                            elif not served_ok and not drain_outcome.get("had_429"):
                                orig_name = getattr(
                                    provider, "name", getattr(provider, "provider_name", "")
                                )
                                op = registry.get_key_pool(orig_name)
                                if op is not None:
                                    await op.record_error(key_idx)
                        self._pending.pop(seq, None)
                        self._q.task_done()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.error("drain_task error", error=str(e))
                await asyncio.sleep(1)


# ---------------------------------------------------------------------------
# Process-wide singleton (production default; tests construct their own
# QueueManager() instances and pass them explicitly instead).
# ---------------------------------------------------------------------------

_queue_manager: QueueManager | None = None


def get_queue_manager() -> QueueManager:
    """Return the process-wide QueueManager singleton, creating it lazily."""
    global _queue_manager  # noqa: PLW0603
    if _queue_manager is None:
        _queue_manager = QueueManager()
    return _queue_manager


def reset_queue_manager() -> None:
    """Reset the singleton to a fresh QueueManager (test hygiene helper)."""
    global _queue_manager  # noqa: PLW0603
    _queue_manager = QueueManager()