<p align="center">
  <img src="docs/assets/bob-whatsapp-banner.webp" alt="BOB WhatsApp MCP — Local-first WhatsApp bridge and MCP server for AI assistants across macOS, Windows, Linux, and Docker" width="100%">
</p>

<h1 align="center">BOB WhatsApp MCP</h1>

<p align="center">
  <strong>Give Claude, Codex, Antigravity, Cursor, Gemini &amp; VS Code safe, local access to your WhatsApp</strong><br>
  <em>Search full chat history, read PDFs &amp; voice notes, and draft replies — nothing ever sends without your explicit approval.</em><br>
  <sub>Created at <a href="https://abcsteps.com/"><strong>AI Engineering School — ABCsteps.com</strong></a> by <a href="https://github.com/div197"><strong>Divyanshu Singh Chouhan (@div197)</strong></a></sub>
</p>

<p align="center">
  <a href="https://github.com/div197/BOB-WhatsApp-MCP/releases/tag/v0.1.0"><img src="https://img.shields.io/badge/release-v0.1.0-0f766e?style=flat-square" alt="Release v0.1.0"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-111827?style=flat-square" alt="MIT License"></a>
  <a href="https://abcsteps.com/"><img src="https://img.shields.io/badge/AI%20Engineering%20School-ABCsteps.com-2563eb?style=flat-square" alt="AI Engineering School — ABCsteps.com"></a>
  <img src="https://img.shields.io/badge/Mac%20%7C%20Windows%20%7C%20Linux%20%7C%20Docker-ready-00ADD8?style=flat-square" alt="Cross-platform Mac Windows Linux Docker">
  <a href="#pick-the-right-toolset-for-your-ai"><img src="https://img.shields.io/badge/MCP%20Tools-127%20(5%20Profiles)-111827?style=flat-square" alt="127 MCP Tools across 5 profiles"></a>
</p>

<p align="center">
  <a href="#get-started-in-60-seconds"><strong>Quick Start</strong></a> &nbsp;•&nbsp;
  <a href="#why-people-use-bob-whatsapp-mcp"><strong>Why BOB</strong></a> &nbsp;•&nbsp;
  <a href="#how-it-works"><strong>Architecture</strong></a> &nbsp;•&nbsp;
  <a href="#pick-the-right-toolset-for-your-ai"><strong>5 Toolsets</strong></a> &nbsp;•&nbsp;
  <a href="#frequently-asked-questions"><strong>FAQ</strong></a> &nbsp;•&nbsp;
  <a href="docs/TOOLS.md"><strong>All 127 Tools</strong></a>
</p>

---

**Connect your AI assistant directly to your personal or WhatsApp Business account** using standard Linked Devices (QR scan or 8-digit phone code). Your messages stay private on your own computer in a local searchable database — zero cloud middlemen, \$0 per message, and built-in human-in-the-loop safety.

