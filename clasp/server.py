"""
clasp/server.py

FastAPI app factory for the CLASP proxy server.

Startup responsibilities (via the lifespan context manager):
  - Build the process-wide `SelectorConfig`, `ProviderRegistry`, and
    `CooldownManager` that the routing/absorber pipeline shares.
  - Start `QueueManager.drain_task()` as a background asyncio task so
    requests queued by `queue.absorber.on_upstream_429()` (because every
    provider was unavailable at the moment they arrived) get dispatched the
    instant a provider recovers, without any caller having to poll.
  - Cancel that background task cleanly on shutdown.

Anything not explicitly part of this task (mounting `internal/routes.py`,
the `IPGuard` middleware, `config.watcher`'s hot-reload task, the static UI
routes) is left as a clearly-marked follow-up — see the TODOs below — since
those modules don't exist in this codebase yet.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

__version__ = "0.1.0"

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

from clasp.api.proxy_routes import router as proxy_router
from clasp.providers.registry import ProviderRegistry, get_registry
from clasp.queue.manager import QueueManager, get_queue_manager
from clasp.ratelimit.cooldown import CooldownManager, get_cooldown_manager
from clasp.router.types import ProviderEnableConfig, SelectorConfig


def build_selector_config(settings) -> SelectorConfig:
    """
    Build the `SelectorConfig` the routing pipeline will use for the life of
    this process, based on the current settings.
    """
    return SelectorConfig(
        provider_chain=settings.provider_chain,
        providers={
            name: ProviderEnableConfig(enabled=p.enabled)
            for name, p in settings.providers.items()
        },
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup: launch the queue drain task. Shutdown: cancel it cleanly."""
    from clasp.cache.response_cache import init_cache
    from clasp.config.settings import get_settings
    from clasp.config.watcher import get_watcher
    from clasp.providers.registry import build_registry, rebuild

    settings = get_settings()
    build_registry(settings)

    # Initialise two-tier response cache (LRU + SQLite) when enabled.
    if settings.cache.enabled:
        app.state.cache = init_cache(
            db_path=Path(settings.cache.sqlite_path).expanduser(),
            memory_max_entries=settings.cache.memory_max_entries,
            ttl_seconds=settings.cache.sqlite_ttl_seconds,
        )
        logger.info(
            "response cache initialised",
            sqlite_path=str(Path(settings.cache.sqlite_path).expanduser()),
            memory_max=settings.cache.memory_max_entries,
            ttl_seconds=settings.cache.sqlite_ttl_seconds,
        )
    else:
        app.state.cache = None
        logger.info("response cache disabled via config")

    registry: ProviderRegistry = get_registry()
    refresh_task = asyncio.create_task(registry.refresh_model_lists(settings))
    logger.info("background model list refresh task started")

    config: SelectorConfig = build_selector_config(settings)
    cooldown_mgr: CooldownManager = get_cooldown_manager()
    queue_mgr: QueueManager = get_queue_manager()

    app.state.selector_config = config
    app.state.registry = registry
    app.state.cooldown_mgr = cooldown_mgr
    app.state.queue_mgr = queue_mgr

    from clasp.ratelimit.persistence import load_state, periodic_save_task, save_state
    from clasp.telemetry import get_daily_counters, set_daily_counters

    # Load persistent state (cooldowns + failure counts + daily metrics)
    loaded_counters = await asyncio.to_thread(load_state, cooldown_mgr)
    set_daily_counters(loaded_counters)

    # Start background task to persist state periodically
    save_task = asyncio.create_task(
        periodic_save_task(cooldown_mgr, daily_counters_provider=get_daily_counters)
    )
    logger.info("periodic state save task started")

    drain_task = asyncio.create_task(
        queue_mgr.drain_task(
            config=config,
            registry=registry,
            cooldown_mgr=cooldown_mgr,
        )
    )
    logger.info("queue drain task started")

    # Wire ConfigWatcher hot-reload so edits to config.yaml rebuild the
    # registry and refresh SelectorConfig in place.
    async def _on_config_reload(new_settings) -> None:
        nonlocal registry
        new_registry = rebuild(new_settings)
        new_selector = build_selector_config(new_settings)
        config.provider_chain = new_selector.provider_chain
        config.providers = new_selector.providers
        app.state.registry = new_registry
        registry = new_registry
        logger.info("hot-reload applied to registry and selector config")

    watcher = get_watcher()
    watcher.add_callback(_on_config_reload)
    watcher_task = asyncio.create_task(watcher.run())
    logger.info("config watcher task started")

    try:
        yield
    finally:
        watcher.remove_callback(_on_config_reload)
        # Gracefully drain queued requests before cancelling drain_task so
        # in-flight SSE clients get either their response or a clean shutdown error.
        try:
            aborted = await queue_mgr.drain_gracefully(timeout_seconds=10.0)
            if aborted:
                logger.info("aborted unresolved queued requests on shutdown", count=aborted)
        except Exception as e:
            logger.warning(f"Error draining queue on shutdown: {e}")

        for task in (drain_task, save_task, watcher_task, refresh_task):
            task.cancel()
        try:
            await asyncio.gather(
                drain_task, save_task, watcher_task, refresh_task, return_exceptions=True
            )
        except Exception as e:
            logger.warning(f"Error shutting down background tasks: {e}")
        logger.info("background tasks stopped")

        # Flush latest cooldowns/failure counts/daily counters before exit.
        try:
            await asyncio.to_thread(
                save_state, cooldown_mgr, daily_counters=get_daily_counters()
            )
        except Exception as e:
            logger.warning(f"Error flushing rate limit state on shutdown: {e}")

        # ── ADOPTED FROM V2: Flush async log sinks before process exit ────
        from loguru import logger as _log
        try:
            await asyncio.to_thread(_log.complete)
        except Exception:
            pass


def create_app(debug: bool = False) -> FastAPI:
    """Build and return the FastAPI application."""
    app = FastAPI(title="CLASP", lifespan=lifespan, debug=debug)

    # ── ADOPTED FROM V2: CORS verification for local loopback tools ───────
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:8082"],
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-Id"],
    )

    app.include_router(proxy_router)

    # Add security headers middleware
    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["X-XSS-Protection"] = "0"
        return response

    try:
        from clasp.utils.ip_guard import IPGuard
        app.add_middleware(IPGuard)
    except ImportError:
        pass

    try:
        from clasp.internal.routes import router as internal_router
        app.include_router(internal_router)
    except ImportError:
        pass

    try:
        from clasp.ui.routes import router as ui_router, mount_static
        app.include_router(ui_router)
        mount_static(app)
        logger.info("UI routes mounted successfully")
    except ImportError as e:
        logger.error(f"Failed to import UI routes: {e}")
    except Exception as e:
        logger.error(f"Failed to mount UI routes: {e}")

    return app


app = create_app()