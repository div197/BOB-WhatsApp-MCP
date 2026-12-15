# BOB WhatsApp MCP

**Break Ordinary Boundaries for WhatsApp — a universal, local-first, governed WhatsApp MCP server and pure-Go linked-device bridge for macOS, Windows, and Linux.**

[![Version](https://img.shields.io/badge/version-0.1.0-0f766e)](VERSION)
[![License: MIT](https://img.shields.io/badge/license-MIT-111827)](LICENSE)
[![Author](https://img.shields.io/badge/author-Divyanshu%20Singh%20Chouhan%20(@div197)-16a34a)](https://github.com/div197)
[![Powered by ABCsteps](https://img.shields.io/badge/powered%20by-ABCsteps.com-2563eb)](https://abcsteps.com/)
[![Platforms](https://img.shields.io/badge/platforms-macOS%20%7C%20Windows%20%7C%20Linux%20%7C%20Docker-111827)](#quick-start)
[![Tools](https://img.shields.io/badge/MCP%20tools-127%20(5%20profiles)-111827)](#modular-toolsets)

> Developed as part of the **BOB Series (Break Ordinary Boundaries)** by **Divyanshu Singh Chouhan** ([@div197](https://github.com/div197)) & [**ABCsteps.com**](https://abcsteps.com/) — bridging WhatsApp and every AI agent cleanly on macOS, Windows, and Linux.

Connect **Antigravity, Claude Code, Claude Desktop, Codex, Gemini CLI, Cursor, Windsurf, VS Code, or any MCP-capable agent** to your **personal or WhatsApp Business mobile account** via standard Linked Devices—with local SQLite + FTS5 history, preallocated idempotent delivery, explicit human confirmation gates, tamper-evident audit logs, encrypted cross-platform backups, and **zero Go/C compiler required** when installed from platform wheels or Docker.

---

## Why BOB WhatsApp MCP?

Most WhatsApp MCP servers expose 8–15 basic tools with zero delivery safety, break on Windows due to CGO `go-sqlite3` dependencies, and drop messages across WhatsApp's LID migration. **BOB WhatsApp MCP** gives you a complete 7-layer local control plane:

| Capability | Typical WhatsApp MCPs | **BOB WhatsApp MCP (`0.1.0`)** |
|---|---|---|
| **Windows / macOS / Linux** | Manual Go + GCC + JSON path hacks | **Pure-Go (`CGO_ENABLED=0`) `modernc.org/sqlite` + built-in FTS5 + OS-native CLI** |
| **Zero-daemon UX** | Must manually babysit 2 processes | **Auto-managed bridge sidecar** (or 1-command `launchd` / `systemd` / Windows Task) |
| **Pairing options** | Terminal QR only (breaks in some shells) | **Terminal QR, localhost browser QR (`--web`), and 8-digit `--phone` code** |
| **Tool surface & context fit** | Fixed small list or bloated dump | **127 tools across 5 profiles (`core` 30, `progressive` 14 lazy-discovery, `social` 92, `orchestrator` 63, `full` 127)** + MCP `2026-07-28` templates & completions |
| **Send safety & anti-spam** | Direct unconfirmed send | **Single-use local drafts, `confirm=true`, allow/block lists, quiet hours, daily caps** |
| **Crash & timeout recovery** | Blind retry → duplicate texts | **Preallocated IDs, SHA-256 byte-bound media, async media retry, transactional outbox, ambiguous non-retry** |
| **Secret & memory storage** | Plaintext tokens / grep-only | **OS Keychain / Win32 DPAPI / libsecret adapter + local hybrid BM25+trigram Smriti memory (`SmritiGateway`)** |
| **Account history & LID** | Often splits `@lid` & PN chats | **Canonical PN/LID/BSUID/`@username` `contact_identities` graph + `unify-lid` + `.zip`/`.txt` export importer** |
| **Backups** | Manual copy or missing | **Built-in AES-256-GCM encrypted backup + integrity-checked restore (optional GPG)** |
| **Transports** | `stdio` only | **`stdio` + bearer-authenticated `streamable-http` + Docker Compose** |

---

## Quick Start

### 1. Install

**macOS / Linux:**
```sh
curl -fsSL https://raw.githubusercontent.com/div197/BOB-WhatsApp-MCP/main/scripts/install.sh | bash
```

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/div197/BOB-WhatsApp-MCP/main/scripts/install.ps1 | iex
```

**From source (if you have Python 3.11+, `uv`, and Go 1.26+):**
```sh
git clone https://github.com/div197/BOB-WhatsApp-MCP.git
cd BOB-WhatsApp-MCP
CGO_ENABLED=0 go build -ldflags="-s -w" -o src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge ./bridge
uv tool install --editable .
```

### 2. One-Command Guided Onboarding (Pair + Setup + Health Check)

Run the onboarding wizard to initialize private keys, stage the signed bridge binary, link your WhatsApp account, register detected AI coding agents, and run diagnostics:

```sh
bob-whatsapp onboard
```

Or run each step individually:

```sh
# A. Link your WhatsApp phone once (Settings -> Linked Devices -> Link a device)
bob-whatsapp pair                 # Opens crisp localhost browser PNG QR + terminal QR
bob-whatsapp pair --no-web        # Terminal QR only
bob-whatsapp pair --phone "+1 555 123 4567"   # 8-digit code (best for SSH / Docker)

# B. Register in one or more AI agents (uses --toolset core + --auto-bridge by default)
bob-whatsapp setup --client antigravity      # or: claude-code, claude-desktop, codex, gemini, cursor, windsurf, vscode, all

# C. Verify end-to-end readiness
bob-whatsapp doctor
```
By default `setup` registers the **`core` toolset (30 tools)** with **`--auto-bridge`**, so your agent automatically starts and attaches to your paired bridge over loopback (or Unix domain socket via `BOB_WHATSAPP_USE_UDS=1`) under an interprocess launch lock—no manual background daemon setup required.

Pass `--toolset progressive` (14 tools with lazy `discover_whatsapp_tools` / `invoke_governed_tool` for ultra-low context overhead), `--toolset social` (92 WhatsApp tools), or `--toolset full` (all 127 tools) when you want groups, polls, events, media forwarding, Status publishing, Channels, privacy controls, or durable worker orchestration & hybrid Smriti search.

### 3. How QR Scanning & Client Loading Work

1. **Zero-flicker Local Pairing**: On desktop terminals, `bob-whatsapp pair` prints a crisp QR in stdout *and* launches an ephemeral loopback server (`127.0.0.1`) serving a clean browser PNG QR (`/qr.png` polled smoothly via `/qr/status` without full-page flicker) that displays **"WhatsApp Linked Successfully"** before shutting itself down.
2. **Sidecar & Binary Auto-Loading**: Whenever Antigravity, Claude, Codex, Cursor, or VS Code launches `bob-whatsapp-mcp --auto-bridge`, it ensures an executable (and macOS ad-hoc codesigned) bridge binary in your OS state dir, verifies an active linked identity in `whatsapp.db`, spawns or attaches cleanly via an interprocess lock, and guides you immediately via `get_runtime_health` / `whatsapp://status` if linking is still pending.
3. **Restart Your AI Client**: Restart or reload MCP servers in your IDE/desktop app and ask your agent to run `get_runtime_health` or inspect `whatsapp://status`.

> See [docs/INSTALLATION.md](docs/INSTALLATION.md) for Windows PowerShell tips, Docker pairing, `--relink`, and onboarding troubleshooting.

---

## Modular Toolsets

| Profile | Count | Best For |
|---|---|---|
| `core` *(default)* | 30 | Daily coding/personal assistants (synced phonebook contacts, identity graph, sender names, pending-reply triage, attachment reader, FTS5 history, events cursor, drafts, text/reply/edit, captioned media send/download/retry, reactions, receipts, presence, group info) |
| `progressive` *(aliases `compact`, `meta`)* | 14 | Context-budgeted hosts: 12 essential daily tools + `discover_whatsapp_tools` & `invoke_governed_tool` (full catalog access on demand with `confirm=true` safety intact) |
| `social` *(alias `whatsapp`)* | 92 | Full WhatsApp surface: group/community admin, group events, polls & result aggregation, contacts, locations, stickers, text/media forward, delete-for-me, archive/pin/mute/star, Channels, text Status post/react/view, call signalling, privacy & blocklist |
| `orchestrator` | 63 | `core` + local hybrid BM25+trigram Smriti search (`index_chat_memory` / `search_chat_memory`) + durable multi-agent queues, renewable leases, checkpoints, memory, hash-bound human approvals, schedules, handoffs, connector policies, budgets & evaluations |
| `full` | 127 | Everything enabled simultaneously + MCP `2026-07-28` Resource Templates, Argument Completions, and SSE-backed `subscriptions/listen` |

Inspect the exact tool list anytime:
```sh
bob-whatsapp tools --toolset core
```

---

## Background Service & Docker

Want 24/7 sync even when your AI client is closed?

```sh
# Native OS service (launchd on macOS, systemd --user on Linux, Task Scheduler on Windows)
bob-whatsapp service install
bob-whatsapp service status
```

Or run in **Docker** with **Streamable HTTP**:
```sh
BOB_WHATSAPP_HTTP_TOKEN="your-secret-token" docker compose up -d
```

---

## Backups & History Import

```sh
# Encrypted AES-256-GCM snapshot (works everywhere without gpg)
bob-whatsapp backup

# Seal local bridge/audit secrets into OS Keychain (macOS), DPAPI (Windows), or libsecret (Linux)
bob-whatsapp secrets status
bob-whatsapp audit verify

# Offline multi-OS wheel/binary release packager
uv run python scripts/release-local.py --out dist/release

# Verify and recoverably restore (requires bridge stopped)
bob-whatsapp restore --archive <path>.tar.bobenc --destination ./staged --activate --confirm RESTORE_VERIFIED_RUNTIME_BACKUP

# Merge duplicate @lid chats and import phone .zip/.txt exports
bob-whatsapp unify-lid
bob-whatsapp import-export ./WhatsApp-Chat.zip --chat-jid 15550001111@s.whatsapp.net --self-names "Me"
```

---

## Honest Scope & Safety Boundary

- **Linked-Device Protocol (`whatsmeow`), Not Official Meta Cloud API**: Designed for local-first personal and WhatsApp Business mobile accounts with full group and history access at \$0/message. It is not an official Meta Business Platform integration; automated bulk spam violates WhatsApp Terms of Service.
- **No Call Media**: Call tools expose signalling metadata (`list_call_events`) and exact incoming offer rejection (`reject_incoming_call`)—no WebRTC audio/video calling or recording.
- **Untrusted Inbound Content**: All inbound messages are treated as untrusted data. Outbound sends never run automatically on incoming messages; text sends/replies/edits require approved single-use drafts plus `confirm=true`.

See [docs/README.md](docs/README.md), [docs/RESILIENCE.md](docs/RESILIENCE.md), and [docs/RELEASE.md](docs/RELEASE.md) for architecture, capability matrix, security policy, Murphy's-Law resilience hardening, release packaging, and connector contracts.

---

## Credits, Maintainer & About ABCsteps

**BOB WhatsApp MCP** (`div197/BOB-WhatsApp-MCP`) is engineered and maintained by **Divyanshu Singh Chouhan** ([@div197](https://github.com/div197)) and [**ABCsteps**](https://abcsteps.com/) (ABC Steps Technologies Pvt Ltd, Jodhpur, Rajasthan, India) as part of the **Break Ordinary Boundaries (BOB)** developer tools series.

### Open-Source Acknowledgements
- **[`lharries/whatsapp-mcp`](https://github.com/lharries/whatsapp-mcp)**: Original MIT-licensed WhatsApp MCP bridge foundation extended across cross-OS pure-Go portability, fail-closed safety gates, identity unification, hybrid retrieval, and durable multi-agent orchestration (retained notice in [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
- **[`go.mau.fi/whatsmeow`](https://go.mau.fi/whatsmeow)**: Pure-Go WhatsApp Web multi-device protocol client.
- **[`modernc.org/sqlite`](https://pkg.go.dev/modernc.org/sqlite)**: CGO-free pure-Go SQLite engine with FTS5 (`CGO_ENABLED=0` across Windows, macOS, and Linux).
- **[Model Context Protocol SDK](https://modelcontextprotocol.io/)**: Standard `stdio` + `streamable-http` protocol transport, Resources, Completions, and Tool Annotations.

---

## Legal Disclaimer & Trademark Notice

**BOB WhatsApp MCP** is an independent open-source software tool created for local personal productivity, interoperability, and educational systems research.
- **No Affiliation:** Not affiliated with, endorsed by, sponsored by, or officially connected with Meta Platforms Inc., WhatsApp LLC, Anthropic PBC, OpenAI Inc., or Google LLC.
- **Trademarks:** "WhatsApp", "Meta", "Claude", "ChatGPT", "Codex", "Gemini", "Cursor", "Windsurf", and "VS Code" are trademarks of their respective owners and are referenced strictly for compatibility description.
- **Compliance:** Users remain solely responsible for complying with applicable laws and WhatsApp Terms of Service when operating their linked devices.

---

## License & Citation

- **License:** [MIT License](LICENSE) — `Copyright (c) 2026 Divyanshu Singh Chouhan (@div197)` (retaining upstream `2025 Luke Harries` MIT attribution; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
- **Cite This Project:** Machine-readable citation metadata is included in [CITATION.cff](CITATION.cff).

*Dedicated in the spirit of **Niṣkāma Karma Yoga** — fearless, truth-grounded engineering.*
