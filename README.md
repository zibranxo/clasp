# CLASP (Claude API Switching Proxy)

![Version](https://img.shields.io/badge/version-0.1.0-333333?style=flat-square)
![Python](https://img.shields.io/badge/python-3.11+-3776ab?style=flat-square)
![FastAPI](https://img.shields.io/badge/framework-FastAPI-009688?style=flat-square)
![Providers](https://img.shields.io/badge/providers-18-555555?style=flat-square)
![Tests](https://img.shields.io/badge/tests-957%20passed%20%7C%2041%20skipped-2e7d32?style=flat-square)

Local multi-provider proxy for Anthropic-compatible clients (Claude Code, OpenAI Responses / Codex). Tracks per-key RPM and TPM budgets, rotates across multiple API keys per provider, absorbs upstream `429` responses via failover or SSE-held queueing, and caches responses locally.

[Quick Start](#quick-start) | [Architecture](#architecture) | [Configuration](#configuration) | [Providers](#supported-providers) | [Remote Bots](#remote-access-and-messaging-bots) | [Tests](#running-tests) | [Attribution](#credits-and-attribution)

## Overview

Free-tier LLM endpoints fail under agent workloads because clients like Claude Code issue frequent background requests (quota probes, title generation, prefix classification, token counts) alongside coding turns. CLASP sits on `127.0.0.1:8082` between the client and 18 configured providers:

- Answers trivial startup probes locally without spending upstream quota.
- Checks an exact-match two-tier cache (in-memory LRU + SQLite WAL) before routing or consuming bucket tokens.
- Tracks per-key RPM/TPM consumption with a configurable soft threshold (default 80%).
- Fails over across a configured `provider_chain` on soft throttle or upstream `429`, keeping the original failed key's cooldown and circuit-breaker state intact.
- Queues requests in an `asyncio.PriorityQueue` when no provider has capacity and holds the SSE connection open with keep-alive comments until a provider recovers or `max_queue_wait_seconds` expires.

Requests still fail if credentials are invalid, all providers are exhausted past the queue timeout, or an upstream returns a non-retriable error.

## Quick Start

Requires Python 3.11+ and [`uv`](https://github.com/astral-sh/uv).

```bash
git clone https://github.com/zibranxo/clasp.git
cd clasp
uv sync

# Create ~/.clasp/config.yaml and configure provider keys
uv run clasp init

# Start the local proxy and web UI on 127.0.0.1:8082
uv run clasp server

# In another terminal, launch Claude Code through CLASP
uv run clasp claude
```

## Architecture

```mermaid
flowchart TB
    Client(["Claude Code / Codex / Anthropic-compatible client"])

    subgraph CLASP ["CLASP (127.0.0.1:8082)"]
        direction TB

        subgraph FastPath ["Local Fast Path"]
            Mocks["Probe Handlers\n(quota, prefix, title, suggestion, filepath)"]
            WebTools["Local Web Tools\n(DuckDuckGo Lite, DNS-pinned fetch)"]
        end

        Cache["Response Cache\n(LRU + SQLite WAL, opt-in semantic cache)"]
        Decoder["Model ID Decoder\nanthropic/{p}/{m}\nclaude-3-clasp-no-thinking/{p}/{m}"]
        Router["Provider Router + Failover Chain"]

        subgraph RateLimitEngine ["Rate Limit Engine"]
            TokenBucket["Token Bucket (RPM + TPM)"]
            KeyPool["Multi-Key Pool (round-robin)"]
            CircuitBreaker["Circuit Breaker (per key)"]
            PriorityQueue["Priority Queue (429 absorber)"]
            SSEHold["SSE Hold (keep-alive comments)"]
        end

        Translator["Protocol Translator\nAnthropic / OpenAI Chat / Responses"]
    end

    subgraph Upstream ["18 Configured Providers"]
        NIM["NVIDIA NIM"]
        DS["DeepSeek"]
        Gem["Gemini"]
        Kimi["Kimi"]
        OR["OpenRouter"]
        Local["Ollama / LM Studio / llama.cpp"]
        More["+ 10 more"]
    end

    Client == "POST /v1/messages\nPOST /v1/responses" ==> CLASP
    CLASP --> FastPath
    CLASP --> Cache --> Decoder --> Router --> RateLimitEngine --> Translator
    Translator ==> Upstream
```

### Request Pipeline

1. **Exact cache lookup** (`clasp/cache/response_cache.py`): checks in-memory LRU, then SQLite WAL. Cache hits skip routing, optimizer, bucket deduction, and upstream I/O. Initialized during server lifespan when `cache.enabled` is true.
2. **Opt-in semantic cache** (`clasp/cache/semantic_cache.py`): disabled by default (`semantic_enabled: false`). See [Semantic Cache](#semantic-cache-optional).
3. **Probe short-circuits** (`clasp/api/optimization_handlers.py`): handles trivial startup calls locally without hitting upstream APIs.
4. **Local web tool interception** (`clasp/api/web_tools/`): when `enable_web_server_tools: true`, intercepts `web_search` and `web_fetch` locally.
5. **Model ID decoding and routing** (`clasp/router/`): decodes `anthropic/{provider}/{model}` and `claude-3-clasp-no-thinking/{provider}/{model}` and selects an eligible provider/key from `provider_chain`.
6. **Payload optimization** (`clasp/optimizer/`): optional context pruning (`keep_edges`), system prompt deduplication, and thinking-block stripping.
7. **Streaming, 429 absorption, and outcome feedback** (`clasp/providers/base.py`, `clasp/queue/absorber.py`, `clasp/api/service.py`): tracks the actual serving provider/key via `stream_outcome_var` (`ContextVar`) so absorbed `429` failovers never call `record_success()` on the failed key.

## Rate Limit Engine and 429 Handling

### Token Bucket (`clasp/ratelimit/bucket.py`)

Each `(provider, key_index)` gets a dual-dimension `TokenBucket` tracking RPM and (when configured) TPM with lazy monotonic refill under an `asyncio.Lock`. Admission uses `try_consume()` to avoid check-then-deduct races.

Once utilization reaches the soft threshold (default 80%), `KeyPool` marks the key `soft_throttled` and reports `bucket_wait_seconds` in `health_summary()`. A full bucket skips the key without tripping its circuit breaker.

### Circuit Breaker and Key Pool (`clasp/ratelimit/circuit_breaker.py`, `clasp/ratelimit/key_pool.py`)

`KeyPool` rotates round-robin across healthy keys. Each key has an independent `CircuitBreaker` (`CLOSED -> OPEN -> HALF_OPEN`) with exponential backoff (capped at 600 s). Trip conditions:

- 3 consecutive `429` responses
- 5 consecutive timeouts
- Error rate > 50% over the last 10 requests (minimum 5 samples)

Key status values returned by `health_summary()` are distinct: `healthy`, `soft_throttled`, `recovering`, `cooling`, and `circuit_open`.

### 429 Absorption Flow

```text
Local soft threshold reached
  -> mark key soft_throttled, expose bucket_wait_seconds
  -> skip to next key or provider (no circuit-breaker strike)

Upstream 429 received
  -> pool.record_429(failed_key_index, retry_after)
  -> try immediate failover to next available provider in chain
     -> serving key receives record_success(), TPM reconciliation, and telemetry
     -> failed key retains its cooldown and consecutive-429 count
  -> if no provider is available:
     -> enqueue in PriorityQueue (0=interactive, 1=tool_use, 2=background)
     -> hold SSE stream open with `: keep-alive elapsed=Ns` comments
     -> drain_task dispatches when a provider recovers, or emits overloaded_error on timeout
```

### Graceful Shutdown and Persistence

On `SIGTERM` / shutdown (`clasp/server.py`, `clasp/queue/manager.py`):

1. `QueueManager.drain_gracefully(timeout_seconds=10.0)` sets `_draining = True` to reject new enqueues, waits up to 10 seconds for in-flight queued requests to finish, and resolves any still-pending futures with `QueueShutdownError`.
2. Background tasks (`drain_task`, `save_task`, `watcher_task`, `refresh_task`) are cancelled and gathered.
3. Cooldown timers, failure counts, and daily usage counters are flushed atomically to `~/.clasp/ratelimit.json` (`clasp/ratelimit/persistence.py`). Periodic saves also run in the background while the server is up. Circuit-breaker counters and token-bucket levels are in-memory only and reset on restart.

### Config Hot-Reload

`ConfigWatcher` (`clasp/config/watcher.py`) watches `~/.clasp/config.yaml` (or `CLASP_CONFIG_PATH`) using `watchfiles` with 300 ms debouncing. On change, it clears the settings cache, rebuilds `ProviderRegistry`, and updates `SelectorConfig` in place.

## Configuration

Config path: `~/.clasp/config.yaml` (override with `CLASP_CONFIG_PATH` or `--config`).

```yaml
provider_chain:
  - nvidia_nim
  - deepseek
  - gemini
  - groq

providers:
  nvidia_nim:
    enabled: true
    keys:
      - <YOUR_NIM_KEY_1>
      - <YOUR_NIM_KEY_2>
    rpm_limit: 40
    soft_threshold_pct: 80

  deepseek:
    enabled: true
    keys: [<YOUR_DEEPSEEK_KEY>]
    rpm_limit: 60

  gemini:
    enabled: true
    keys: [<YOUR_GEMINI_KEY>]
    rpm_limit: 15
    tpm_limit: 1000000

  groq:
    enabled: true
    keys: [<YOUR_GROQ_KEY>]
    rpm_limit: 30

# Optional feature flags
fast_prefix_detection: true
enable_title_generation_skip: true
enable_web_server_tools: false
```

`ServerConfig.api_key` defaults to `""` (fail-closed) until set in config or via `CLASP_API_KEY`.

## Supported Providers

Catalog defined in `clasp/config/provider_catalog.py` (18 profiles total).

### Hosted Providers

| Provider | Key | Transport | Default Limits | Notes |
|---|---|---|---|---|
| NVIDIA NIM | `nvidia_nim` | OpenAI Chat | 40 RPM | Reasoning models |
| Google Gemini | `gemini` | OpenAI Chat | 15 RPM, 1M TPM | OpenAI-compatible endpoint |
| Cerebras | `cerebras` | OpenAI Chat | 30 RPM, 60k TPM | Low-latency inference |
| Groq | `groq` | OpenAI Chat | 30 RPM, 6k TPM | Fast inference |
| Mistral | `mistral` | OpenAI Chat | 30 RPM | General purpose |
| Mistral Codestral | `mistral_codestral` | OpenAI Chat | 30 RPM | Code models |
| Fireworks AI | `fireworks` | Anthropic Messages | 600 RPM | Native Anthropic format |
| DeepSeek | `deepseek` | Anthropic Messages | 60 RPM | Strips unsupported attachments |
| Kimi (Moonshot AI) | `kimi` | Anthropic Messages | 30 RPM | Anthropic-compatible |
| OpenCode Zen | `opencode` | OpenAI Chat | 30 RPM | Gateway |
| OpenCode Go | `opencode_go` | OpenAI Chat | 30 RPM | Gateway |
| Wafer | `wafer` | Anthropic Messages | 30 RPM | Wafer Pass |
| Z.ai | `zai` | Anthropic Messages | 60 RPM | Anthropic-compatible |
| Together AI | `together` | OpenAI Chat | 60 RPM | Multi-model |
| OpenRouter | `openrouter` | Anthropic Messages | 20 RPM | Model aggregator |

### Local / Self-Hosted

| Provider | Key | Transport | Default Base URL |
|---|---|---|---|
| Ollama | `ollama` | OpenAI Chat | `http://localhost:11434/v1` |
| LM Studio | `lm_studio` | OpenAI Chat | `http://localhost:1234/v1` |
| llama.cpp | `llamacpp` | OpenAI Chat | `http://localhost:8080/v1` |

## Dynamic Model Selector and Responses API

`GET /v1/models` exposes models from configured providers in two gateway ID formats:

```text
anthropic/{provider}/{model_id}
claude-3-clasp-no-thinking/{provider}/{model_id}
```

Example inside Claude Code:

```text
/model claude-3-clasp-no-thinking/deepseek/deepseek-reasoner
```

The `claude-3-clasp-no-thinking` prefix suppresses extended thinking when supported by the target provider (Anthropic-native models are excluded from that prefix).

`POST /v1/responses` (`clasp/core/openai_responses/`) provides streaming OpenAI Responses API compatibility for Codex by translating requests/responses to Anthropic Messages format and maintaining `~/.clasp/codex-model-catalog.json`.

## Local Web Tools

When `enable_web_server_tools: true`, CLASP intercepts `web_search` and `web_fetch` locally (`clasp/api/web_tools/`):

| Tool | Behavior |
|---|---|
| `web_search` | Queries DuckDuckGo Lite and parses up to 10 results |
| `web_fetch` | Fetches URLs manually with `follow_redirects=False`; each hop validates resolved IPs against RFC1918/loopback/link-local ranges via `WebFetchEgressPolicy` and pins TCP connects with `PinnedHTTPTransport` |

```yaml
enable_web_server_tools: true
web_fetch_allow_private_networks: false
```

## Probe Short-Circuits and Payload Optimization

Trivial Claude Code background calls are answered locally (`clasp/api/optimization_handlers.py`):

| Probe | Local Behavior | Effect |
|---|---|---|
| Quota check | Returns OK locally | Avoids 1 upstream call |
| Title generation | Returns `"Conversation"` | Avoids 1 completion call |
| Shell prefix detection | Tokenizes locally | Avoids 1 classification call |
| Suggestion mode query | Returns empty response | Avoids 1 upstream call |
| File path extraction | Parses statically from command | Avoids 1 extraction call |

```yaml
fast_prefix_detection: true
enable_network_probe_mock: true
enable_title_generation_skip: true
enable_suggestion_mode_skip: true
enable_filepath_extraction_mock: true

optimizer:
  local_probe_answering: true
  system_prompt_dedup: true
  context_pruning:
    enabled: true
    strategy: "keep_edges"
    keep_first: 3
    keep_last: 10
```

## Shared Pool Mode

Multi-tenant mode enforces per-token RPM limits via `PerUserBucket` (`clasp/ratelimit/shared_pool.py`) before dispatching to upstream providers.

```yaml
shared_pool:
  enabled: true
  per_user_rpm_limit: 20
  auth_tokens:
    - "<DEV_TOKEN_A>"
    - "<DEV_TOKEN_B>"
```

## Caching

### Two-Tier Exact Cache (Default On)

`clasp/cache/response_cache.py` pairs an in-memory `OrderedDict` LRU (`memory_max_entries=500`) with a SQLite WAL store (`~/.clasp/cache.db`, `sqlite_ttl_seconds=300`, `max_entry_bytes=4 MiB`). Cache keys are SHA-256 digests (`clasp/utils/hash.py`) over `model`, `messages`, `system`, `temperature`, `top_p`, `top_k`, `max_tokens`, name-sorted `tools`, and `tool_choice` (`stream` and `metadata` are excluded).

### Semantic Cache (Optional)

`clasp/cache/semantic_cache.py` is disabled by default (`semantic_enabled: false`) and requires `uv sync --extra semantic` (`sentence-transformers` + `faiss-cpu`).

To prevent cross-session collisions, every lookup is partitioned by a SHA-256 context key computed with `hash_request()` over `model`, `system`, name-sorted `tools`, `tool_choice`, sampling parameters, and the full prior conversation history (`messages[:-1]`). Semantic matching only runs when the final message has `role == "user"`, contains only text blocks, and fits within `max_query_chars` (default 2,000; oversized prompts are skipped rather than truncated). Memory is bounded by LRU context eviction (`max_contexts=200`) and per-context caps (`max_entries_per_context=50`).

```yaml
cache:
  enabled: true
  memory_max_entries: 500
  sqlite_ttl_seconds: 300
  sqlite_path: "~/.clasp/cache.db"
  semantic_enabled: true
  semantic_threshold: 0.95
```

`POST /internal/cache/clear` clears both the exact cache and (if active) the semantic cache.

## Web UI, Command Palette, and Vault

The local management UI is served by FastAPI and talks to loopback-only `/internal/*` routes protected by `IPGuard` (`clasp/utils/ip_guard.py`).

- **Command palette** (`Ctrl+K` / `Cmd+K`): search and run provider, config, cache, vault, and navigation actions with history and favorites.
- **Browser vault** (`clasp/ui/static/app.js`): optional client-side encryption for browser `localStorage` using Web Crypto API (`PBKDF2-HMAC-SHA256`, 100,000 iterations, 128-bit salt, `AES-256-GCM`, 96-bit IV).
  - Derived `CryptoKey` is marked `extractable: false`.
  - Plaintext passphrases are not retained in application state and modal inputs are cleared immediately after submit or close.
  - Unlocked vaults auto-lock after 15 minutes of inactivity.
- **CLI vault** (`clasp/cli/cmd_vault.py`, requires `uv sync --extra vault`): encrypts/decrypts `~/.clasp/config.yaml` backups in the same JSON schema as the browser export (`~/.clasp/vault.json`), with best-effort `bytearray` zeroing in `finally:` blocks.

Backup JSON schema:

```json
{
  "version": "1.0",
  "timestamp": 1234567890123,
  "salt": [123, 45, 67, 89],
  "encryptedConfig": {
    "data": [234, 12, 56, 78],
    "iv": [45, 67, 89, 12],
    "timestamp": 1234567890123
  }
}
```

Limitations:

- JavaScript runtimes and CPython cannot guarantee physical RAM wiping of strings or GC-managed objects.
- Browser vault protects `localStorage` at rest only; it is not a replacement for an OS keychain or hardware-backed secrets manager.
- Not formally audited or certified (no FIPS or compliance claims).
- Losing the passphrase makes encrypted backups unrecoverable.

## Remote Access and Messaging Bots

`clasp/messaging/` (derived from `free-claude-code`) provides an optional subsystem for driving headless Claude Code sessions remotely:

- **Platforms:** Telegram (`clasp/messaging/platforms/telegram.py`) and Discord (`clasp/messaging/platforms/discord.py`) with platform-specific markdown renderers (`clasp/messaging/rendering/`).
- **Conversation trees:** persistent branching session/reply storage (`clasp/messaging/trees/`).
- **Voice transcription:** optional local Whisper or NVIDIA NIM Riva gRPC transcription (`clasp/messaging/transcription.py`, `clasp/providers/nvidia_nim_voice.py`).

Bot platform SDKs and voice dependencies are optional and not installed by default.

## CLI Reference

### `clasp init`

Interactive setup wizard that creates `~/.clasp/config.yaml` and prompts for provider keys.

### `clasp server [OPTIONS]`

| Flag | Default | Description |
|---|---|---|
| `--port`, `-p` | `8082` | Proxy listen port (`CLASP_PORT`) |
| `--host` | `127.0.0.1` | Bind address |
| `--no-browser` | off | Run headless without opening the UI |
| `--live` | off | Enable rich terminal status panel |
| `--config`, `-c` | `~/.clasp/config.yaml` | Custom config path (`CLASP_CONFIG_PATH`) |
| `--debug` | off | Enable verbose logging |

### `clasp claude [FLAGS...]`

Launches Claude Code configured to route through CLASP, forwarding extra arguments unchanged:

```bash
clasp claude
clasp claude --resume abc123
clasp claude --continue
clasp claude --print "refactor utils"
```

### `clasp status [--json]`

Prints a one-line status snapshot from `/internal/status`. Example output:

```text
[CLASP] NIM(31/40 rpm)→Gemini | Queue:0 | Keys:3/4 healthy | 1.2k req today
```

### `clasp stop`

Sends `SIGTERM` (waits up to 25 s before `SIGKILL` fallback). The server stops accepting new queued requests, drains in-flight queued items for up to 10 s (failing remaining items with `QueueShutdownError`), and flushes cooldowns, failure counts, and daily counters to `~/.clasp/ratelimit.json`.

### `clasp reset [PROVIDER]`

Calls `/internal/reset/{provider}` (or `/internal/reset/all`) to clear cooldowns and circuit-breaker state on the running server.

### `clasp vault <status|enable|export|import|disable>`

Requires `uv sync --extra vault`.

```bash
clasp vault status
clasp vault enable
clasp vault export backup.json
clasp vault import backup.json
clasp vault disable
```

## Security Notes

- **Loopback default:** binds to `127.0.0.1` by default; `/internal/*` routes are restricted to loopback callers via `IPGuard`.
- **Fail-closed auth:** proxy routes require a Bearer token (`ServerConfig.api_key` defaults to `""`).
- **SSRF guard:** `web_fetch` validates resolved IPs per redirect hop and pins TCP connections with `PinnedHTTPTransport` (disabled by default unless `enable_web_server_tools: true`).
- **CORS and headers:** restricts origins to `http://localhost:8082`, sets CSP / `X-Content-Type-Options` / `X-Frame-Options` / `Referrer-Policy` headers.
- **No telemetry:** CLASP does not phone home.

## Installation and Extras

| Feature | Command |
|---|---|
| Core proxy | `uv sync` |
| Dev and tests (`pytest`, `ruff`, `ty`) | `uv sync --extra dev` |
| Semantic cache (`sentence-transformers`, `faiss-cpu`) | `uv sync --extra semantic` |
| Vault CLI (`cryptography`) | `uv sync --extra vault` |
| All optional extras | `uv sync --all-extras` |

## Running Tests

```bash
uv sync --extra dev
uv run pytest tests/unit -v
uv run pytest tests/integration -v
uv run pytest -v
```

Latest verified run (Python 3.11, dev extras): **957 passed, 41 skipped, 0 failed** (53.52 s).

## Project Structure

```text
clasp/
├── api/
│   ├── optimization_handlers.py   # Local probe short-circuits
│   ├── proxy_routes.py            # FastAPI routes incl. /v1/messages and /v1/responses
│   ├── service.py                 # Dispatch, caching, optimization, outcome feedback
│   └── web_tools/                 # Local web_search + DNS-pinned web_fetch
├── cache/
│   ├── response_cache.py          # Two-tier LRU + SQLite WAL cache
│   └── semantic_cache.py          # Opt-in context-scoped FAISS semantic cache
├── cli/
│   ├── cmd_init.py                # Setup wizard
│   ├── cmd_server.py              # Server launcher
│   ├── cmd_claude.py              # Claude Code wrapper
│   ├── cmd_status.py              # Health snapshot
│   ├── cmd_stop.py                # Graceful stop
│   ├── cmd_reset.py               # Cooldown/breaker reset
│   ├── cmd_vault.py               # Encrypted config backup CLI
│   └── managed/                   # Headless PTY session pool
├── config/
│   ├── provider_catalog.py        # 18 provider profiles
│   ├── settings.py                # Pydantic settings + YAML/env loading
│   ├── watcher.py                 # watchfiles hot-reload
│   └── writer.py                  # Config persistence + masking
├── core/
│   ├── anthropic/                 # Anthropic SSE and error helpers
│   └── openai_responses/          # Responses API / Codex translation
├── internal/                      # Loopback-only management API + sessions + cache clear
├── messaging/                     # Telegram/Discord bots, trees, voice flow
├── optimizer/                     # Context pruning, prompt dedup, think stripping
├── providers/                     # Provider transports, adapters, registry
├── queue/                         # Priority queue, graceful drain, 429 absorber, SSE hold
├── ratelimit/                     # Token bucket, key pool, circuit breaker, persistence, shared pool
├── router/                        # Model ID decoder, capability filter, failover selector
├── tui/                           # Rich terminal dashboard
├── ui/                            # FastAPI UI routes + static/React frontend
└── utils/                         # Hashing, IP guard, logging, PID helpers
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, repository invariants, commit style, and PR checklist. Report security issues privately per [SECURITY.md](SECURITY.md).

Useful areas for pull requests:

1. Add or update provider profiles in `clasp/config/provider_catalog.py` with tests in `tests/unit/test_provider_catalog.py`.
2. Tighten probe detection heuristics in `clasp/api/detect.py` and `clasp/api/detection.py`.
3. Expand integration coverage for failover, queueing, and hot-reload edge cases.

## Credits and Attribution

CLASP builds on and extends [Alishahryar1/free-claude-code](https://github.com/Alishahryar1/free-claude-code) (MIT License).

- **Derived / ported from `free-claude-code` (MIT):** messaging bot subsystem (`clasp/messaging/`), Anthropic SSE formatting (`clasp/core/anthropic/sse.py`), local web tool fetch/search and egress guard (`clasp/api/web_tools/`), NVIDIA NIM voice integration (`clasp/providers/nvidia_nim_voice.py`), OpenAI Responses compatibility helpers, and corresponding messaging/web-tool tests.
- **Original CLASP work:** pre-emptive RPM/TPM rate-limit engine (`clasp/ratelimit/`), 429 absorber with outcome-attributed failover and SSE-hold queue with bounded graceful drain (`clasp/queue/`), failover model router (`clasp/router/`), LRU + SQLite response cache and context-scoped semantic cache (`clasp/cache/`), payload optimizer (`clasp/optimizer/`), configuration/hot-reload layer (`clasp/config/`), shared-pool per-user rate limiting, `clasp vault` CLI, and Web UI hardening.

## License

MIT License — see [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) (preserves the upstream MIT copyright notice from `Alishahryar1/free-claude-code` commit `f7eb000`).
