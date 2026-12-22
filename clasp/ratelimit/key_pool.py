"""
clasp/ratelimit/key_pool.py

KeyPool — N keys per provider, each with its own TokenBucket and
CircuitBreaker, sharing one CooldownManager (cooldowns are keyed
(provider, key_index), so one manager instance can serve every key in
every pool). This is what lets "add 3 NIM accounts" multiply free quota
3x instead of just rotating through the same shared limit.

`pick_key()` and `health_summary()` follow plan.md Section 12's
reference code directly; `_key_status()`/`_redact()` aren't given
concrete code there, so they're straightforward fill-ins.

Atomic admission
-----------------
`pick_key()` calls `bucket.try_consume()` — the atomic check-and-deduct
method — rather than the separate `can_consume()` + `consume()` pair.
This eliminates the check-then-consume race under concurrent load (the
outer `_lock` on `KeyPool` serialises the full round-robin scan, while
`try_consume()` ensures no window opens between checking and deducting
within a single key's bucket).
"""

from __future__ import annotations

import asyncio

from loguru import logger

from clasp.config.provider_catalog import ProviderProfile
from clasp.ratelimit import cooldown as cooldown_module
from clasp.ratelimit.bucket import TokenBucket
from clasp.ratelimit.circuit_breaker import CircuitBreaker
from clasp.ratelimit.cooldown import CooldownManager


class KeyPool:
    def __init__(
        self,
        provider_name: str,
        keys: list[str],
        profile: ProviderProfile,
        *,
        cooldown_tracker: CooldownManager | None = None,
    ) -> None:
        """
        Args:
            cooldown_tracker: Defaults to the process-wide singleton
                (`cooldown.get_cooldown_manager()`).  Pass an explicit
                `CooldownManager()` instance for isolated tests.
        """
        self.provider_name = provider_name
        self.keys = keys
        self.profile = profile
        self.buckets = [
            TokenBucket(profile.rpm_limit, profile.tpm_limit, profile.rpm_soft_threshold)
            for _ in keys
        ]
        self.circuit_breakers = [CircuitBreaker(profile) for _ in keys]
        self._cooldown: CooldownManager = (
            cooldown_tracker or cooldown_module.get_cooldown_manager()
        )
        self._rr = 0
        self._lock = asyncio.Lock()

    def __len__(self) -> int:
        return len(self.keys)

    # ------------------------------------------------------------------ #
    # Selection
    # ------------------------------------------------------------------ #

    async def pick_key(self, estimated_tokens: int = 0) -> tuple[str, int] | None:
        """
        Round-robin over healthy keys. Returns (api_key, index), or None
        if every key is currently cooling, circuit-open, or out of
        bucket capacity.

        Uses ``bucket.try_consume()`` for atomic check-and-deduct so no
        two concurrent callers can both pass admission before either has
        deducted from the bucket.
        """
        if not self.keys:
            return None

        async with self._lock:
            for _ in range(len(self.keys)):
                idx = self._rr % len(self.keys)
                self._rr += 1

                if self._cooldown.is_cooling(self.provider_name, idx):
                    continue

                if not await self.circuit_breakers[idx].is_closed():
                    continue

                # Atomic check-and-consume — no race between check and deduct.
                if not await self.buckets[idx].try_consume(estimated_tokens):
                    wait_s = round(await self.buckets[idx].seconds_until_available(), 2)
                    logger.debug(
                        "key_pool: local_soft_throttle — skipping key without tripping breaker",
                        provider=self.provider_name,
                        key_index=idx,
                        bucket_wait_seconds=wait_s,
                    )
                    continue

                # Log warning if this consumption pushed the bucket into
                # soft-limited territory (observability only).
                if self.buckets[idx].near_soft_threshold:
                    logger.warning(
                        "key_pool: provider near RPM soft threshold",
                        provider=self.provider_name,
                        key_index=idx,
                        rpm_used=self.buckets[idx].rpm_used,
                        rpm_limit=self.buckets[idx].rpm_capacity,
                        soft_threshold=self.buckets[idx].soft_threshold,
                        utilization_pct=round(self.buckets[idx].rpm_utilization * 100, 1),
                    )

                return self.keys[idx], idx

        return None

    # ------------------------------------------------------------------ #
    # Outcome feedback (called by the provider/absorber layer once a
    # request using a given key index completes)
    # ------------------------------------------------------------------ #

    async def record_success(self, key_index: int) -> None:
        await self.circuit_breakers[key_index].record_success()
        self._cooldown.reset(self.provider_name, key_index)

    async def record_429(self, key_index: int, retry_after_header: str | None) -> float:
        await self.circuit_breakers[key_index].record_429()
        return self._cooldown.on_429(self.provider_name, key_index, retry_after_header)

    async def record_timeout(self, key_index: int) -> None:
        await self.circuit_breakers[key_index].record_timeout()

    async def record_error(self, key_index: int) -> None:
        await self.circuit_breakers[key_index].record_error()

    # ------------------------------------------------------------------ #
    # Health / introspection
    # ------------------------------------------------------------------ #

    async def health_summary(self) -> dict:
        healthy_count = 0
        soft_throttled_count = 0
        keys_info = []
        for i in range(len(self.keys)):
            status = await self._key_status(i)
            if status in ("healthy", "recovering", "soft_throttled"):
                healthy_count += 1
            if status == "soft_throttled":
                soft_throttled_count += 1
            bucket_wait = (
                round(await self.buckets[i].seconds_until_available(), 2)
                if status == "soft_throttled"
                else 0.0
            )
            keys_info.append({
                "index": i,
                "redacted": _redact(self.keys[i]),
                "status": status,
                "rpm_used": self.buckets[i].rpm_used,
                "rpm_limit": self.buckets[i].rpm_capacity,
                "recovery_in": self._cooldown.seconds_remaining(self.provider_name, i),
                "bucket_wait_seconds": bucket_wait,
            })

        return {
            "total": len(self.keys),
            "healthy": healthy_count,
            "soft_throttled": soft_throttled_count,
            "keys": keys_info,
        }

    async def _key_status(self, index: int) -> str:
        if self._cooldown.is_cooling(self.provider_name, index):
            return "cooling"
        cb_state = await self.circuit_breakers[index].get_state()
        if cb_state == "open":
            return "circuit_open"
        if cb_state == "half_open":
            return "recovering"
        if not await self.buckets[index].can_consume(0):
            return "soft_throttled"
        return "healthy"


def _redact(key: str) -> str:
    if len(key) <= 8:
        return "***"
    return key[:6] + "***" + key[-4:]