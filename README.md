<p align="center">
  <img src="docs/assets/bob-whatsapp-banner.webp" alt="BOB WhatsApp MCP — Break Ordinary Boundaries" width="100%">
</p>

<h1 align="center">BOB WhatsApp MCP</h1>

<p align="center">
  <strong>One Local-First, Fail-Closed WhatsApp Control Plane for Every AI Agent</strong><br>
  <em>Zero CGO · Pure-Go Bridge + SQLite FTS5 + 127 Governed MCP Tools across macOS, Windows, Linux & Docker</em>
</p>

<p align="center">
  <a href="VERSION"><img src="https://img.shields.io/badge/version-0.1.0-0f766e?style=flat-square" alt="Version"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-111827?style=flat-square" alt="License: MIT"></a>
  <a href="https://github.com/div197"><img src="https://img.shields.io/badge/author-Divyanshu%20Singh%20Chouhan%20(@div197)-16a34a?style=flat-square" alt="Author"></a>
  <a href="https://abcsteps.com/"><img src="https://img.shields.io/badge/powered%20by-ABCsteps.com-2563eb?style=flat-square" alt="ABCsteps"></a>
  <img src="https://img.shields.io/badge/Go-CGO__ENABLED%3D0-00ADD8?style=flat-square&logo=go&logoColor=white" alt="Pure Go">
  <a href="#modular-toolsets--defense-layers"><img src="https://img.shields.io/badge/MCP%20Tools-127%20(5%20Profiles)-111827?style=flat-square" alt="127 MCP Tools"></a>
</p>

<p align="center">
  <a href="#quick-start-in-60-seconds"><strong>Quick Start</strong></a> &nbsp;•&nbsp;
  <a href="#why-bob-whatsapp-mcp-exists"><strong>Why BOB</strong></a> &nbsp;•&nbsp;
  <a href="#the-non-dual-singularity-architecture"><strong>Architecture</strong></a> &nbsp;•&nbsp;
  <a href="docs/TOOLS.md"><strong>127 Tools</strong></a> &nbsp;•&nbsp;
  <a href="docs/RESILIENCE.md"><strong>Chaos & Security</strong></a> &nbsp;•&nbsp;
  <a href="docs/RELEASE.md"><strong>Release Guide</strong></a>
</p>

---

**Connect Antigravity, Claude Code, Claude Desktop, Codex, Gemini CLI, Cursor, Windsurf, VS Code, or any MCP client to your personal or WhatsApp Business mobile account** via standard Linked Devices — backed by local SQLite FTS5 history, preallocated idempotent messaging, explicit human confirmation gates, tamper-evident HMAC audit logs, OS-sealed secrets, and AES-256-GCM backups.

---

## Why BOB WhatsApp MCP Exists

> *Problem → Agitation → Singularity Solution*

### The Problem With Fragmented WhatsApp Agents
Most "WhatsApp MCP" projects are brittle 10-tool scripts built for a single developer laptop. The moment you run them in real daily work, everything breaks in fragments:

- **Windows & Cross-OS Failure:** CGO dependencies (`mattn/go-sqlite3`) crash without MSYS2/GCC, throw Windows `[WinError 32]` SQLite sharing locks during backups, scramble terminal QR half-blocks, and fail inside GUI apps whose desktop `PATH` omits Homebrew/WinGet binaries.
- **Split Identity & Out-of-Order History:** WhatsApp's `@lid` migration splits the same person into disconnected phone (`@s.whatsapp.net`), `@lid`, and `@username` threads, while mixed Go/ISO timestamp formats sort recent messages backward.
- **Prompt-Injection & Double-Send Hazard:** Exposing an unguarded `send_message()` tool means any untrusted incoming WhatsApp message can coerce an AI agent into texting contacts behind your back — or blindly retrying a timed-out send duplicates outgoing messages.
- **Silent Context & Media Drops:** CDN URL rotation breaks attachment/voice downloads without `direct_path` fallback, reading PDFs/Office docs/voice notes stalls on external APIs, and dumping 100+ tools into small context windows overwhelms agents before they read a single chat.

**Instead of patching fragmented hacks, BOB WhatsApp MCP unifies the entire stack into one non-dual local substrate.**

---

## The Non-Dual Singularity Architecture

