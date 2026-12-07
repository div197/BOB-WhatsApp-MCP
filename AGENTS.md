# BOB WhatsApp MCP — Agent Guide

Use this repository as the clean, cross-platform public implementation of **BOB WhatsApp MCP**:

- `bridge/` — Pure-Go (`CGO_ENABLED=0`) WhatsApp Web multidevice bridge using `go.mau.fi/whatsmeow` + `modernc.org/sqlite` (WAL + built-in FTS5).
- `src/bob_whatsapp_mcp/` — Python MCP server (`stdio` and `streamable-http`), CLI (`bob-whatsapp`), policy/outbox/HMAC audit, orchestration, backup/restore, importers, and client setup adapters.
- `tests/` — Synthetic, offline verification suites covering safety, outbox, MCP stdio contracts, toolsets, AES-GCM backup/restore, importers, and cross-OS path handling.
- `scripts/verify-all.py` — Authoritative cross-platform verification gate.

## Engineering Rules

1. Never introduce CGO dependencies or OS-specific hardcodes without explicit cross-OS fallbacks.
2. Never relax `confirm=true`, single-use approved draft verification, SHA-256 byte-bound uploads, or non-retry on `ambiguous` delivery.
3. Keep all tests synthetic and run `uv run python scripts/verify-all.py` after every change.