Developed as part of **Break Ordinary Boundaries (BOB)** at [**AI Engineering School — ABCsteps.com**](https://abcsteps.com/).

---

## Get Started in 60 Seconds

No C compiler or Go toolchain required on Windows, macOS, or Linux — prebuilt verified `v0.1.0` releases install automatically:

### 1. Install
**macOS / Linux:**
```sh
curl -fsSL https://raw.githubusercontent.com/div197/BOB-WhatsApp-MCP/main/scripts/install.sh | bash
```

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/div197/BOB-WhatsApp-MCP/main/scripts/install.ps1 | iex
```

<details>
<summary>Or install from source / Docker Compose</summary>

**From Source (Go 1.26+ & `uv`):**
```sh
git clone https://github.com/div197/BOB-WhatsApp-MCP.git && cd BOB-WhatsApp-MCP
CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge ./bridge
uv tool install --force .
```

**Docker + Bearer-Protected Streamable HTTP:**
```sh
docker compose run --rm -it bob-whatsapp-mcp pair --no-web
BOB_WHATSAPP_HTTP_TOKEN="$(openssl rand -hex 32)" docker compose up -d
```
</details>

### 2. Link WhatsApp & Connect Your AI App
```sh
bob-whatsapp onboard
```
That single wizard initializes private local keys, opens a crisp localhost QR page (or pass `--phone "+1 555 123 4567"` for an 8-digit code), auto-detects installed AI apps (**Antigravity, Claude Code, Claude Desktop, Codex, Gemini CLI, Cursor, Windsurf, VS Code**), and configures them automatically.

```sh
# Useful individual commands:
bob-whatsapp doctor                         # Check connection, sync status & security ledger
bob-whatsapp service install                # Optional: keep WhatsApp synced 24/7 in background
bob-whatsapp setup --client claude-desktop  # Register one specific app anytime
```

Ask your AI assistant: **"Check `get_runtime_health` and show my recent WhatsApp chats awaiting a reply."**

---

## Why People Use BOB WhatsApp MCP

Most WhatsApp MCP projects are small weekend scripts that break on Windows, scramble contacts, or let an AI fire messages without asking. BOB was rebuilt from first principles to run reliably all year:

1. **Works Cleanly on Windows, Mac, Linux & Docker:** Zero C/GCC compiler dependencies (`CGO_ENABLED=0`), GUI-safe executable paths for Claude Desktop/Cursor, clean localhost QR scanning alongside terminal QR and 8-digit phone codes, and automatic port isolation so it never collides with existing apps on `:8080`.
2. **Never Sends a Message Behind Your Back:** Every incoming WhatsApp message is marked as untrusted data. Outbound texts, replies, and edits must go through a single-use approved draft plus explicit confirmation (`confirm=true`), and timed-out sends never blind-retry into duplicate texts.
3. **Keeps Split Contacts & Timestamps Unified:** Consolidates WhatsApp's internal `@lid` identifiers with phone numbers (`unify-lid` + `resolve_contact_identity`) and sorts mixed date formats chronologically so an AI never confuses two threads or misses today's latest reply.
4. **Reads Voice Notes, PDFs, Office Files & Long Histories:** Extracts text locally from PDF, Word, Excel, PowerPoint, HTML, and calendar `.ics` attachments without external paid APIs, measures voice-note durations / supports offline Whisper transcription, and searches years of chats fast via local SQLite full-text search + hybrid memory.

---

## How It Works

<p align="center">
  <img src="docs/assets/bob-whatsapp-architecture.webp" alt="Architecture flow from AI MCP clients through fail-closed safety gates and local SQLite storage to the pure-Go WhatsApp bridge" width="100%">
</p>

BOB keeps everything simple on a **single local control plane** — one source of truth on your device with no competing daemons or cloud relays:

| Capability | Typical Scripts | **BOB WhatsApp MCP (`0.1.0`)** |
|---|---|---|
| **Cross-OS Setup** | Breaks on Windows CGO/locks | **One-command installer + verified prebuilt wheels** (Mac, Windows, Linux, Docker) |
| **Pairing** | Terminal ASCII QR only | **Browser PNG QR + Terminal QR + 8-digit `--phone` code** |
| **AI Safety** | Raw `send_message()` | **Single-use approved drafts + `confirm=true` + quiet hours + daily send caps** |
| **Contact & Chat Accuracy** | Split `@lid` vs phone chats | **Unified `contact_identities` graph + `bob-whatsapp unify-lid`** |
| **Attachments & Voice** | Raw binary blobs | **Built-in `.pdf`, `.docx`, `.xlsx`, `.pptx`, `.html`, `.ics` reader + offline audio** |
| **Reliability & Backups** | Plaintext tokens, manual copy | **OS Keychain/DPAPI sealing + encrypted `.tar.bobenc` backups + 24/7 native service** |

<details>
<summary>Under the hood: Security & Engineering Guarantees (for engineers)</summary>

- **Zero-CGO Protocol Bridge (`bridge/`):** Built on `go.mau.fi/whatsmeow` + `modernc.org/sqlite` (WAL mode, composite/partial indexes, built-in FTS5), compiling statically across `darwin/{amd64,arm64}`, `linux/{amd64,arm64}`, and `windows/{amd64,arm64}`.
- **Fail-Closed Policy & Outbox (`control.db`):** Every policy decision is chained with HMAC-SHA256 (`bob-whatsapp audit verify`). File uploads bind an in-memory SHA-256 digest. Network ambiguity enters `ambiguous` state and blocks automatic resends. Corrupt `profile.json` configs fail closed automatically.
- **OS-Native Secret Sealing & Encrypted Snapshots:** `bob-whatsapp secrets seal --purge-plaintext` stores tokens in macOS Keychain, Win32 DPAPI, or Linux Secret Service. `bob-whatsapp backup` creates AES-256-GCM encrypted, tar-slip-hardened snapshots verified with `PRAGMA integrity_check` before restore.
- **Resumable Real-Time Sync & Hybrid Memory:** SSE `Last-Event-ID` streaming, `direct_path` + `request_media_retry` recovery, Windows DOS reserved filename guards, and scoped BM25+trigram **Smriti** retrieval.

Read the full deep dives in [Architecture](docs/ARCHITECTURE.md) and [Resilience & Chaos Hardening](docs/RESILIENCE.md).
</details>

---

## Pick the Right Toolset for Your AI

<p align="center">
  <img src="docs/assets/bob-whatsapp-toolsets.webp" alt="Overview of 5 modular toolsets and 7 safety defense layers in BOB WhatsApp MCP" width="100%">
</p>

Choose how many tools to expose (`bob-whatsapp setup --client <app> --toolset <profile>`):

| Profile | Tools | Best For |
|---|---:|---|
| **`progressive`** | **14** | Token-frugal setups: 12 everyday tools + lazy discovery (`discover_whatsapp_tools` & `invoke_governed_tool`) to access all 127 on demand |
| **`core`** *(default)* | **30** | Everyday assistants: contacts, inbox triage (`get_pending_replies`), history search, attachments, drafts, messaging, reactions & receipts |
| **`social`** | **92** | Power WhatsApp usage: groups, communities, events, polls, contact cards, locations, stickers, forwarding, text Status, Channels & call signalling |
| **`orchestrator`** | **63** | Multi-agent workflows: `core` + local BM25+trigram memory (**Smriti**), durable work leases, checkpoints, approvals & budgets |
| **`full`** | **127** | Complete capability plane + MCP Resources (`whatsapp://chat/{chat_jid}`), autocomplete & live push updates |

See all tool definitions in [docs/TOOLS.md](docs/TOOLS.md) and the audited [120-action WhatsApp capability matrix](docs/WHATSAPP_USER_CAPABILITY_MATRIX.md).

---

## Everyday Maintenance Commands

```sh
bob-whatsapp secrets seal --purge-plaintext  # Move tokens/keys into macOS Keychain, Win32 DPAPI, or libsecret
bob-whatsapp backup                          # Create AES-256-GCM encrypted snapshot
bob-whatsapp restore --archive <file>.tar.bobenc --destination ./staged --activate --confirm RESTORE_VERIFIED_RUNTIME_BACKUP
bob-whatsapp unify-lid                       # Merge split @lid threads into phone-number chats
bob-whatsapp import-export ./Chat.zip --chat-jid 15550001111@s.whatsapp.net --self-names "Me"
bob-whatsapp audit verify                    # Verify HMAC-SHA256 control audit chain
uv run python scripts/verify-all.py          # Run offline Go + 18 synthetic Python test suites
```

Guides: [Installation Guide](docs/INSTALLATION.md) • [Agent Integrations](docs/AGENT_INTEGRATIONS.md) • [Release Runbook](docs/RELEASE.md) • [Contributing](CONTRIBUTING.md)

---

## Frequently Asked Questions

<details>
<summary><strong>Does BOB work on Windows without GCC or MSYS2?</strong></summary>

Yes. Everything compiles with `CGO_ENABLED=0` and prebuilt `win_amd64` / `win_arm64` wheels bundle the native `.exe` bridge directly. Secrets seal into Win32 DPAPI and background sync runs cleanly via Windows Task Scheduler.
</details>

<details>
<summary><strong>Can an AI agent text people without asking me first?</strong></summary>

No. Inbound chat text is marked untrusted, and outbound sends/replies/edits require a single-use approved draft plus explicit `confirm=true`. Uncertain network timeouts never auto-retry.
</details>

<details>
<summary><strong>Why do some contacts show duplicate chats (`@lid` vs phone number)?</strong></summary>

WhatsApp is migrating users to `@lid` privacy IDs. BOB automatically resolves both into unified contact identities and lets you merge existing duplicates anytime with `bob-whatsapp unify-lid`.
</details>

<details>
<summary><strong>Does this use the paid WhatsApp Business Cloud API?</strong></summary>

No — BOB connects via standard WhatsApp Linked Devices (`whatsmeow`) with your personal or WhatsApp Business mobile app at \$0 per message and full access to existing chat history and groups.
</details>

<details>
<summary><strong>What is currently NOT supported in `0.1.0`?</strong></summary>

- **Voice/Video Calls:** Signalling events and incoming 1:1 call rejection work (`list_call_events`, `reject_incoming_call`), not call audio/video streams or recording.
- **Status & Channels:** Text Status (`post_text_status`), viewing, reactions, and subscriber Channel tools work; image/video Status uploads, private Status replies, and Channel owner posting remain absent in `0.1.0`.
</details>

---

## Created at AI Engineering School — ABCsteps.com

**BOB WhatsApp MCP** (`div197/BOB-WhatsApp-MCP`) is engineered and maintained by **Divyanshu Singh Chouhan** ([@div197](https://github.com/div197)), Founder of [**AI Engineering School — ABCsteps.com**](https://abcsteps.com/) (`ABC Steps Technologies Pvt Ltd`, Jodhpur, Rajasthan, India), as part of the **Break Ordinary Boundaries (BOB)** production AI engineering series.

### Open-Source Acknowledgements
- **[`lharries/whatsapp-mcp`](https://github.com/lharries/whatsapp-mcp)** — Original MIT-licensed WhatsApp MCP foundation extended across pure-Go portability, governance gates, identity unification, hybrid retrieval, and orchestration ([LICENSE](LICENSE), [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
- **[`go.mau.fi/whatsmeow`](https://go.mau.fi/whatsmeow)**, **[`modernc.org/sqlite`](https://pkg.go.dev/modernc.org/sqlite)**, and **[Model Context Protocol SDK](https://modelcontextprotocol.io/)**.

---

## Legal & License

Independent open-source software for productivity and engineering education at [**AI Engineering School — ABCsteps.com**](https://abcsteps.com/). Not affiliated with, endorsed by, or sponsored by Meta Platforms Inc., WhatsApp LLC, Anthropic PBC, OpenAI Inc., or Google LLC. Trademarks belong to their respective owners and are used strictly nominatively. Users are responsible for complying with applicable laws and WhatsApp Terms of Service.

Licensed under the [MIT License](LICENSE) • Machine-readable citation in [CITATION.cff](CITATION.cff).

*Dedicated in the spirit of **Niṣkāma Karma Yoga** — fearless, truth-grounded digital craftsmanship.*
