# BOB WhatsApp MCP

**Break Ordinary Boundaries for WhatsApp — a universal, local-first, governed WhatsApp MCP server and pure-Go linked-device bridge for macOS, Windows, and Linux.**

[![Version](https://img.shields.io/badge/version-0.1.0-0f766e)](VERSION)
[![License: MIT](https://img.shields.io/badge/license-MIT-111827)](LICENSE)
[![Platforms](https://img.shields.io/badge/platforms-macOS%20%7C%20Windows%20%7C%20Linux%20%7C%20Docker-111827)](#quick-start)
[![Tools](https://img.shields.io/badge/MCP%20tools-114%20(4%20profiles)-111827)](#modular-toolsets)

Connect **Antigravity, Claude Code, Claude Desktop, Codex, Gemini CLI, Cursor, Windsurf, VS Code, or any MCP-capable agent** to your **personal or WhatsApp Business mobile account** via standard Linked Devices—with local SQLite + FTS5 history, preallocated idempotent delivery, explicit human confirmation gates, tamper-evident audit logs, encrypted cross-platform backups, and **zero Go/C compiler required** when installed from platform wheels or Docker.

---

## Why BOB WhatsApp MCP?

Most WhatsApp MCP servers expose 8–15 basic tools with zero delivery safety, break on Windows due to CGO `go-sqlite3` dependencies, and drop messages across WhatsApp's LID migration. **BOB WhatsApp MCP** gives you a complete 7-layer local control plane:

| Capability | Typical WhatsApp MCPs | **BOB WhatsApp MCP (`0.1.0`)** |
|---|---|---|
| **Windows / macOS / Linux** | Manual Go + GCC + JSON path hacks | **Pure-Go (`CGO_ENABLED=0`) `modernc.org/sqlite` + built-in FTS5 + OS-native CLI** |
| **Zero-daemon UX** | Must manually babysit 2 processes | **Auto-managed bridge sidecar** (or 1-command `launchd` / `systemd` / Windows Task) |
| **Pairing options** | Terminal QR only (breaks in some shells) | **Terminal QR, localhost browser QR (`--web`), and 8-digit `--phone` code** |
| **Tool surface & context fit** | Fixed small list or bloated dump | **114 tools across 4 profiles (`core` 26, `social` 83, `orchestrator` 57, `full` 114)** |
| **Send safety & anti-spam** | Direct unconfirmed send | **Single-use local drafts, `confirm=true`, allow/block lists, quiet hours, daily caps** |
| **Crash & timeout recovery** | Blind retry → duplicate texts | **Preallocated IDs, SHA-256 byte-bound media, transactional outbox, ambiguous non-retry** |
| **Account history & LID** | Often splits `@lid` & PN chats | **Canonical PN-to-LID resolution + `unify-lid` + `.zip`/`.txt` export importer** |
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

### 2. Pair Your WhatsApp Account (Once)

Scan QR in terminal, open a crisp local browser QR (`--web`, great on Windows), or link by phone number:
```sh
bob-whatsapp pair                 # Terminal QR
bob-whatsapp pair --web           # Localhost browser PNG QR
bob-whatsapp pair --phone 15551234567
```
On your phone: **WhatsApp → Settings → Linked Devices → Link a device**.

### 3. Register Your AI Agent (One Command)

```sh
bob-whatsapp setup --client antigravity      # or: claude-code, claude-desktop, codex, gemini, cursor, windsurf, vscode, all
```
By default this registers the **`core` toolset (26 tools)** with **`--auto-bridge`**, so your agent automatically starts and attaches to your paired bridge over loopback without manual background daemon setup.

Pass `--toolset social` (83 WhatsApp tools) or `--toolset full` (all 114 tools) when you want groups, polls, Channels, Status, privacy controls, or durable worker orchestration.

### 4. Verify Health

```sh
bob-whatsapp doctor
```
Restart your AI agent and ask it to run `get_runtime_health` or inspect `whatsapp://status`.

---

## Modular Toolsets

| Profile | Count | Best For |
|---|---|---|
| `core` *(default)* | 26 | Daily coding/personal assistants (contacts, chats, FTS5 history, events cursor, drafts, text/reply/edit, media send/download, reactions, receipts, presence, group info) |
| `social` *(alias `whatsapp`)* | 83 | Full WhatsApp surface: group/community admin, polls & voting, contacts, locations, stickers, text forward, archive/pin/mute/star, Channels, Status, call signalling, privacy & blocklist |
| `orchestrator` | 57 | `core` + durable multi-agent queues, renewable leases, checkpoints, memory, hash-bound human approvals, schedules, handoffs, connector policies, budgets & evaluations |
| `full` | 114 | Everything enabled simultaneously |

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

See [docs/README.md](docs/README.md) for architecture, capability matrix, security policy, and connector contracts.
