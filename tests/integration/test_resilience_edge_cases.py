"""
tests/integration/test_resilience_edge_cases.py
===============================================
Integration coverage for chained 429 failover, SSE-hold queue recovery,
priority ordering under contention, graceful drain on shutdown, and
ConfigWatcher hot-reload.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import patch

import pytest

from clasp.api.detect import RequestType
from clasp.api.service import dispatch_stream
from clasp.config.provider_catalog import ProviderProfile
from clasp.config.settings import get_settings
from clasp.config.watcher import ConfigWatcher
from clasp.providers.base import BaseProvider, UpstreamRateLimitError
from clasp.providers.registry import ProviderRegistry, rebuild
from clasp.queue.absorber import on_upstream_429
from clasp.queue.manager import QueuedRequest, QueueManager, QueueShutdownError
from clasp.ratelimit.cooldown import CooldownManager
from clasp.ratelimit.key_pool import KeyPool
from clasp.router.types import AnthropicRequest, ProviderEnableConfig, SelectorConfig
from clasp.server import build_selector_config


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


class _Fake429Provider(BaseProvider):
    def __init__(self, name: str) -> None:
        self.name = name
        self.provider_name = name
        self.base_url = "https://example.com/v1"

    async def _stream_raw(self, request, key: str, key_index: int) -> AsyncIterator[str]:
        raise UpstreamRateLimitError(retry_after="60")
        yield ""  # pragma: no cover


class _FakeOkProvider(BaseProvider):
    def __init__(self, name: str, label: str = "ok") -> None:
        self.name = name
        self.provider_name = name
        self.base_url = "https://example.com/v1"
        self._label = label

    async def _stream_raw(self, request, key: str, key_index: int) -> AsyncIterator[str]:
        yield (
            'event: content_block_delta\n'
            f'data: {{"type":"content_block_delta","delta":{{"type":"text_delta","text":"{self._label}"}}}}\n\n'
        )


@pytest.mark.asyncio
async def test_chained_multi_hop_429_failover_preserves_both_failed_keys():
    reg = ProviderRegistry()
    cm = CooldownManager()

    p_a = _Fake429Provider("provider_a")
    p_b = _Fake429Provider("provider_b")
    p_c = _FakeOkProvider("provider_c", label="from-c")

    pool_a = KeyPool("provider_a", ["ka"], _profile("a"), cooldown_tracker=cm)
    pool_b = KeyPool("provider_b", ["kb"], _profile("b"), cooldown_tracker=cm)
    pool_c = KeyPool("provider_c", ["kc"], _profile("c"), cooldown_tracker=cm)

    reg._register("provider_a", p_a, pool_a)
    reg._register("provider_b", p_b, pool_b)
    reg._register("provider_c", p_c, pool_c)

    order = [("provider_a", p_a, "ka"), ("provider_b", p_b, "kb"), ("provider_c", p_c, "kc")]

    async def _select(*args, exclude=None, **kwargs):
        exclude = exclude or set()
        for name, prov, key in order:
            if name not in exclude and not cm.is_cooling(name, 0):
                return prov, key, 0
        return None

    req = {
        "model": "claude-sonnet-4-5",
        "max_tokens": 32,
        "messages": [{"role": "user", "content": "hello"}],
    }

    with (
        patch("clasp.providers.registry.get_registry", return_value=reg),
        patch("clasp.queue.absorber.selector.select", side_effect=_select),
        patch("clasp.api.service.get_cache", return_value=None),
        patch("clasp.api.service.get_settings", return_value=None),
    ):
        chunks = [c async for c in dispatch_stream(req, select_fn=_select)]

    assert any(b"from-c" in c for c in chunks)
    # Both A and B must remain cooling with streak=1; C must stay clean.
    assert cm.is_cooling("provider_a", 0) is True
    assert cm.is_cooling("provider_b", 0) is True
    assert cm.is_cooling("provider_c", 0) is False
    assert await pool_a.circuit_breakers[0].get_consecutive_429s() == 1
    assert await pool_b.circuit_breakers[0].get_consecutive_429s() == 1
    assert await pool_c.circuit_breakers[0].get_consecutive_429s() == 0


@pytest.mark.asyncio
async def test_sse_hold_emits_keepalive_and_recovers_after_cooldown_cleared():
    reg = ProviderRegistry()
    cm = CooldownManager()
    qm = QueueManager(max_wait_seconds=5.0, drain_poll_interval=0.03)

    p_ok = _FakeOkProvider("provider_r", label="recovered")
    pool = KeyPool("provider_r", ["kr"], _profile("r"), cooldown_tracker=cm)
    reg._register("provider_r", p_ok, pool)

    cfg = SelectorConfig(
        provider_chain=["provider_r"],
        providers={"provider_r": ProviderEnableConfig(enabled=True)},
    )
    areq = AnthropicRequest(
        body={"model": "anthropic/provider_r/test-model", "messages": [{"role": "user", "content": "hi"}]},
        type=RequestType.INTERACTIVE,
        priority=0,
    )

    drain_task = asyncio.create_task(
        qm.drain_task(config=cfg, registry=reg, cooldown_mgr=cm)
    )

    async def _recover_soon():
        await asyncio.sleep(0.12)
        cm.reset("provider_r", 0)

    recover_task = asyncio.create_task(_recover_soon())
    try:
        chunks = [
            c
            async for c in on_upstream_429(
                areq,
                failed_provider="provider_r",
                failed_key_index=0,
                retry_after_header="30",
                config=cfg,
                registry=reg,
                cooldown_mgr=cm,
                queue_mgr=qm,
                keepalive_interval_seconds=0.04,
            )
        ]
    finally:
        await recover_task
        drain_task.cancel()
        try:
            await drain_task
        except asyncio.CancelledError:
            pass

    assert any(c.startswith(": keep-alive") for c in chunks)
    assert any("recovered" in c for c in chunks)


@pytest.mark.asyncio
async def test_priority_queue_drains_interactive_before_tool_and_background():
    served: list[str] = []

    class _RecordingProvider:
        name = "rec"
        provider_name = "rec"

        async def stream(self, request, key: str, key_index: int) -> AsyncIterator[str]:
            tag = request.body["messages"][0]["content"]
            served.append(tag)
            yield f"data: {tag}\n\n"

    reg = ProviderRegistry()
    cm = CooldownManager()
    qm = QueueManager(max_wait_seconds=5.0, drain_poll_interval=0.02)
    prov = _RecordingProvider()
    pool = KeyPool("rec", ["k"], _profile("rec"), cooldown_tracker=cm)
    reg._register("rec", prov, pool)

    # Start blocked so all three enqueue before draining begins.
    cm.on_429("rec", 0, "60")
    cfg = SelectorConfig(
        provider_chain=["rec"],
        providers={"rec": ProviderEnableConfig(enabled=True)},
    )
    loop = asyncio.get_running_loop()
    now = time.monotonic()

    for label, prio in (("bg", 2), ("tool", 1), ("interactive", 0)):
        areq = AnthropicRequest(
            body={"model": "anthropic/rec/test-model", "messages": [{"role": "user", "content": label}]},
            type=RequestType.INTERACTIVE,
            priority=prio,
        )
        await qm.enqueue(
            QueuedRequest(request=areq, future=loop.create_future(), priority=prio, enqueued_at=now)
        )

    drain_task = asyncio.create_task(
        qm.drain_task(config=cfg, registry=reg, cooldown_mgr=cm)
    )
    try:
        cm.reset("rec", 0)
        aborted = await qm.drain_gracefully(timeout_seconds=2.0)
        assert aborted == 0
        assert served == ["interactive", "tool", "bg"]

        late_req = AnthropicRequest(
            body={"model": "anthropic/rec/test-model", "messages": [{"role": "user", "content": "late"}]},
            type=RequestType.INTERACTIVE,
            priority=0,
        )
        late = QueuedRequest(
            request=late_req, future=loop.create_future(), priority=0, enqueued_at=now
        )
        await qm.enqueue(late)
        assert isinstance(late.future.exception(), QueueShutdownError)
    finally:
        drain_task.cancel()
        try:
            await drain_task
        except asyncio.CancelledError:
            pass


@pytest.mark.asyncio
async def test_config_watcher_hot_reload_updates_registry_and_selector(tmp_path: Path):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        """
provider_chain:
  - nvidia_nim
  - groq
