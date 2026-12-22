"""
tests/unit/test_absorbed_429_feedback.py
========================================
Regression tests verifying that an absorbed 429 NEVER calls record_success()
on the failed key (which previously wiped its cooldown and reset its
consecutive-429 circuit-breaker counter).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import patch

import pytest

from clasp.api.service import dispatch_stream
from clasp.config.provider_catalog import ProviderProfile
from clasp.providers.base import BaseProvider, UpstreamRateLimitError
from clasp.providers.registry import ProviderRegistry
from clasp.ratelimit.cooldown import CooldownManager, get_cooldown_manager
from clasp.ratelimit.key_pool import KeyPool


def _profile(name: str, cooldown_seconds: int = 60) -> ProviderProfile:
    return ProviderProfile(
        display_name=name,
        base_url="https://example.com/v1",
        transport="openai_chat",
        rpm_limit=60,
        tpm_limit=None,
        daily_token_limit=None,
        rpm_soft_threshold=1.0,
        cooldown_seconds=cooldown_seconds,
        backoff_base_seconds=cooldown_seconds,
        supports_tools=True,
        supports_vision=False,
        supports_thinking=False,
        max_context_tokens=32_000,
        tier="free",
        free_tier_note="test",
    )


class _Always429Provider(BaseProvider):
    def __init__(self, name: str) -> None:
        self.name = name
        self.provider_name = name
        self.base_url = "https://example.com/v1"

    async def _stream_raw(self, request, key: str, key_index: int) -> AsyncIterator[str]:
        raise UpstreamRateLimitError(retry_after="60")
        yield ""  # pragma: no cover


class _AlwaysOkProvider(BaseProvider):
    def __init__(self, name: str, text: str = "ok from failover") -> None:
        self.name = name
        self.provider_name = name
        self.base_url = "https://example.com/v1"
        self._text = text

    async def _stream_raw(self, request, key: str, key_index: int) -> AsyncIterator[str]:
        yield f'event: content_block_delta\ndata: {{"type":"content_block_delta","delta":{{"type":"text_delta","text":"{self._text}"}}}}\n\n'


@pytest.mark.asyncio
async def test_absorbed_429_preserves_cooldown_and_credits_failover():
    reg = ProviderRegistry()
    cm = CooldownManager()

    p_fail = _Always429Provider("provider_fail")
    p_ok = _AlwaysOkProvider("provider_ok")
    pool_fail = KeyPool("provider_fail", ["k0"], _profile("fail"), cooldown_tracker=cm)
    pool_ok = KeyPool("provider_ok", ["k1"], _profile("ok"), cooldown_tracker=cm)

    reg._register("provider_fail", p_fail, pool_fail)
    reg._register("provider_ok", p_ok, pool_ok)

    async def _fake_select(*args, exclude=None, **kwargs):
        exclude = exclude or set()
        if "provider_fail" not in exclude:
            return p_fail, "k0", 0
        return p_ok, "k1", 0

    req = {
        "model": "claude-sonnet-4-5",
        "max_tokens": 32,
        "messages": [{"role": "user", "content": "hi"}],
    }

    with (
        patch("clasp.providers.registry.get_registry", return_value=reg),
        patch("clasp.queue.absorber.selector.select", side_effect=_fake_select),
        patch("clasp.api.service.get_cache", return_value=None),
        patch("clasp.api.service.get_settings", return_value=None),
    ):
        chunks = [c async for c in dispatch_stream(req, select_fn=_fake_select)]

    assert any(b"ok from failover" in c for c in chunks)
    # Failed key MUST still be in cooldown and MUST have its 429 streak intact.
    assert cm.is_cooling("provider_fail", 0) is True
    assert await pool_fail.circuit_breakers[0].get_consecutive_429s() == 1
    assert await pool_ok.circuit_breakers[0].get_consecutive_429s() == 0


@pytest.mark.asyncio
async def test_three_absorbed_429s_trip_circuit_breaker_open():
    reg = ProviderRegistry()
    cm = CooldownManager()

    p_fail = _Always429Provider("provider_fail")
    p_ok = _AlwaysOkProvider("provider_ok")
    pool_fail = KeyPool("provider_fail", ["k0"], _profile("fail"), cooldown_tracker=cm)
    pool_ok = KeyPool("provider_ok", ["k1"], _profile("ok"), cooldown_tracker=cm)

    reg._register("provider_fail", p_fail, pool_fail)
    reg._register("provider_ok", p_ok, pool_ok)

    async def _fake_select(*args, exclude=None, **kwargs):
        exclude = exclude or set()
        if "provider_fail" not in exclude:
            return p_fail, "k0", 0
        return p_ok, "k1", 0

    req = {
        "model": "claude-sonnet-4-5",
        "max_tokens": 32,
        "messages": [{"role": "user", "content": "hi"}],
    }

    with (
        patch("clasp.providers.registry.get_registry", return_value=reg),
        patch("clasp.queue.absorber.selector.select", side_effect=_fake_select),
        patch("clasp.api.service.get_cache", return_value=None),
        patch("clasp.api.service.get_settings", return_value=None),
    ):
        for _ in range(3):
            _ = [c async for c in dispatch_stream(req, select_fn=_fake_select)]

    assert await pool_fail.circuit_breakers[0].get_state() == "open"
    assert await pool_fail.circuit_breakers[0].get_consecutive_429s() == 3
    assert cm.is_cooling("provider_fail", 0) is True
