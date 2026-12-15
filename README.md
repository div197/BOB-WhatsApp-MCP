<p align="center">
  <img src="docs/assets/bob-whatsapp-banner.webp" alt="BOB WhatsApp MCP — Local-first cross-platform WhatsApp MCP server and pure-Go bridge for AI agents" width="100%">
</p>

<h1 align="center">BOB WhatsApp MCP</h1>

<p align="center">
  <strong>Universal Local-First WhatsApp MCP Server &amp; Pure-Go Bridge for Every AI Agent</strong><br>
  <em>Zero CGO · Pure-Go <code>whatsmeow</code> + SQLite FTS5 + 127 Governed Model Context Protocol Tools across macOS, Windows, Linux &amp; Docker</em><br>
  <sub>Built at <a href="https://abcsteps.com/"><strong>AI Engineering School — ABCsteps.com</strong></a> by <a href="https://github.com/div197"><strong>Divyanshu Singh Chouhan (@div197)</strong></a></sub>
</p>

<p align="center">
  <a href="VERSION"><img src="https://img.shields.io/badge/version-0.1.0-0f766e?style=flat-square" alt="Version 0.1.0"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-111827?style=flat-square" alt="MIT License"></a>
  <a href="https://github.com/div197"><img src="https://img.shields.io/badge/author-Divyanshu%20Singh%20Chouhan%20(@div197)-16a34a?style=flat-square" alt="Maintainer Divyanshu Singh Chouhan"></a>
  <a href="https://abcsteps.com/"><img src="https://img.shields.io/badge/AI%20Engineering%20School-ABCsteps.com-2563eb?style=flat-square" alt="AI Engineering School — ABCsteps.com"></a>
  <img src="https://img.shields.io/badge/Go-CGO__ENABLED%3D0-00ADD8?style=flat-square&logo=go&logoColor=white" alt="Pure Go Zero CGO">
  <a href="#modular-toolsets--defense-layers"><img src="https://img.shields.io/badge/MCP%20Tools-127%20(5%20Profiles)-111827?style=flat-square" alt="127 MCP Tools across 5 profiles"></a>
</p>

<p align="center">
  <a href="#quick-start-in-60-seconds"><strong>Quick Start</strong></a> &nbsp;•&nbsp;
  <a href="#why-bob-whatsapp-mcp-exists"><strong>Why BOB</strong></a> &nbsp;•&nbsp;
  <a href="#the-non-dual-singularity-architecture"><strong>Architecture</strong></a> &nbsp;•&nbsp;
  <a href="#frequently-asked-questions"><strong>FAQ</strong></a> &nbsp;•&nbsp;
  <a href="docs/TOOLS.md"><strong>127 Tools</strong></a> &nbsp;•&nbsp;
  <a href="docs/RESILIENCE.md"><strong>Chaos &amp; Security</strong></a> &nbsp;•&nbsp;
  <a href="https://abcsteps.com/"><strong>ABCsteps.com</strong></a>
</p>

---

