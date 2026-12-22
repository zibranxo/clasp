# Contributing to CLASP

Thanks for contributing. Keep pull requests focused, small, and backed by tests.

## Development Setup

Requires Python 3.11+ and [`uv`](https://github.com/astral-sh/uv).

```bash
git clone https://github.com/zibranxo/clasp.git
cd clasp
uv sync --extra dev
```

Optional extras:

```bash
uv sync --extra semantic   # sentence-transformers + faiss-cpu
uv sync --extra vault      # cryptography for `clasp vault` CLI
```

## Running Tests

```bash
# Full suite
uv run pytest --tb=short -q

# Targeted runs
uv run pytest tests/unit/test_key_pool.py -v
uv run pytest tests/integration/ -v
```

New features and bug fixes should include a targeted unit or integration test that fails before the change and passes after.

## Project Invariants

Respect these contracts when changing core modules:

- **Soft throttle vs. circuit breaker:** a full local `TokenBucket` (soft threshold) must only mark a key `soft_throttled` and skip/queue it. Never trip a key's circuit breaker from local pacing alone; reserve breaker strikes and cooldowns for upstream `429`, `5xx`, and timeout failures.
- **Absorbed 429 outcome attribution:** never call `record_success()` on a key whose `429` was absorbed via failover or queueing. Credit `record_success()`, TPM reconciliation, and telemetry only to the provider/key that actually served the response (see `stream_outcome_var` in `clasp/providers/base.py`).
- **Context-scoped semantic cache:** semantic lookups must remain partitioned by the SHA-256 context key covering `model`, `system`, name-sorted `tools`, `tool_choice`, sampling parameters, and `messages[:-1]`. Non-text blocks and oversized queries must bypass the semantic cache.
- **Cache before routing:** exact and semantic cache lookups run before provider selection and bucket deduction so hits never consume upstream quota.
- **Fail-closed auth:** `ServerConfig.api_key` defaults to `""`. Do not reintroduce a hardcoded bearer token default.
- **Graceful shutdown:** shutdown paths must call `QueueManager.drain_gracefully()` before cancelling `drain_task` and must flush `~/.clasp/ratelimit.json`.
- **Offline-safe imports:** do not trigger network downloads (for example, `tiktoken.get_encoding`) at module import time.
- **Local secrets and artifacts:** never commit API keys, `*.db` files, `.agents/`, or local scratch scripts.

## Adding a Provider Profile

1. Add the `ProviderProfile` entry in `clasp/config/provider_catalog.py` (verify `transport` matches the actual API: `openai_chat` or `anthropic_messages`).
2. Add the default config entry in `clasp/config/settings.py` if needed.
3. Map the provider class in `clasp/providers/registry.py` (`PROVIDER_CLASS_MAP`).
4. Add or update coverage in `tests/unit/test_provider_catalog.py` and `tests/unit/test_registry.py`.
5. Update the provider table in `README.md`.

## Upstream Attribution

CLASP builds on `Alishahryar1/free-claude-code` (MIT). When editing derived modules (`clasp/messaging/`, `clasp/core/anthropic/sse.py`, `clasp/api/web_tools/`, `clasp/providers/nvidia_nim_voice.py`, and related tests), preserve upstream copyright and attribution notices. Do not remove credits in `README.md` or `LICENSE`.

## Branch and Commit Style

- Branch from `main`: `fix/<short-name>`, `feat/<short-name>`, `test/<short-name>`, `docs/<short-name>`, `chore/<short-name>`.
- Use Conventional Commit messages (`fix(ratelimit): ...`, `feat(queue): ...`, `test(integration): ...`).
- Keep commits small and single-purpose. Avoid unrelated formatting churn.

## Pull Request Process

1. Open a focused PR against `main` using the PR template.
2. Include the exact test command(s) and output you ran.
3. Wait for CI (`.github/workflows/ci.yml`) to pass before requesting review.
