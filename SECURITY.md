# Security Policy

## Scope

CLASP is a local proxy that handles upstream LLM provider API keys, forwards prompts/responses, and optionally exposes local web tools (`web_fetch` / `web_search`) and a loopback-only management API (`/internal/*`).

Security issues of interest include:

- Bypassing `IPGuard` loopback checks on `/internal/*`
- Bypassing `WebFetchEgressPolicy` or DNS pinning in `clasp/api/web_tools/` (SSRF)
- Authentication bypass on proxy routes (`/v1/messages`, `/v1/responses`, `/v1/models`)
- Exposure of unmasked API keys in logs, `/internal/config`, or UI state
- Flaws in `clasp/cli/cmd_vault.py` or browser vault encryption in `clasp/ui/static/app.js`

## Reporting a Vulnerability

Do **not** open a public issue with exploit details, unredacted API keys, or proof-of-concept payloads targeting live infrastructure.

Instead, report vulnerabilities privately using GitHub Security Advisories for `zibranxo/clasp` (Security tab -> Report a vulnerability). Include:

- Affected version/commit
- Affected file(s) and endpoint(s)
- Minimal reproduction steps with dummy credentials
- Impact assessment

## Important Limitations

- The browser vault encrypts `localStorage` at rest using the Web Crypto API (`PBKDF2-HMAC-SHA256` + `AES-256-GCM`). It is not a replacement for an OS keychain or hardware-backed secrets manager, and JavaScript/Python runtimes cannot guarantee physical RAM wiping.
- CLASP is not formally audited or certified (no FIPS or compliance claims).
- Keep `web_fetch_allow_private_networks: false` unless you explicitly intend to fetch local/private addresses.