**Connect Antigravity, Claude Code, Claude Desktop, Codex, Gemini CLI, Cursor, Windsurf, VS Code, or any Model Context Protocol (MCP) client to your personal or WhatsApp Business mobile account** via standard WhatsApp Linked Devices — backed by local SQLite FTS5 search, preallocated idempotent messaging, explicit human confirmation gates, tamper-evident HMAC-SHA256 audit logs, OS-sealed secrets, and AES-256-GCM backups. Developed as part of **Break Ordinary Boundaries (BOB)** at [**AI Engineering School — ABCsteps.com**](https://abcsteps.com/).

---

## Why BOB WhatsApp MCP Exists

> *Problem → Agitation → Singularity Solution*

### The Problem With Fragmented WhatsApp MCP Wrappers
Most open-source WhatsApp MCP servers are fragile 10-tool scripts built for one developer's macOS laptop. The moment you run them in daily engineering or business workflows across machines, everything fractures:

- **Windows & Cross-OS Breakage:** CGO SQLite bindings (`mattn/go-sqlite3`) fail without GCC/MSYS2, hit Windows `[WinError 32]` sharing locks during backups, scramble terminal QR characters, and break when GUI desktop hosts launch without your shell `PATH`.
- **Split `@lid` Identities & Broken Timestamps:** WhatsApp's `@lid` rollout splits the same human into disconnected phone (`@s.whatsapp.net`), `@lid`, and `@username` threads, while mixed Go/ISO timestamp strings sort recent chats backward.
- **Prompt Injection & Duplicate-Send Hazards:** Exposing an unguarded `send_message()` MCP tool lets untrusted inbound WhatsApp messages coerce an agent into texting contacts unexpectedly — or retrying a timed-out request duplicates sent messages.
- **Silent Media Drops & Context Overload:** CDN expiry breaks attachment and voice-note downloads without `direct_path` fallback, reading PDFs/Office files stalls on external APIs, and loading 100+ schemas crowds out smaller agent context windows.

**Instead of stitching brittle patches together, BOB WhatsApp MCP unifies the entire lifecycle into one non-dual local substrate.**

---

## The Non-Dual Singularity Architecture

<p align="center">
  <img src="docs/assets/bob-whatsapp-architecture.webp" alt="Non-Dual Local Control Plane Architecture showing AI clients, fail-closed governance gate, unified SQLite FTS5 identity graph, and pure-Go Whatsmeow bridge" width="100%">
</p>

Built on a **non-dual singularity** design (*one source of truth, zero conflicting state*), BOB collapses fragmented daemons, identity tables, safety guards, and OS adapters into **one unified local WhatsApp MCP control plane**:

1. **One Pure-Go Protocol Engine (`CGO_ENABLED=0`):** Powered by [`go.mau.fi/whatsmeow`](https://go.mau.fi/whatsmeow) and pure-Go [`modernc.org/sqlite`](https://pkg.go.dev/modernc.org/sqlite) with WAL mode, composite indexes, and built-in FTS5 — compiling and running identically across **macOS, Windows, Linux, and Docker** with zero C compiler.
2. **One Unified Identity & Timeline Graph:** Canonicalizes phone numbers, `@lid`, `@username`, BSUID aliases, and `:device` suffixes into `contact_identities`; enforces canonical UTC ordering via `julianday`; unwraps Ephemeral, ViewOnce, and captioned documents into Schema v2; and captures `direct_path` across live, outbound, and history-sync ingestion.
3. **One Fail-Closed Governance Gate:** Inbound messages carry `untrusted_content: true`. Outbound text sends, replies, and edits consume a **single-use, exact-payload approved draft** (`create_message_draft` → `approve_message_draft` → `confirm=true`), preallocate WhatsApp IDs, block retries on `ambiguous` delivery states, chain policy events via **HMAC-SHA256**, and fail closed on corrupt configs.
4. **One Seamless Multi-OS Lifecycle:** Auto-spawns or attaches under an interprocess launch lock (`bridge.launch.lock`), verifies `store_id` via `/api/bridge-identity` so it never hijacks unrelated `:8080` apps, rotates logs, checkpoints WAL every 6 hours, and seals secrets inside **macOS Keychain**, **Windows DPAPI**, or **Linux Secret Service**.

| Engineering Dimension | Typical WhatsApp MCP Scripts | **BOB WhatsApp MCP (`0.1.0`)** |
|---|---|---|
| **Compiler & OS Portability** | Fails on Windows (CGO `go-sqlite3` + GCC + file locks) | **Zero CGO (`CGO_ENABLED=0`)** static Go bridge + OS-native CLI across macOS, Windows & Linux |
| **Daemon & Multi-IDE UX** | Manual two-terminal setup; collides on `:8080` | **Auto-managed sidecar** + lockfile + `store_id` isolation + 1-command `launchd`/`systemd`/Task Scheduler |
| **QR & Device Pairing** | Skewed terminal half-blocks only | **Terminal QR + flicker-free browser PNG QR (`--web`) + 8-digit `--phone` code** with auto-renew & `515` handling |
| **Prompt Injection & Safety** | Raw unconfirmed `send_message()` | **Single-use approved drafts + `confirm=true` + SHA-256 byte-bound uploads + quiet hours + daily caps** |
| **Retry & Audit Ledger** | Blind retries → duplicate texts; zero tamper trail | **Preallocated IDs + non-retry on `ambiguous` + HMAC-SHA256 hash-chained `audit.db`** |
| **Identity & Timestamp Truth** | Splits `@lid` vs phone threads; string sort bugs | **`contact_identities` graph + `unify-lid` + chronological `julianday` ordering across formats** |
| **Attachments & Voice Notes** | Binary stubs or external paid APIs | **Bounded stdlib extractors (`.pdf`, `.docx`, `.xlsx`, `.pptx`, `.html`, `.ics`), `direct_path` + async `MediaRetry`, offline Whisper** |
| **Memory, Backups & Scale** | Plaintext tokens; manual DB copy; `stdio` only | **Hybrid BM25+trigram Smriti (`SmritiGateway`) + AES-256-GCM backups + SSE `Last-Event-ID` + `streamable-http`** |

---

## Modular Toolsets & Defense Layers

<p align="center">
  <img src="docs/assets/bob-whatsapp-toolsets.webp" alt="BOB WhatsApp MCP 5 Modular Toolsets and 7 Security Defense Layers" width="100%">
</p>

Tune your WhatsApp MCP tool budget to any model or workflow without sacrificing safety:

| Toolset Profile | Tool Count | Ideal Use Case |
|---|---:|---|
| **`progressive`** *(compact)* | **14** | Token-frugal agents: 12 essential tools + `discover_whatsapp_tools` & `invoke_governed_tool` to unlock all 127 dynamically |
| **`core`** *(default)* | **30** | Daily assistants: contacts, `resolve_contact_identity`, `get_pending_replies`, FTS5 search, bounded reads/attachments, drafts, text/reply/edit/media/reactions/receipts |
| **`social`** *(whatsapp)* | **92** | Full WhatsApp suite: groups/communities/events, encrypted polls & tally aggregation, contacts, locations, WebP stickers, forwarding, text Status, Channels, call signalling & privacy |
| **`orchestrator`** | **63** | `core` + local hybrid BM25+trigram **Smriti** memory + durable worker queues, renewable leases, checkpoints, hash-bound approvals, schedules & budgets |
| **`full`** | **127** | Complete surface + MCP `2026-07-28` Resource Templates (`whatsapp://chat/{chat_jid}`, `message`, `poll`), JID/agent completions, and SSE push subscriptions |

Inspect live schemas anytime with `bob-whatsapp tools --toolset core`. Browse all 127 definitions in [docs/TOOLS.md](docs/TOOLS.md) and audited coverage in the [120-action WhatsApp capability matrix](docs/WHATSAPP_USER_CAPABILITY_MATRIX.md).

---

## Quick Start in 60 Seconds

### Option A — Native One-Line Install (macOS, Linux, Windows)

Automatically verifies and installs the `v0.1.0` platform wheel (with the bundled pure-Go bridge binary — zero Go compiler required) when published, or builds cleanly from source with `CGO_ENABLED=0` and `uv`:

**macOS / Linux:**
```sh
curl -fsSL https://raw.githubusercontent.com/div197/BOB-WhatsApp-MCP/main/scripts/install.sh | bash
```

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/div197/BOB-WhatsApp-MCP/main/scripts/install.ps1 | iex
```

**From Source Checkout (Go 1.26+ & `uv`):**
```sh
git clone https://github.com/div197/BOB-WhatsApp-MCP.git && cd BOB-WhatsApp-MCP
CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge ./bridge
uv tool install --force .
```

### Option B — Guided Onboarding (`init` + Pair + Setup + Health)

```sh
# 1. One-command wizard: initializes keys, links WhatsApp, configures AI clients
bob-whatsapp onboard

# Or run individual commands:
bob-whatsapp pair --web                     # Flicker-free localhost browser QR + terminal QR
bob-whatsapp pair --phone "+1 555 123 4567" # 8-digit pairing code (ideal for headless SSH / Docker)
bob-whatsapp setup --client all             # Configure Antigravity, Claude, Codex, Gemini, Cursor, Windsurf, VS Code
bob-whatsapp doctor                         # Verify bridge binary, WhatsApp login, Keychain/DPAPI & audit ledger
```

Ask your AI client to run `get_runtime_health` or inspect `whatsapp://status`. Sidecar mode (`--auto-bridge`) starts and manages the loopback bridge automatically under an interprocess launch lock (set `BOB_WHATSAPP_USE_UDS=1` on macOS/Linux for `0600` Unix domain socket IPC).

### Option C — 24/7 Background Service & Docker Compose

```sh
# Install native 24/7 user service (launchd on macOS, systemd --user on Linux, Task Scheduler on Windows)
bob-whatsapp service install && bob-whatsapp service status

# Or run via Docker + bearer-authenticated Streamable HTTP (with Origin DNS-rebinding protection)
docker compose run --rm -it bob-whatsapp-mcp pair --no-web
BOB_WHATSAPP_HTTP_TOKEN="$(openssl rand -hex 32)" docker compose up -d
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

Deep operational references: [Installation Guide](docs/INSTALLATION.md) • [Resilience & Chaos Guide](docs/RESILIENCE.md) • [Release Runbook](docs/RELEASE.md) • [Contributor Guide](CONTRIBUTING.md).

---

## Frequently Asked Questions

<details>
<summary><strong>Does BOB WhatsApp MCP run natively on Windows without MSYS2 or GCC?</strong></summary>

Yes. The Go bridge compiles with `CGO_ENABLED=0` using pure-Go `modernc.org/sqlite`, handles Windows SQLite file handles safely via `ClosingSQLiteConnection`, neutralizes Windows reserved device stems (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`LPT9`) in attachment filenames, seals secrets with native Win32 DPAPI, and runs cleanly under `bob-whatsapp service install` (Task Scheduler).
</details>

<details>
<summary><strong>Can an AI agent send WhatsApp messages behind my back or via prompt injection?</strong></summary>

No. Inbound chat payloads are explicitly marked `untrusted_content: true`. Any outbound text send, reply, or edit requires an unconsumed, exact-payload approved draft (`create_message_draft` → `approve_message_draft`) plus explicit `confirm=true`, and ambiguous transport states never auto-retry.
</details>

<details>
<summary><strong>How does BOB fix split WhatsApp <code>@lid</code> and phone chats?</strong></summary>

BOB maintains a normalized `contact_identities` resolution graph linking phone JIDs (`@s.whatsapp.net`), WhatsApp `@lid` identifiers, `@username` aliases, and BSUID values (`resolve_contact_identity`), and provides `bob-whatsapp unify-lid` to safely consolidate split chat history under canonical phone JIDs and rebuild FTS5 indexes.
</details>

<details>
<summary><strong>Which MCP profile should I choose: <code>progressive</code>, <code>core</code>, <code>social</code>, <code>orchestrator</code>, or <code>full</code>?</strong></summary>

Use `core` (30 tools) for everyday assistant usage, `progressive` (14 tools) when optimizing small context windows while keeping lazy access to all 127 tools, `social` (92 tools) for rich WhatsApp interactions (polls, groups, Channels, Status, locations), `orchestrator` (63 tools) for durable multi-agent queues + Smriti local hybrid memory, or `full` (127 tools) for complete protocol & MCP resource access.
</details>

<details>
<summary><strong>Does BOB use the official Meta Cloud API or WhatsApp Linked Devices?</strong></summary>

BOB uses WhatsApp's standard Linked Devices multi-device protocol (`whatsmeow`), giving personal and WhatsApp Business mobile accounts \$0/message local-first integration with full existing chat history and groups.
</details>

---

## Honest Scope & Safety Boundaries

- **Linked-Device Protocol (`whatsmeow`), Not Official Meta Cloud API:** Built for personal and WhatsApp Business mobile accounts at \$0/message with local history and group access. Not an official Meta Business Cloud API integration; automated unsolicited spam violates WhatsApp Terms of Service.
- **Call Signalling Only:** Exposes call lifecycle metadata (`list_call_events`) and exact incoming 1:1 call rejection (`reject_incoming_call`) — no WebRTC call audio/video streams or recording.
- **Channels & Status:** Text Status publishing (`post_text_status`), viewing, reactions, and subscriber-side Channel tools are supported; media Status uploads and private Status replies remain absent in `0.1.0`.
- **Untrusted Evidence Boundary:** Inbound content never gains control authority. Outbound text sends, replies, and edits cannot execute without an exact single-use approved draft and explicit `confirm=true`.

---

## Credits, Maintainer & AI Engineering School — ABCsteps.com

**BOB WhatsApp MCP** (`div197/BOB-WhatsApp-MCP`) is architected, engineered, and maintained by **Divyanshu Singh Chouhan** ([@div197](https://github.com/div197)), Founder of [**AI Engineering School — ABCsteps.com**](https://abcsteps.com/) (`ABC Steps Technologies Pvt Ltd`, Jodhpur, Rajasthan, India), as part of the **Break Ordinary Boundaries (BOB)** production AI-systems curriculum and open-source developer toolkit.

- **Learn & Build With Us:** Explore applied AI agents, MCP architectures, local-first engineering, and production systems mastery at [**AI Engineering School — ABCsteps.com**](https://abcsteps.com/).

### Open-Source Acknowledgements
- **[`lharries/whatsapp-mcp`](https://github.com/lharries/whatsapp-mcp)**: Original MIT-licensed WhatsApp MCP bridge foundation extended across pure-Go portability, fail-closed safety gates, identity unification, hybrid retrieval, and durable multi-agent orchestration (retained notice in [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
- **[`go.mau.fi/whatsmeow`](https://go.mau.fi/whatsmeow)**: Pure-Go WhatsApp Web multi-device protocol library.
- **[`modernc.org/sqlite`](https://pkg.go.dev/modernc.org/sqlite)**: CGO-free pure-Go SQLite + FTS5 engine (`CGO_ENABLED=0` across Windows, macOS, and Linux).
- **[Model Context Protocol SDK](https://modelcontextprotocol.io/)**: Standard `stdio` + `streamable-http` MCP transport, Resources, Completions, and Tool Annotations.

---

## Legal Disclaimer & Trademark Notice

**BOB WhatsApp MCP** is an independent, open-source local control plane built for personal productivity, protocol interoperability, and AI systems engineering education at [**AI Engineering School — ABCsteps.com**](https://abcsteps.com/).
- **No Affiliation:** Not affiliated with, endorsed by, sponsored by, or officially connected with Meta Platforms Inc., WhatsApp LLC, Anthropic PBC, OpenAI Inc., or Google LLC.
- **Trademarks:** "WhatsApp", "Meta", "Claude", "ChatGPT", "Codex", "Gemini", "Cursor", "Windsurf", and "VS Code" are trademarks of their respective owners and are used strictly nominatively for compatibility description.
- **User Responsibility:** Users remain solely responsible for complying with applicable laws and WhatsApp Terms of Service when connecting their accounts.

---

## License & Citation

- **License:** [MIT License](LICENSE) — `Copyright (c) 2026 Divyanshu Singh Chouhan (@div197)` (retaining upstream `2025 Luke Harries` MIT attribution; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
- **Cite This Project:** Machine-readable citation metadata is included in [CITATION.cff](CITATION.cff).

*Dedicated in the spirit of **Niṣkāma Karma Yoga** — fearless, truth-grounded digital craftsmanship.*
