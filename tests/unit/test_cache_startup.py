"""
tests/unit/test_cache_startup.py
================================
Verify server lifespan initializes ResponseCache when enabled and skips when disabled.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI

import clasp.cache.response_cache as rc
from clasp.config.settings import CacheConfig, Settings
from clasp.server import lifespan


@pytest.mark.asyncio
async def test_lifespan_initializes_response_cache_when_enabled(tmp_path: Path):
    db_file = tmp_path / "cache.db"
    settings = Settings(
        cache=CacheConfig(
            enabled=True,
            sqlite_path=str(db_file),
            memory_max_entries=123,
            sqlite_ttl_seconds=60,
        )
    )
    app = FastAPI()

    with (
        patch("clasp.config.settings.get_settings", return_value=settings),
        patch("clasp.providers.registry.build_registry"),
        patch("clasp.ratelimit.persistence.load_state", return_value={}),
        patch("clasp.ratelimit.persistence.save_state") as mock_save,
        patch("clasp.config.watcher.ConfigWatcher.run", return_value=_idle_coro()),
    ):
        async with lifespan(app):
            cache = rc.get_cache()
            assert cache is not None
            assert app.state.cache is cache
            assert cache._max_entries == 123
            assert cache._ttl == 60
        assert mock_save.called

    # Clean singleton so other tests aren't affected.
    rc._cache = None


@pytest.mark.asyncio
async def test_lifespan_skips_response_cache_when_disabled():
    rc._cache = None
    settings = Settings(cache=CacheConfig(enabled=False))
    app = FastAPI()

    with (
        patch("clasp.config.settings.get_settings", return_value=settings),
        patch("clasp.providers.registry.build_registry"),
        patch("clasp.ratelimit.persistence.load_state", return_value={}),
        patch("clasp.ratelimit.persistence.save_state"),
        patch("clasp.config.watcher.ConfigWatcher.run", return_value=_idle_coro()),
    ):
        async with lifespan(app):
            assert rc.get_cache() is None
            assert app.state.cache is None


async def _idle_coro():
    import asyncio

    await asyncio.Event().wait()
