<div align="center">

<img src="https://img.shields.io/badge/CLASP-v0.1.0-blueviolet?style=for-the-badge&logo=anthropic" alt="CLASP v0.1.0"/>
<img src="https://img.shields.io/badge/Python-3.11+-3776ab?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11+"/>
<img src="https://img.shields.io/badge/FastAPI-Async-009688?style=for-the-badge&logo=fastapi" alt="FastAPI"/>
<img src="https://img.shields.io/badge/Providers-18-orange?style=for-the-badge" alt="18 Providers"/>
<img src="https://img.shields.io/badge/Tests-957_passed_%7C_41_skipped-brightgreen?style=for-the-badge" alt="957 passed, 41 skipped"/>

<br/><br/>

# CLASP — Claude API Switching Proxy

**A local proxy that routes compatible clients across configured LLM providers and manages request limits, retries, and failover where available.**

[🚀 Quick Start](#-quick-start) · [📖 How It Works](#-how-it-works) · [⚙️ Configuration](#%EF%B8%8F-configuration) · [🌐 Providers](#-supported-providers-18) · [🤖 Remote Bots](#-remote-access--messaging-bots) · [🙏 Attribution](#-credits--attribution)

</div>

---

## 🧠 What is CLASP?

**CLASP** (Claude API Switching Proxy) is an open-source local AI gateway that sits between your AI coding assistant (Claude Code, Codex, Continue.dev, etc.) and the internet. It solves the #1 problem developers face when using free-tier LLM APIs: **constant `429 Too Many Requests` errors aborting your coding session**.

CLASP routes your AI requests across **18 upstream providers**, pre-emptively tracks rate limits with a mathematical **Token Bucket engine**, and absorbs 429 errors by buffering requests in a **priority queue** — which can reduce quota errors, but cannot guarantee uninterrupted sessions when upstream providers are unavailable or quotas are exhausted.

> Configure provider credentials and routing before use. Requests can still fail when providers, keys, or quotas are unavailable.

---

## ✨ Feature Highlights

| Feature | Description |
|---|---|
| 🔀 **Multi-Provider Routing** | 18 upstream providers — automatically failover between them |
| 🪣 **Token Bucket Rate Limiter** | Pre-emptive RPM + TPM tracking per provider and per API key |
| 👥 **Shared Pool Mode** | Multi-tenant proxy mode with per-developer rate limits (`PerUserBucket`) |
| 🔑 **Multi-Key Pool Rotation** | Multiple API keys per provider, dynamically rotated as they cool down |
| 💾 **Two-Tier Cache (+ Opt-in Semantic Cache)** | In-memory LRU + SQLite WAL persistence on by default; optional context-scoped semantic cache (`semantic_enabled: false`) |
| 📡 **OpenAI Responses API** | Full `POST /v1/responses` endpoint for Codex compatibility |
| 🌐 **Local Web Tools** | `web_search` (DuckDuckGo) + `web_fetch` (SSRF-safe DNS-pinned crawler) |
| ⚡ **Agent Optimization Mocks** | Instantly answers Claude Code probes locally — zero upstream latency |
| ✂️ **Payload Optimization** | Context pruning (keep_edges), system prompt deduplication, thinking block stripping |
| 🤖 **Remote Bots** | Run Claude Code headlessly, remotely, from your phone |
| 🎙️ **Voice Transcription** | Whisper + NVIDIA NIM Riva gRPC voice-to-text for bot sessions |
| 🧩 **Dynamic Model Selector** | All 18 providers' models selectable directly from `/model` in Claude Code |
| 🛡️ **Circuit Breakers** | Per-key exponential backoff, keeps the rest of the pool alive |
| 📊 **Real-Time Dashboard** | Live TUI + Web UI showing rate limit burn, queue depth, and key health |
| 🔄 **GitHub Actions CI/CD** | Automated AI code reviews powered by free-tier providers |
| 🔐 **Vault & Key Management** | Browser `localStorage` encryption (non-extractable Web Crypto `AES-256-GCM` key, idle auto-lock) + `clasp vault` CLI |
| ⌨️ **Command Palette** | Keyboard-driven interface for power users (Ctrl+K / Cmd+K) |
| 📋 **Command History** | Track frequently used actions and favorites |

---

## 🚀 Quick Start

> Requires Python 3.11+ and [`uv`](https://github.com/astral-sh/uv).

```bash
# 1. Clone and install
git clone https://github.com/zibranxo/clasp.git
cd clasp
uv sync

# 2. Initialize (creates ~/.clasp/config.yaml, prompts for API keys)
uv run clasp init

# 3. Start the proxy server (background terminal)
uv run clasp server

# 4. Open a new terminal and launch Claude Code through the proxy
uv run clasp claude
```

Claude Code requests now pass through the local proxy. Upstream 429 responses may still occur when configured providers or keys have no capacity.

---

## 📖 How It Works

```
┌─────────────────────────────────────────────────────────┐
│  Claude Code / Codex / any Anthropic client             │
│  → POST /v1/messages  OR  POST /v1/responses            │
└──────────────────────────┬──────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────┐
│  CLASP — localhost:8082                                  │
│                                                          │
│  1. Probe Detection → answer locally if trivial          │
│     (quota check, title gen, token count, prefix detect) │
│                                                          │
│  2. Web Tool Interception → serve web_search/web_fetch   │
│     locally via DuckDuckGo scrape + SSRF-safe fetch      │
│                                                          │
│  3. Model ID Decode → parse anthropic/{provider}/{model} │
│     or claude-3-clasp-no-thinking/{provider}/{model}    │
│                                                          │
│  4. Token Bucket Check (RPM + TPM) → route or queue      │
│                                                          │
│  5. Multi-Key Pool → round-robin across healthy keys      │
│                                                          │
│  6. Protocol Translate → Anthropic ↔ OpenAI ↔ Native    │
│                                                          │
│  7. SSE Stream Reconstruct → send back to client         │
│                                                          │
│  On 429: trip circuit breaker → failover to next         │
│    provider → or buffer in priority queue → SSE-hold     │
└───────┬─────────────┬────────────┬────────────┬─────────┘
        │             │            │            │
        ▼             ▼            ▼            ▼
    NVIDIA NIM   DeepSeek      Gemini      Ollama / Local
    Groq         Kimi          Cerebras    Codestral
    OpenRouter   Wafer         Z.ai        (+ 10 more)
```

### How CLASP Reduces 429s

Claude Code makes **dozens of background API calls per session** (quota probes, token counts, title generation, suggestion queries). On a tight free tier, these eat into your quota quickly.

CLASP cuts down on those failures in three ways:

1. **Pre-emptive queuing** — CLASP tracks RPM/TPM locally using a Token Bucket. At 80% capacity it marks the key `soft_throttled` and prefers healthier keys or queues before hitting configured limits.
2. **Local probe responses** — Trivial probes (quota checks, title gen, file path extraction) are answered locally without an upstream call.
3. **Failover chain** — When a key hits an upstream 429 or runs low on headroom, requests reroute to the next available provider in your configured chain.

---

## ⚙️ Configuration

The config lives at `~/.clasp/config.yaml`. Generated automatically by `clasp init`.

```yaml
provider_chain:            # failover order
  - nvidia_nim
  - deepseek
  - gemini
  - groq

providers:
  nvidia_nim:
    enabled: true
    keys:
      - <YOUR_NIM_KEY_1>
      - <YOUR_NIM_KEY_2>   # multiple keys = pooled quota
    rpm_limit: 40
    soft_threshold_pct: 80 # start queuing at 80% capacity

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

# Feature flags
fast_prefix_detection: true       # intercept shell prefix probes locally
enable_title_generation_skip: true
enable_web_server_tools: false    # local web_search + web_fetch
```

---

## 🌐 Supported Providers (18)

### Free / Free-Credit Tier

| Provider | Key | Transport | Free Limits | Notes |
|---|---|---|---|---|
| **NVIDIA NIM** | `nvidia_nim` | OpenAI Chat | 40 RPM | Best for reasoning models |
| **Google Gemini** | `gemini` | OpenAI Chat | 15 RPM · 1M TPM | Large context fallback |
| **Cerebras** | `cerebras` | OpenAI Chat | 30 RPM | Ultra-low latency |
| **Groq** | `groq` | OpenAI Chat | 30 RPM | Fast LPU inference |
| **Mistral** | `mistral` | OpenAI Chat | Varies | General purpose |
| **Mistral Codestral** | `mistral_codestral` | OpenAI Chat | Varies | Code-specialized |
| **Fireworks AI** | `fireworks` | Anthropic Messages | Varies | Native Anthropic |
| **DeepSeek** | `deepseek` | Anthropic Messages | 60 RPM | Strips unsupported attachments automatically |
| **Kimi (Moonshot AI)** | `kimi` | Anthropic Messages | Varies | Anthropic-compatible |
| **OpenCode Zen** | `opencode` | OpenAI Chat | Curated | Gateway |
| **OpenCode Go** | `opencode_go` | OpenAI Chat | Subscription | Gateway |
| **Wafer** | `wafer` | Anthropic Messages | Varies | Wafer Pass |
| **Z.ai** | `zai` | Anthropic Messages | Varies | Anthropic-compatible |
| **Together AI** | `together` | OpenAI Chat | Varies | Multi-model |
| **OpenRouter** | `openrouter` | Anthropic Messages | Variable | Aggregates 100+ LLMs |

### Local / Self-Hosted

| Provider | Key | Transport | Notes |
|---|---|---|---|
| **Ollama** | `ollama` | OpenAI Chat | Any local model (`localhost:11434/v1`) |
| **LM Studio** | `lm_studio` | OpenAI Chat | Any local model (`localhost:1234/v1`) |
| **llama.cpp** | `llamacpp` | OpenAI Chat | Direct llama.cpp server (`localhost:8080/v1`) |

---

## 🎯 Dynamic Model Selector

CLASP exposes all configured provider models dynamically through the standard `GET /v1/models` endpoint. Inside Claude Code, run `/model` to see and select any of them.

Models are exposed in two formats:

```
anthropic/{provider}/{model_id}
# → Routes normally, thinking blocks enabled

claude-3-clasp-no-thinking/{provider}/{model_id}
# → Identical routing but skips extended thinking when supported
```

**Example**: To use DeepSeek R1 without extended thinking:
```
/model claude-3-clasp-no-thinking/deepseek/deepseek-reasoner
```

---

## 📡 OpenAI Responses API (Codex Support)

CLASP includes a full `POST /v1/responses` endpoint that enables **Codex** to use any of the 18 configured providers.

- Converts OpenAI Responses format → Anthropic Messages
- Maps tool/function declarations bidirectionally
- Translates thinking/reasoning blocks in streaming
- Generates a Codex-compatible model catalog at `~/.clasp/codex-model-catalog.json` on startup

---

## 🌐 Local Web Tools

When Claude Code invokes `web_search` or `web_fetch` tools, CLASP intercepts and executes them **locally** — faster and with no external API cost.

| Tool | Implementation |
|---|---|
| `web_search` | Scrapes DuckDuckGo Lite, returns formatted text results |
| `web_fetch` | DNS-pinned crawler with `WebFetchEgressPolicy` that rejects RFC1918/loopback/link-local IPs to prevent SSRF |

Enable in config:
```yaml
enable_web_server_tools: true
web_fetch_allow_private_networks: false  # keep false for safety
```

---

## ⚡ Agent Optimization Mocks

CLASP answers Claude Code's startup probes **locally** without an upstream round-trip, reducing unnecessary calls:

| Probe | What CLASP Does | Effect |
|---|---|---|
| Quota check | Returns instant OK | Avoids 1 upstream call |
| Title generation | Returns `"Conversation"` | Avoids 1 LLM completion |
| Shell prefix detection | Tokenizes locally | Avoids 1 classification call |
| Suggestion mode query | Returns empty response | Avoids 1 upstream call |
| File path extraction | Parses statically from command | Avoids 1 extraction call |

Enable individually in config:
```yaml
fast_prefix_detection: true
enable_network_probe_mock: true
enable_title_generation_skip: true
enable_suggestion_mode_skip: true
enable_filepath_extraction_mock: true
```

---

## ✂️ Payload Optimization

CLASP automatically manipulates requests to keep tokens low and responses fast.

| Optimization | What CLASP Does |
|---|---|
| **Context Pruning** | `keep_edges` strategy keeps the first few messages (system prompt) and the last N messages, automatically trimming the middle of massive conversations. |
| **System Prompt Dedup** | Prevents agent loop-induced system prompt spam from inflating token counts. |
| **Think Tag Stripping** | Strips out verbose `<thinking>` blocks when routing to DeepSeek or generic proxy tools to reduce prompt pollution. |

Enable in config:
```yaml
optimizer:
  local_probe_answering: true
  system_prompt_dedup: true
  context_pruning:
    enabled: true
    strategy: "keep_edges"
    keep_first: 3
    keep_last: 10
```

---

## 👥 Shared Pool Mode (Multi-Tenant Gateway)

Run CLASP on a VPS or through a tunnel to share your API keys securely with your team without risking massive rate limits. 

When enabled, developers authenticate against CLASP using distinct tokens, and the proxy enforces a strict **Per-User Rate Limit** using a dedicated `PerUserBucket`. A single developer looping on an error will instantly hit a proxy-layer `429 Overloaded` without burning through your upstream provider keys.

```yaml
shared_pool:
  enabled: true
  per_user_rpm_limit: 20
  auth_tokens:
    - "dev_token_alice_123"
    - "dev_token_bob_456"
```

---

## 🧠 Semantic Cache (Optional ML Feature)

Standard exact-match caches miss when phrasing changes slightly. CLASP includes an **opt-in Semantic Cache** (off by default: `semantic_enabled: false`) powered by `sentence-transformers` and `faiss-cpu`.

To prevent cross-session collisions, every lookup is strictly partitioned by a SHA-256 **context key** covering `model`, `system`, name-sorted `tools`, `tool_choice`, sampling parameters, and the full prior conversation history (`messages[:-1]`). Semantic matching only runs on pure-text final user turns within `max_query_chars` (default 2,000); images, tool results, and oversized messages bypass it.

To enable, install the optional ML dependencies:
```bash
pip install .[semantic]
```
```yaml
cache:
  semantic_enabled: true
  semantic_threshold: 0.95
```

---

## ⌨️ Command Palette

Boost productivity with a keyboard-driven interface for all CLASP actions.

### Features

- **Keyboard Shortcut**: Press `Ctrl+K` (Windows/Linux) or `Cmd+K` (Mac) to open
- **Search & Filter**: Type to find any command instantly
- **Categories**: Commands organized by function (Providers, Configuration, Security, etc.)
- **History & Favorites**: Quick access to frequently used actions
- **Full Keyboard Navigation**: Arrow keys to navigate, Enter to execute, ESC to close

### Available Commands

| Category | Commands |
|---|---|
| **Providers** | Test API Key, Add API Key, Remove API Key |
| **Configuration** | Save Configuration, Discard Changes, Export Config, Import Config |
| **Security** | Enable Vault, Unlock Vault, Lock Vault, Disable Vault |
| **Cache** | Clear Cache |
| **Navigation** | Go to Providers, Go to Dashboard, Go to Routing, Go to Vault, Go to Settings |
| **Models** | Reset to Defaults |

### Usage

1. Press `Ctrl+K` / `Cmd+K` from anywhere in the UI
2. Type to search (e.g., "test", "save", "vault")
3. Use ↑↓ arrows to navigate results
4. Press `Enter` to execute selected command
5. Press `ESC` to close palette

### Power User Tips

- **Favorites**: Star frequently used commands for quick access
- **History**: Recently used commands appear at the top
- **Global Access**: Available from any panel - no need to navigate first
- **Command Chaining**: Execute multiple commands without closing palette

---

## 🔐 Browser Vault Encryption

Client-side encryption for API keys stored in browser `localStorage`, built on the Web Crypto API (`PBKDF2-HMAC-SHA256` + `AES-256-GCM`).

### Security Features

| Feature | Implementation |
|---|---|
| **Encryption Algorithm** | AES-256-GCM (Authenticated Encryption) |
| **Key Derivation** | PBKDF2-HMAC-SHA256 with 100,000 iterations |
| **Salt Generation** | Unique 128-bit salt per vault |
| **Key Hardening** | Non-extractable Web Crypto `CryptoKey`, passphrase cleared immediately (not stored in app state), 15-min idle auto-lock; best-effort `bytearray` zeroing in `clasp vault` CLI |
| **Backup Format** | Encrypted JSON with integrity protection |
| **Local Passphrase** | Passphrase is used only in-browser via Web Crypto API |

### How It Works

```
Plaintext Config → PBKDF2 Key Derivation → AES-256-GCM Encryption → Secure Storage
```

1. **Enable Vault**: Create a strong passphrase (minimum 8 characters)
2. **Key Derivation**: PBKDF2 generates encryption key from passphrase + salt
3. **Encryption**: AES-256-GCM encrypts entire configuration
4. **Storage**: Encrypted data stored in localStorage
5. **Access**: Enter passphrase to decrypt and use configuration

### Usage

#### Enable Vault Encryption

```bash
# Via UI
1. Navigate to Vault panel (🔐)
2. Click "Enable Vault Encryption"
3. Enter strong passphrase (twice to confirm)
4. Vault encrypts all API keys automatically

# Via Command Palette
1. Press Ctrl+K / Cmd+K
2. Search for "Enable Vault"
3. Follow passphrase prompts
```

#### Unlock Vault

```bash
# When vault is locked
1. Navigate to Vault panel
2. Click "Unlock Vault"
3. Enter your passphrase
4. Configuration is decrypted and loaded
```

#### Backup & Recovery

```bash
# Export encrypted backup
1. Go to Vault panel
2. Click "Export Encrypted Backup"
3. Save the .json file securely

# Import encrypted backup
1. Go to Vault panel
2. Click "Import Encrypted Backup"
3. Select backup file
4. Enter passphrase
5. Configuration is restored
```

### Security Best Practices

✅ **Use Strong Passphrases**: Minimum 12 characters with mix of cases, numbers, and symbols
✅ **Store Backups Securely**: Use encrypted password manager for backup files
✅ **Never Share Passphrases**: Without passphrase, encrypted data cannot be recovered
✅ **Export Backups Regularly**: Protect against data loss
✅ **Lock When Inactive**: Prevent unauthorized access to decrypted data

### Cryptographic Details

```yaml
# Web Crypto API Parameters
algorithm: AES-256-GCM
key_derivation: PBKDF2-HMAC-SHA256
iterations: 100000
salt_size: 128 bits
iv_size: 96 bits
auth_tag_size: 128 bits
storage: browser localStorage
```

### Backup File Format

```json
{
  "version": "1.0",
  "timestamp": 1234567890123,
  "salt": [123, 45, 67, 89, ...],
  "encryptedConfig": {
    "data": [234, 12, 56, 78, ...],
    "iv": [45, 67, 89, 12, ...],
    "timestamp": 1234567890123
  }
}
```

### Command Line Usage

Requires the optional `vault` extra (`uv sync --extra vault`):

```bash
# Check vault status
clasp vault status

# Encrypt ~/.clasp/config.yaml into ~/.clasp/vault.json
clasp vault enable

# Export encrypted backup
clasp vault export backup.json

# Import encrypted backup
clasp vault import backup.json

# Disable vault (decrypts back to config.yaml and removes vault.json)
clasp vault disable
```

### Security Warnings

⚠️ **Passphrase Loss**: If you lose your passphrase, your encrypted data **cannot be recovered**
⚠️ **Plaintext Disabling**: Disabling vault stores keys in plaintext - only for debugging
⚠️ **Browser Storage**: Encrypted data stored in localStorage - clear browser data carefully
⚠️ **No Password Recovery**: CLASP cannot reset or recover lost passphrases

### Limitations

- This is client-side browser storage encryption only; it is not a replacement for an OS keychain or hardware-backed secrets manager.
- Not formally audited or certified (no FIPS / compliance claims).

---

## 🤖 Remote Access & Messaging Bots

CLASP includes a messaging subsystem (`clasp/messaging/`, derived from `free-claude-code`) for driving headless Claude Code sessions remotely:

- **Platforms:** Telegram (`clasp/messaging/platforms/telegram.py`) and Discord (`clasp/messaging/platforms/discord.py`) with platform-specific markdown renderers (`clasp/messaging/rendering/`).
- **Conversation trees:** persistent branching session/reply tracking (`clasp/messaging/trees/`).
- **Voice transcription:** optional Whisper (local CPU/CUDA) or NVIDIA NIM Riva gRPC transcription (`clasp/messaging/transcription.py`, `clasp/providers/nvidia_nim_voice.py`).

Bot platform SDKs and voice transcription packages are optional and not installed by default.

---

## 🖥️ CLI Reference

### `clasp init`
Interactive setup wizard. Creates `~/.clasp/config.yaml`, prompts for API keys, launches the server.

### `clasp server [OPTIONS]`
Start the background proxy server.

| Flag | Default | Description |
|---|---|---|
| `--port` | `8082` | Proxy listen port |
| `--host` | `127.0.0.1` | Bind address |
| `--no-browser` | — | Headless, no UI tab |
| `--live` | — | Rich TUI live panel in terminal |
| `--config PATH` | `~/.clasp/config.yaml` | Custom config path |
| `--debug` | — | Verbose protocol logging |

### `clasp claude [FLAGS...]`
Launch Claude Code through the proxy. All Claude Code flags are forwarded transparently.

```bash
clasp claude                           # Fresh session
clasp claude --resume abc123           # Resume by ID
clasp claude --continue                # Resume last session
clasp claude --print "refactor utils"  # Non-interactive
```

### `clasp status [--json]`
One-line health snapshot of the rate limit engine.

Example output:

```
[CLASP] NIM(31/40 rpm)→Gemini | Queue:0 | Keys:3/4 healthy | 1.2k req today
```

### `clasp stop`
Graceful shutdown — stops accepting new queued requests, drains in-flight queued items (up to a 10 s timeout, failing any still-pending items cleanly), and flushes cooldowns, failure counts, and daily counters to `~/.clasp/ratelimit.json`.

### `clasp reset [PROVIDER]`
Force-clear circuit breakers and exponential backoff cooldowns.

### `clasp vault <status|enable|export|import|disable>`
Manage passphrase-protected AES-256-GCM configuration backups at `~/.clasp/vault.json` (requires `uv sync --extra vault`). See [Command Line Usage](#command-line-usage) above for examples.

---

## 🏗️ Architecture

```mermaid
flowchart TB
    Client(["💻 Claude Code / Codex / API Client"])

    subgraph CLASP ["⚡ CLASP — localhost:8082"]
        direction TB

        subgraph FastPath ["🚀 Fast Path (Local)"]
            Mocks["Agent Mocks\n(quota · prefix · title · filepath)"]
            WebTools["Local Web Tools\n(DuckDuckGo · SSRF-safe fetch)"]
        end

        Cache["💾 Cache\n(LRU + SQLite, opt-in Semantic)"]
        Decoder["🧩 Model ID Decoder\nanthropic/{p}/{m}\nclaude-3-clasp-no-thinking/{p}/{m}"]
        Router["🔀 Provider Router + Failover Chain"]

        subgraph RateLimitEngine ["🪣 Rate Limit Engine"]
            TokenBucket["Token Bucket (RPM+TPM)"]
            KeyPool["Multi-Key Pool (Round-Robin)"]
            CircuitBreaker["Circuit Breaker (per key)"]
            PriorityQueue["Priority Queue (429 Absorber)"]
            SSEHold["SSE-Hold (keep-alive comments)"]
        end

        Translator["🔄 Protocol Translator\nAnthropic ↔ OpenAI ↔ Native"]
    end

    subgraph Upstream ["☁️ 18 Upstream Providers"]
        NIM["NVIDIA NIM"]
        DS["DeepSeek"]
        Gem["Gemini"]
        Kimi["Kimi"]
        OR["OpenRouter"]
        Local["Ollama / LM Studio / llamacpp"]
        More["+ 10 more..."]
    end

    Client == "POST /v1/messages\nPOST /v1/responses" ==> CLASP
    CLASP --> FastPath
    CLASP --> Cache --> Decoder --> Router --> RateLimitEngine --> Translator
    Translator ==> Upstream

    classDef client fill:#2d3748,stroke:#7c3aed,color:#fff,stroke-width:2px
    classDef fast fill:#1e3a5f,stroke:#3b82f6,color:#fff
    classDef engine fill:#1a1a2e,stroke:#7c3aed,color:#fff
    classDef upstream fill:#14532d,stroke:#22c55e,color:#fff

    class Client client
    class Mocks,WebTools fast
    class TokenBucket,KeyPool,CircuitBreaker,PriorityQueue,SSEHold,Cache engine
    class NIM,DS,Gem,Kimi,OR,Local,More upstream
```

---

## 🔬 Rate Limit Engine Deep Dive

### Token Bucket (Pre-emptive)
Unlike reactive proxies that wait for a `429` error, CLASP tracks RPM and TPM **locally** using a dual-dimension Token Bucket per provider and per API key. A configurable soft-threshold (default 80%) marks a key `soft_throttled` and prefers other keys or queues before hitting configured limits — without falsely tripping its circuit breaker.

### Multi-Key Pool Rotation
Multiple API keys per provider are managed as a `KeyPool`. Requests use round-robin selection across healthy keys. When a key receives an upstream 429 or repeated failures (5xx/timeouts), it enters exponential backoff while other keys in the pool continue serving traffic.

### 429 Absorption Flow
```
Local soft threshold reached → mark key `soft_throttled` → pick another key / provider (no breaker trip)

Upstream 429 received → record cooldown + circuit-breaker strike on failed key
  → try immediate failover to next healthy provider in chain (serving key gets credit)
    → all providers busy → enter PriorityQueue
      → SSE-hold sends keep-alive comments (connection stays open)
        → when a key/provider recovers → dequeue → fulfill → stream back
```

### Persistence Across Restarts
Cooldown timers, failure counts, and daily usage counters are persisted to disk (`~/.clasp/ratelimit.json`) periodically and flushed on graceful server shutdown, then restored on the next boot.

---

## 🛡️ Security

- **SSRF Prevention**: The `WebFetchEgressPolicy` uses a static DNS resolver that validates all resolved IPs against RFC1918, loopback, and link-local ranges before any HTTP request is made.
- **Bearer Auth**: Proxy API endpoints require a Bearer token configured via `clasp init` or `~/.clasp/config.yaml` (`ServerConfig.api_key` defaults to `""` to fail closed).
- **Local-only by default**: CLASP binds to `127.0.0.1` by default and never exposes keys to external networks.
- **No telemetry**: CLASP never phones home. All data stays on your machine.

---

## 📦 Installation

### Requirements
- Python 3.11+
- [`uv`](https://github.com/astral-sh/uv) package manager

### Install from Source
```bash
git clone https://github.com/zibranxo/clasp.git
cd clasp
uv sync
uv run clasp init
```

### Optional Dependencies

| Feature | Install Command |
|---|---|
| Dev / tests (`pytest`, `ruff`, `ty`) | `uv sync --extra dev` |
| Semantic Cache (`sentence-transformers`, `faiss-cpu`) | `uv sync --extra semantic` |
| Vault CLI (`cryptography`) | `uv sync --extra vault` |
| All optional extras | `uv sync --all-extras` |

---

## 🧪 Running Tests

Install dev dependencies first (`uv sync --extra dev`), then run:

```bash
# Unit tests
uv run pytest tests/unit -v

# Integration tests
uv run pytest tests/integration -v

# All tests
uv run pytest -v
```

Latest verified run (Python 3.11, dev extras): **957 passed, 41 skipped, 0 failed** (53.52s).

---

## 📁 Project Structure

```
clasp/
├── api/
│   ├── optimization_handlers.py   # 5 fast-path probe handlers
│   ├── web_tools/                 # Local web_search + web_fetch
│   ├── proxy_routes.py            # FastAPI routes incl. /v1/responses
│   └── service.py                 # Main request dispatch pipeline
├── cli/
│   ├── managed/                   # Headless PTY session pool
│   └── process_registry.py        # Subprocess lifecycle tracking
├── config/
│   ├── provider_catalog.py        # All 18 provider profiles
│   └── settings.py                # Pydantic settings with env overrides
├── core/
│   └── openai_responses/          # Codex ↔ Anthropic conversion (14 files)
├── messaging/
│   ├── platforms/                 # Telegram + Discord bots + voice flow
│   ├── rendering/                 # Platform-specific markdown renderers
│   └── trees/                     # Conversation tree persistence
├── providers/
│   ├── deepseek.py                # DeepSeek adapter (strips unsupported blocks)
│   └── registry.py                # Dynamic provider + model registry
├── ratelimit/                     # Token bucket + key pool + circuit breaker + per-user bucket
├── queue/                         # Priority queue + SSE-hold absorber
├── cache/                         # Two-tier LRU + SQLite cache + opt-in context-scoped semantic cache
├── optimizer/                     # Payload pruning, dedup, and probe shortcuts
├── internal/                      # Loopback-only management API + cache clear + sessions
├── ui/                            # Web UI static assets and routes
└── router/                        # Model ID decoder + failover selector
```

---

## 🤝 Contributing

CLASP is open source and welcomes contributions! The cleanest ways to help:

1. **Add a provider** — Add a new entry to `clasp/config/provider_catalog.py` and a test in `tests/unit/test_provider_catalog.py`.
2. **Improve detection heuristics** — Add probe patterns to `clasp/api/detect.py` + `clasp/api/detection.py`.
3. **Port a new bot platform** — Follow the pattern in `clasp/messaging/platforms/telegram.py`.

Please run `uv run pytest` before submitting a PR.

---

## 🙏 Credits & Attribution

CLASP builds on and extends [Alishahryar1/free-claude-code](https://github.com/Alishahryar1/free-claude-code) (MIT License).

- **Derived / ported from `free-claude-code` (MIT):** messaging bot subsystem (`clasp/messaging/`), Anthropic SSE formatting (`clasp/core/anthropic/sse.py`), local web tool fetch/search & egress guard (`clasp/api/web_tools/`), NVIDIA NIM voice integration (`clasp/providers/nvidia_nim_voice.py`), OpenAI Responses compatibility helpers, and corresponding messaging/web-tool tests.
- **Original CLASP work:** pre-emptive RPM/TPM rate-limit engine (`clasp/ratelimit/`), 429 absorber and SSE keep-alive queue (`clasp/queue/`), failover model router (`clasp/router/`), LRU + SQLite response cache and context-scoped semantic cache (`clasp/cache/`), payload optimizer (`clasp/optimizer/`), configuration/hot-reload layer (`clasp/config/`), shared-pool per-user rate limiting, and Web UI.

## 📄 License

See `LICENSE` (to be added alongside the upstream MIT copyright notice from `Alishahryar1/free-claude-code`).

