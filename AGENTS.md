# BOB WhatsApp MCP — Agent Guide

Use this repository as the clean, cross-platform public implementation of **BOB WhatsApp MCP** (`div197/BOB-WhatsApp-MCP`):

- `bridge/` — Pure-Go (`CGO_ENABLED=0`) WhatsApp Web multidevice bridge (`go.mau.fi/whatsmeow` + `modernc.org/sqlite`, WAL + built-in FTS5 + composite/partial indexes + `Last-Event-ID` resumable SSE + `/api/reads/*` gateway + `/api/bridge-identity`).
- `src/bob_whatsapp_mcp/` — Python MCP server (`mcp>=2.0.0,<3`, `stdio` and bearer-authenticated `streamable-http`), CLI (`bob-whatsapp` / `bob-whatsapp-mcp`), fail-closed policy/outbox/HMAC audit, orchestration, AES-256-GCM tar-slip-hardened backup/restore, exporters/importers, persistent HTTP/UDS client pooling, stdlib attachment extractors (`.pdf`/`.docx`/`.xlsx`/`.pptx`/`.html`/`.ics`), Smriti hybrid retrieval, and client setup adapters.
- `tests/` — Synthetic, offline verification suites (18 suites covering safety, outbox, MCP contracts, toolsets, backups, importers, side-by-side isolation, Murphy chaos/stress, and cross-OS path handling).
- `scripts/verify-all.py` — Authoritative cross-platform verification gate (Go format/vet/test + all `tests/test_*.py` + Python compileall).

## Engineering Rules

1. Never introduce CGO dependencies or OS-specific hardcodes without explicit cross-OS fallbacks.
2. Never relax `confirm=true`, single-use approved draft verification, SHA-256 byte-bound uploads, or non-retry on `ambiguous` delivery.
3. Keep all tests synthetic and run `uv run python scripts/verify-all.py` after every change.

## Current State & Cross-Computer Onboarding (`0.1.x`)

When picking up this repository on a fresh computer (macOS, Windows, or Linux), inspect [CHANGELOG.md](CHANGELOG.md), [docs/README.md](docs/README.md), and [docs/RESILIENCE.md](docs/RESILIENCE.md) to get immediate context on what is implemented and verified:

- **Zero-CGO Cross-OS Runtime**: Bridge builds cleanly with `CGO_ENABLED=0` for `darwin/{amd64,arm64}`, `linux/{amd64,arm64}`, and `windows/{amd64,arm64}`. Platform wheels and sdist are built and SHA-256 verified via `scripts/build-wheels.py --sdist --verify`.
- **Side-by-Side Store Isolation**: Never attach to or overwrite another live bridge on `:8080` blindly. `bridge_manager` verifies `store_id` via `/api/bridge-identity`, uses an interprocess `bridge.launch.lock`, and keeps manual/dev testing isolated when passed `--state-dir <path>` or `BOB_WHATSAPP_HOME=<path>`. Never point two bridge daemons at the same `whatsapp.db`.
- **Time, JID & Filename Consistency**: Go stores UTC SQLite `_time_format=sqlite` timestamps; Python and Go both sort mixed timestamp formats chronologically via `julianday` (`sqlTimestampJulianExpr` / `_sqlite_julian_expr`), strip `:device` AD suffixes uniformly, escape SQL `LIKE` wildcards, route punctuation-only FTS queries to `LIKE`, and sanitize Windows DOS reserved device stems (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`) + long UTF-8 names in `safeMediaFilename`.
- **Murphy Fail-Closed & Chaos Protections**: Corrupt/malformed `profile.json` or invalid `quiet_hours` fail closed without crashing CLI/diagnostics; `backup.py` blocks AES-GCM tampering, Windows backslash/`C:` drive tar-slips, symlinks, and manifest path escapes; `ClosingSQLiteConnection` prevents Windows `[WinError 32]` handle locks; `read_downloaded_media` caps reads and blocks XML DTD/entity and zip bombs.
- **Verification & Windows Kernel Note**: `uv run python scripts/verify-all.py` and `(cd bridge && CGO_ENABLED=0 go vet ./... && CGO_ENABLED=0 GOOS=windows go vet ./... && CGO_ENABLED=0 go test -count=1 ./...)` run offline with synthetic fixtures. Full Windows kernel verification (DPAPI, Task Scheduler, Defender SmartScreen, native `bob-whatsapp-bridge.exe` execution) requires a real Windows host or Windows 11 ARM64 VM (`utmapp/UTM` + `TuringSoftware/CrystalFetch`).

## Documentation Sync Contract (Leave the Repo Hand-Off Ready)

Whenever you modify code, schemas, CLI commands, MCP tools/prompts, safety boundaries, or tests on any machine, update the matching documentation **before committing and pushing**:

1. **`CHANGELOG.md`**: Record every behavioral change, bugfix, security hardening, and test suite addition under `0.1.x`.
2. **`AGENTS.md` (and `CLAUDE.md` / `.github/copilot-instructions.md`)**: Update the current state, invariants, or workflow commands if onboarding, architecture, or test commands change so the next agent on any computer starts with accurate ground truth.
3. **Reference Guides (`docs/`)**: Keep [docs/TOOLS.md](docs/TOOLS.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/INSTALLATION.md](docs/INSTALLATION.md), [docs/RESILIENCE.md](docs/RESILIENCE.md), and [docs/README.md](docs/README.md) accurate—never claim live verification that wasn't run after your last edit.