providers:
  nvidia_nim:
    enabled: true
    keys: ["nv-test-key"]
  groq:
    enabled: false
    keys: ["gsk-test-key"]
""".strip(),
        encoding="utf-8",
    )

    old_env = os.environ.get("CLASP_CONFIG_PATH")
    os.environ["CLASP_CONFIG_PATH"] = str(cfg_path)
    get_settings.cache_clear()
    try:
        initial = get_settings()
        selector_cfg = build_selector_config(initial)
        reg = rebuild(initial)
        assert reg.all_enabled() == ["nvidia_nim"]

        sse_q: asyncio.Queue[dict] = asyncio.Queue()
        watcher = ConfigWatcher(sse_queue=sse_q)

        async def _on_reload(new_settings) -> None:
            nonlocal reg
            reg = rebuild(new_settings)
            updated = build_selector_config(new_settings)
            selector_cfg.provider_chain = updated.provider_chain
            selector_cfg.providers = updated.providers

        watcher.add_callback(_on_reload)

        # Flip groq ON and nvidia_nim OFF, then trigger reload.
        cfg_path.write_text(
            """
provider_chain:
  - groq
  - nvidia_nim
providers:
  nvidia_nim:
    enabled: false
    keys: ["nv-test-key"]
  groq:
    enabled: true
    keys: ["gsk-test-key"]
""".strip(),
            encoding="utf-8",
        )
        await watcher.trigger_reload()

        assert reg.all_enabled() == ["groq"]
        assert selector_cfg.provider_chain == ["groq", "nvidia_nim"]
        assert selector_cfg.providers["groq"].enabled is True
        assert selector_cfg.providers["nvidia_nim"].enabled is False
        event = sse_q.get_nowait()
        assert event["event"] == "config_reloaded"
    finally:
        if old_env is not None:
            os.environ["CLASP_CONFIG_PATH"] = old_env
        else:
            os.environ.pop("CLASP_CONFIG_PATH", None)
        get_settings.cache_clear()
