"""
tests/unit/test_circuit_breaker.py

Covers clasp/ratelimit/circuit_breaker.py per plan.md §18 testing strategy:

- 3 consecutive record_429() → state OPEN.
- OPEN + elapsed cooldown → check_recovery() → state HALF_OPEN.
- HALF_OPEN + record_success() → state CLOSED, counters reset.
- HALF_OPEN + record_429() → state OPEN, cooldown doubled.
- 5 consecutive timeouts → trips to OPEN.
- Mixed errors < threshold → stays CLOSED.

Uses the async CircuitBreaker API (all state-transition and inspection
methods are coroutines protected by an internal asyncio.Lock).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

from clasp.ratelimit.circuit_breaker import (
    CONSECUTIVE_429_THRESHOLD,
    CONSECUTIVE_TIMEOUT_THRESHOLD,
    CircuitBreaker,
    CircuitState,
)


@dataclass(frozen=True)
class _FakeProfile:
    cooldown_seconds: float
    display_name: str = "fake-provider"


def make_cb(cooldown_seconds: float = 0.05) -> CircuitBreaker:
    """Build a CircuitBreaker with a short cooldown so tests run fast."""
    return CircuitBreaker(_FakeProfile(cooldown_seconds=cooldown_seconds))


# ---------------------------------------------------------------------------
# 1. 3 consecutive 429s → OPEN
# ---------------------------------------------------------------------------

async def test_three_consecutive_429s_trips_open():
    cb = make_cb()
    assert await cb.get_state() == CircuitState.CLOSED

    await cb.record_429()
    assert await cb.get_state() == CircuitState.CLOSED  # 1st — not yet tripped
    await cb.record_429()
    assert await cb.get_state() == CircuitState.CLOSED  # 2nd — not yet tripped
    await cb.record_429()
    assert await cb.get_state() == CircuitState.OPEN    # 3rd — trips


async def test_two_consecutive_429s_then_success_does_not_trip():
    cb = make_cb()
    await cb.record_429()
    await cb.record_429()
    await cb.record_success()  # breaks the streak
    await cb.record_429()
    assert await cb.get_state() == CircuitState.CLOSED


# ---------------------------------------------------------------------------
# 2. OPEN + cooldown elapsed → HALF_OPEN
# ---------------------------------------------------------------------------

async def test_open_transitions_to_half_open_after_cooldown():
    cb = make_cb(cooldown_seconds=0.05)
    await cb.record_429()
    await cb.record_429()
    await cb.record_429()
    assert await cb.get_state() == CircuitState.OPEN

    # Rewind recovery timer to avoid wall-clock flake? Check before elapsing first.
    assert await cb.check_recovery() == CircuitState.OPEN

    await asyncio.sleep(0.08)

    assert await cb.check_recovery() == CircuitState.HALF_OPEN
    assert await cb.get_state() == CircuitState.HALF_OPEN


async def test_is_closed_returns_true_for_half_open():
    cb = make_cb(cooldown_seconds=0.0)
    await cb.record_429()
    await cb.record_429()
    await cb.record_429()
    assert await cb.is_closed() is True
    assert await cb.get_state() == CircuitState.HALF_OPEN


async def test_is_closed_returns_false_while_open_and_cooling():
    cb = make_cb(cooldown_seconds=10.0)
    await cb.record_429()
    await cb.record_429()
    await cb.record_429()
    assert await cb.get_state() == CircuitState.OPEN
    assert await cb.is_closed() is False
    assert await cb.get_state() == CircuitState.OPEN


# ---------------------------------------------------------------------------
# 3. HALF_OPEN + success → CLOSED, counters reset
# ---------------------------------------------------------------------------

async def test_half_open_success_closes_and_resets_counters():
    cb = make_cb(cooldown_seconds=0.0)
    await cb.record_429()
    await cb.record_429()
    await cb.record_429()
    assert await cb.is_closed() is True
    assert await cb.get_state() == CircuitState.HALF_OPEN

    await cb.record_success()

    assert await cb.get_state() == CircuitState.CLOSED
    assert await cb.get_consecutive_429s() == 0
    assert await cb.get_consecutive_timeouts() == 0
    assert len(cb._recent_outcomes) == 0


# ---------------------------------------------------------------------------
# 4. HALF_OPEN + failure → OPEN, cooldown doubled
# ---------------------------------------------------------------------------

async def test_half_open_failure_reopens_with_doubled_cooldown():
    cb = make_cb(cooldown_seconds=1.0)
    await cb.record_429()
    await cb.record_429()
    await cb.record_429()
    assert await cb.get_cooldown_seconds() == pytest.approx(1.0)

    cb._recovery_at = cb._recovery_at - 10.0
    assert await cb.check_recovery() == CircuitState.HALF_OPEN

    await cb.record_429()

    assert await cb.get_state() == CircuitState.OPEN
    assert await cb.get_cooldown_seconds() == pytest.approx(2.0)


async def test_repeated_half_open_failures_keep_doubling_up_to_cap():
    cb = make_cb(cooldown_seconds=300.0)
    await cb.record_429()
    await cb.record_429()
    await cb.record_429()
    assert await cb.get_cooldown_seconds() == pytest.approx(300.0)

    cb._recovery_at = cb._recovery_at - 1000.0
    await cb.check_recovery()
    await cb.record_429()
    assert await cb.get_cooldown_seconds() == pytest.approx(600.0)

    cb._recovery_at = cb._recovery_at - 1000.0
    await cb.check_recovery()
    await cb.record_429()
    assert await cb.get_cooldown_seconds() == pytest.approx(600.0)
    assert await cb.get_state() == CircuitState.OPEN


# ---------------------------------------------------------------------------
# 5. 5 consecutive timeouts → trips to OPEN
# ---------------------------------------------------------------------------

async def test_five_consecutive_timeouts_trips_open():
    cb = make_cb()
    for _ in range(4):
        await cb.record_timeout()
        assert await cb.get_state() == CircuitState.CLOSED
    await cb.record_timeout()
    assert await cb.get_state() == CircuitState.OPEN


async def test_timeout_streak_broken_by_success():
    cb = make_cb()
    await cb.record_timeout()
    await cb.record_timeout()
    await cb.record_success()
    await cb.record_timeout()
    assert await cb.get_consecutive_timeouts() == 1
    assert await cb.get_state() == CircuitState.CLOSED


async def test_timeout_streak_broken_by_429():
    cb = make_cb()
    await cb.record_timeout()
    await cb.record_timeout()
    await cb.record_429()
    assert await cb.get_consecutive_timeouts() == 0
    assert await cb.get_consecutive_429s() == 1
    assert await cb.get_state() == CircuitState.CLOSED


# ---------------------------------------------------------------------------
# 6. Mixed errors below threshold → stays CLOSED
# ---------------------------------------------------------------------------

async def test_mixed_errors_below_threshold_stays_closed():
    cb = make_cb()
    await cb.record_success()
    await cb.record_429()
    await cb.record_success()
    await cb.record_timeout()
    await cb.record_success()
    assert await cb.get_state() == CircuitState.CLOSED


async def test_error_rate_above_threshold_trips_even_without_consecutive_streak():
    cb = make_cb()
    await cb.record_429()
    await cb.record_success()
    await cb.record_timeout()
    await cb.record_success()
    await cb.record_error()
    assert await cb.get_state() == CircuitState.OPEN
    assert await cb.get_consecutive_429s() < CONSECUTIVE_429_THRESHOLD
    assert await cb.get_consecutive_timeouts() < CONSECUTIVE_TIMEOUT_THRESHOLD


async def test_exactly_half_error_rate_does_not_trip():
    cb = make_cb()
    sequence = [
        cb.record_success,
        cb.record_429,
        cb.record_success,
        cb.record_timeout,
        cb.record_success,
        cb.record_error,
        cb.record_success,
        cb.record_429,
        cb.record_success,
        cb.record_timeout,
    ]
    for fn in sequence:
        await fn()
    assert len(cb._recent_outcomes) == 10
    assert sum(cb._recent_outcomes) == 5
    assert await cb.get_state() == CircuitState.CLOSED


# ---------------------------------------------------------------------------
# Window eviction: only the last 10 events matter for the rate condition.
# ---------------------------------------------------------------------------

async def test_window_evicts_old_entries_beyond_ten():
    cb = make_cb()
    for _ in range(20):
        await cb.record_success()
    assert len(cb._recent_outcomes) == 10
    assert await cb.get_state() == CircuitState.CLOSED