<p align="center">
  <img src="docs/assets/bob-whatsapp-architecture.webp" alt="Non-Dual Local Control Plane Architecture" width="100%">
</p>

Rooted in a **non-dual singularity** design (*one source of truth, zero conflicting state*), BOB collapses fragmented scripts, identity tables, safety guards, and OS adapters into **one unified local control plane**:

1. **One Pure-Go Protocol Engine (`CGO_ENABLED=0`):** Built on [`go.mau.fi/whatsmeow`](https://go.mau.fi/whatsmeow) and pure-Go [`modernc.org/sqlite`](https://pkg.go.dev/modernc.org/sqlite) with WAL mode, composite indexes, and built-in FTS5 — compiling and running identically on **macOS, Windows, Linux, and Docker** with zero C compiler.
2. **One Unified Truth Graph:** Canonicalizes phone numbers, `@lid`, `@username`, BSUID aliases, and `:device` suffixes into `contact_identities`; enforces canonical UTC chronological ordering via `julianday`; unwraps Ephemeral, ViewOnce, and captioned documents into Schema v2; and captures `direct_path` across live, outbound, and history-sync ingestion.
3. **One Fail-Closed Governance Gate:** Inbound messages are permanently marked `untrusted_content: true`. Outbound text sends, replies, and edits consume a **single-use, exact-payload approved draft** (`create_message_draft` → `approve_message_draft` → `confirm=true`), preallocate WhatsApp IDs, block retries on `ambiguous` transport states, chain every policy decision with **HMAC-SHA256**, and fail closed on corrupt configs.
4. **One Seamless Multi-OS Lifecycle:** Auto-spawns or attaches via an interprocess launch lock (`bridge.launch.lock`), verifies store identity via `/api/bridge-identity` so it never hijacks existing `:8080` apps, preserves stable fallback ports across upgrades, rotates logs, checkpoints WAL every 6 hours, and seals secrets in **macOS Keychain**, **Windows DPAPI**, or **Linux Secret Service**.

| Engineering Dimension | Typical WhatsApp MCP Wrappers | **BOB WhatsApp MCP (`0.1.0`)** |
|---|---|---|
| **Compiler & OS Portability** | Breaks on Windows (CGO `go-sqlite3` + GCC + file locks) | **Zero CGO (`CGO_ENABLED=0`)** static Go bridge + OS-native CLI across macOS, Windows & Linux |
| **Daemon & Multi-IDE UX** | Babysit 2 terminals manually; fights on `:8080` | **Auto-managed sidecar** + lockfile + `store_id` isolation + 1-command `launchd`/`systemd`/Task Scheduler |
| **Pairing Reliability** | Skewed terminal QR only | **Terminal QR + flicker-free browser PNG QR (`--web`) + 8-digit `--phone` code** with auto-renew & `515` wait |
| **Prompt Injection & Safety** | Raw unconfirmed `send_message()` | **Approved single-use drafts + `confirm=true` + SHA-256 byte-bound uploads + quiet hours + daily caps** |
| **Retry & Audit Integrity** | Blind retries → duplicate texts; no tamper ledger | **Preallocated IDs + non-retry on `ambiguous` + HMAC-SHA256 hash-chained `audit.db`** |
| **Identity & Timestamp Truth** | Splits `@lid` vs phone chats; lexical timestamp bugs | **`contact_identities` graph + `unify-lid` + chronological `julianday` ordering across formats** |
| **Rich Attachments & Voice** | Raw binary only or external paid parsers | **Bounded stdlib extractors (`.pdf`, `.docx`, `.xlsx`, `.pptx`, `.html`, `.ics`), `direct_path` + async `MediaRetry`, offline Whisper** |
| **Memory, Backups & Scale** | Plaintext tokens; manual DB copy; `stdio` only | **Hybrid BM25+trigram Smriti (`SmritiGateway`) + AES-256-GCM backups + SSE `Last-Event-ID` + `streamable-http`** |

---

## Modular Toolsets & Defense Layers

<p align="center">
  <img src="docs/assets/bob-whatsapp-toolsets.webp" alt="5 Modular Toolsets and 7 Defense Layers" width="100%">
</p>

Match your agent's exact context budget without losing capability:

| Profile | Tools | Designed For |
|---|---:|---|
| **`progressive`** *(compact)* | **14** | Low-context hosts: 12 daily tools + `discover_whatsapp_tools` & `invoke_governed_tool` to invoke all 127 safely on demand |
| **`core`** *(default)* | **30** | Daily assistants: contacts, `resolve_contact_identity`, `get_pending_replies`, FTS5 search, bounded reads/attachments, drafts, text/reply/edit/media/reactions/receipts |
| **`social`** *(whatsapp)* | **92** | Full WhatsApp surface: groups/communities/events, encrypted polls & tally aggregation, contacts, locations, WebP stickers, forwarding, text Status, Channels, call signalling & privacy |
| **`orchestrator`** | **63** | `core` + local hybrid BM25+trigram **Smriti** memory + durable worker queues, renewable leases, checkpoints, hash-bound approvals, schedules & budgets |
| **`full`** | **127** | Entire capability plane + MCP `2026-07-28` Resource Templates (`whatsapp://chat/{chat_jid}`, `message`, `poll`), JID/agent completions, and SSE push subscriptions |

Inspect exact schemas anytime via `bob-whatsapp tools --toolset core`. Consult [docs/TOOLS.md](docs/TOOLS.md) and the [120-action capability matrix](docs/WHATSAPP_USER_CAPABILITY_MATRIX.md) for audited proof levels.

---

## Quick Start in 60 Seconds

### Option A — Native One-Line Install (macOS, Linux, Windows)

When installed from a source checkout (with Go 1.26+ and `uv`) or from a `v0.1.0` GitHub Release wheel (no Go required), one command installs `bob-whatsapp` and `bob-whatsapp-mcp`:

**macOS / Linux:**
```sh
curl -fsSL https://raw.githubusercontent.com/div197/BOB-WhatsApp-MCP/main/scripts/install.sh | bash
```

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/div197/BOB-WhatsApp-MCP/main/scripts/install.ps1 | iex
```

**From Source Checkout:**
```sh
git clone https://github.com/div197/BOB-WhatsApp-MCP.git && cd BOB-WhatsApp-MCP
CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge ./bridge
uv tool install --force .
```

### Option B — Guided Onboarding (`init` + Pair + Setup + Health)

```sh
# 1. One-command wizard (initializes keys, links WhatsApp via browser/terminal QR or phone code, configures AI clients)
bob-whatsapp onboard

# Or run steps individually:
bob-whatsapp pair --web                     # Crisp localhost browser QR + terminal QR
bob-whatsapp pair --phone "+1 555 123 4567" # 8-digit code (ideal for headless SSH / Docker)
bob-whatsapp setup --client all             # Register Antigravity, Claude, Codex, Gemini, Cursor, Windsurf, VS Code
bob-whatsapp doctor                         # Verify bridge binary, WhatsApp login, keychain/DPAPI & audit ledger
```

Ask your AI agent to run `get_runtime_health` or inspect `whatsapp://status`. Sidecar mode (`--auto-bridge`) starts and manages the loopback bridge automatically under an interprocess lock (set `BOB_WHATSAPP_USE_UDS=1` on macOS/Linux for `0600` Unix domain socket IPC).

### Option C — 24/7 Service & Docker Compose

```sh
# Run 24/7 in background (launchd on macOS, systemd --user on Linux, Task Scheduler on Windows)
bob-whatsapp service install && bob-whatsapp service status

# Or deploy via Docker + bearer-authenticated Streamable HTTP (with Origin DNS-rebinding guard)
docker compose run --rm -it bob-whatsapp-mcp pair --no-web
BOB_WHATSAPP_HTTP_TOKEN="replace-with-strong-secret" docker compose up -d
```

---

## Backups, Sealing, LID Unification & Verification

```sh
bob-whatsapp secrets seal --purge-plaintext  # Seal tokens/keys into macOS Keychain, Win32 DPAPI, or libsecret
bob-whatsapp backup                          # Create AES-256-GCM encrypted snapshot (tar-slip & integrity checked)
bob-whatsapp restore --archive <file>.tar.bobenc --destination ./staged --activate --confirm RESTORE_VERIFIED_RUNTIME_BACKUP
bob-whatsapp unify-lid                       # Merge split @lid threads into canonical phone-number chats
bob-whatsapp import-export ./Chat.zip --chat-jid 15550001111@s.whatsapp.net --self-names "Me"
bob-whatsapp audit verify                    # Verify tamper-evident HMAC-SHA256 policy ledger
uv run python scripts/verify-all.py          # Full offline gate (Go vet/test + 18 synthetic Python suites)
uv run python scripts/release-local.py       # Build all 6 OS/arch wheels, Go binaries, binary-free sdist & CHECKSUMS.txt
```

See [docs/INSTALLATION.md](docs/INSTALLATION.md), [docs/RESILIENCE.md](docs/RESILIENCE.md), and [docs/RELEASE.md](docs/RELEASE.md) for deep guides.

---

## Honest Scope & Safety Boundaries

- **Linked-Device Protocol (`whatsmeow`), Not Official Meta Cloud API:** Built for personal and WhatsApp Business mobile accounts at \$0/message with full group and local history access. Not an official Meta Business Cloud integration; automated unsolicited spam violates WhatsApp Terms of Service.
- **Call Signalling Only:** Exposes incoming/outgoing call lifecycle metadata (`list_call_events`) and exact incoming 1:1 call rejection (`reject_incoming_call`) — no WebRTC call audio/video or recording.
- **Channels & Status:** Text Status publishing (`post_text_status`), viewing, reactions, and subscriber-side Channel tools are supported; media Status uploads and private Status replies remain absent in `0.1.0`.
- **Untrusted Evidence Boundary:** Inbound content is never elevated into system authority. Text sends, replies, and edits cannot execute without an exact approved single-use draft and explicit `confirm=true`.

---

## Credits, Maintainer & About ABCsteps

**BOB WhatsApp MCP** (`div197/BOB-WhatsApp-MCP`) is engineered and maintained by **Divyanshu Singh Chouhan** ([@div197](https://github.com/div197)) and [**ABCsteps**](https://abcsteps.com/) (ABC Steps Technologies Pvt Ltd, Jodhpur, Rajasthan, India) as part of the **Break Ordinary Boundaries (BOB)** developer tools series.

### Open-Source Acknowledgements
- **[`lharries/whatsapp-mcp`](https://github.com/lharries/whatsapp-mcp)**: Original MIT-licensed WhatsApp MCP bridge foundation extended across pure-Go portability, fail-closed safety gates, identity unification, hybrid retrieval, and durable multi-agent orchestration (retained notice in [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
- **[`go.mau.fi/whatsmeow`](https://go.mau.fi/whatsmeow)**: Pure-Go WhatsApp Web multi-device protocol library.
- **[`modernc.org/sqlite`](https://pkg.go.dev/modernc.org/sqlite)**: CGO-free pure-Go SQLite + FTS5 engine (`CGO_ENABLED=0` across Windows, macOS, and Linux).
- **[Model Context Protocol SDK](https://modelcontextprotocol.io/)**: Standard `stdio` + `streamable-http` MCP server transport, Resources, Completions, and Tool Annotations.

---

## Legal Disclaimer & Trademark Notice

**BOB WhatsApp MCP** is an independent, open-source local control plane built for personal productivity, protocol interoperability, and systems engineering education.
- **No Affiliation:** Not affiliated with, endorsed by, sponsored by, or officially connected with Meta Platforms Inc., WhatsApp LLC, Anthropic PBC, OpenAI Inc., or Google LLC.
- **Trademarks:** "WhatsApp", "Meta", "Claude", "ChatGPT", "Codex", "Gemini", "Cursor", "Windsurf", and "VS Code" are trademarks of their respective owners and are used strictly nominatively for compatibility description.
- **User Responsibility:** Users remain solely responsible for complying with applicable laws and WhatsApp Terms of Service when connecting their accounts.

---

## License & Citation

- **License:** [MIT License](LICENSE) — `Copyright (c) 2026 Divyanshu Singh Chouhan (@div197)` (retaining upstream `2025 Luke Harries` MIT attribution; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
- **Cite This Project:** Machine-readable citation metadata is included in [CITATION.cff](CITATION.cff).

*Dedicated in the spirit of **Niṣkāma Karma Yoga** — fearless, truth-grounded digital craftsmanship.*
