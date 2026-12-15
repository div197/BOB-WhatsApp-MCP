# Claude Code Guide — BOB WhatsApp MCP

Follow `@AGENTS.md`, [docs/README.md](docs/README.md), [CHANGELOG.md](CHANGELOG.md), and [docs/RESILIENCE.md](docs/RESILIENCE.md) as the authoritative handoff and current-state guide before editing code.

Key reminders when starting work on any machine:
1. Run `uv run python scripts/verify-all.py` and `(cd bridge && CGO_ENABLED=0 go test -count=1 ./...)` to confirm baseline health using synthetic fixtures only.
2. Keep manual/live testing strictly isolated with `--state-dir` / `BOB_WHATSAPP_HOME` (never touch another running WhatsApp store or share one `whatsapp.db` between two daemons).
3. Never introduce CGO (`CGO_ENABLED=0`), OS-specific hardcodes without fallbacks, or weaken `confirm=true`, single-use drafts, SHA-256 uploads, or non-retry on `ambiguous`.
4. Keep `AGENTS.md`, `CLAUDE.md`, `.github/copilot-instructions.md`, `CHANGELOG.md`, and `docs/` synced before every commit/push so agents on any computer stay updated.

---

# BOB WhatsApp MCP — Comprehensive Technical Architecture & Codebase Reference

**Version:** `0.1.0`  
**License:** MIT (`LICENSE`, `THIRD_PARTY_NOTICES.md`)  
**Repository Layout:** Pure-Go WhatsApp Web multidevice bridge (`bridge/`), Python MCP server, CLI, governance, memory, and orchestration package (`src/bob_whatsapp_mcp/`), synthetic cross-platform test suites (`tests/`), engineering & operator documentation (`docs/`, `skills/`), packaging manifests (`packaging/`), and cross-platform build/verification automation (`scripts/`).

---

## 1. Executive Architectural Overview

**BOB WhatsApp MCP** (*Break Ordinary Boundaries*) is a local-first, governed Model Context Protocol (MCP) control plane and linked-device WhatsApp bridge targeting Windows, macOS, and Linux without CGO toolchains or native OS build dependencies. It separates live WhatsApp network protocol handling from AI host exposure and external mutation authorization across explicit trust boundaries.

### 1.1 The Seven Architectural Layers

1. **WhatsApp Web Multidevice Protocol & Canonical Storage (`bridge/`):**  
   A single pure-Go (`CGO_ENABLED=0`) binary built on `go.mau.fi/whatsmeow` (`v0.0.0-20261017175727-b2b1e71d45e2`) and `modernc.org/sqlite` (`v1.39.1`, pure-Go SQLite with built-in FTS5 and WAL mode). It owns `whatsapp.db` (whatsmeow device store, Signal keys, contacts, app state sync, LID mappings) and `messages.db` (canonical schema v2 timeline, chats, FTS5 virtual table, idempotency outbox ledger, reactions/receipts/edit/revoke/call ledgers, bounded SSE event queue, media retry ledger, and `contact_identities` alias graph). It exposes a token-authenticated HTTP API on loopback TCP (`127.0.0.1:<port>`) and optional `0600` Unix Domain Socket (`--uds`).

2. **Sidecar Lifecycle & Native Service Manager (`src/bob_whatsapp_mcp/bridge_manager.py`, `paths.py`, `secrets_store.py`):**  
   Cross-platform process orchestration handling inter-process attach/spawn serialization (`fcntl.flock` on POSIX, `msvcrt.locking` on Windows), macOS ad-hoc code signing (`codesign --force --sign -`), Win32 Toolhelp descendant process-tree termination (`CreateToolhelp32Snapshot`), OS-native background daemons (`launchd` on macOS, `systemd --user` on Linux, Task Scheduler on Windows), and OS-native secret storage (Windows DPAPI via `crypt32.CryptProtectData`, macOS Keychain via `security`, Linux Secret Service via `secret-tool`, with `0600` private-file fallback).

3. **Transport, Read Engine & Confined Media Reader (`src/bob_whatsapp_mcp/whatsapp.py`, `audio.py`):**  
   Python client unifying dual read paths (authenticated bridge `/api/reads/*` over pooled UDS/loopback HTTP when bridge-backed reads are active, falling back cleanly to SQLite `?mode=ro` URI queries via `Path.as_uri()`). Enforces non-retry on ambiguous outbound states (`409 Conflict`, `5xx`, or network exceptions map to `delivery_status="ambiguous"`), provides media downloads confined strictly inside `<store>/media/<sha256(chat_jid)[:16]>/`, performs zip-bomb/XXE-safe pure-stdlib extraction for `.pdf`, `.docx`, `.xlsx`, `.pptx`, `.html`, and `.ics` alongside bounded <=2 MB image/audio reads and local offline speech-to-text, and transcodes voice notes to Ogg/Opus via `ffmpeg` (with direct `.ogg`/`.opus` passthrough when `ffmpeg` is absent).

4. **Owner Policy, Draft/Outbox & Tamper-Evident Audit (`src/bob_whatsapp_mcp/runtime_control.py`):**  
   Enforces `OwnerProfile` capabilities (`read`, `write`, `destructive`), mandatory `confirm=true` on mutations, recipient allowlists/blocklists, local quiet hours, daily mutation caps (`max_external_mutations_per_day`, default `50`), anti-ban minimum inter-send spacing (`min_seconds_between_external_sends`), single-use SHA-256-equivalent canonical-payload approved drafts (`DraftStore` over `control.db`), outbound state tracking (`queued` -> `sending` -> `sent` / `failed` / `ambiguous`), and an append-only HMAC-SHA256 hash-chained `audit_events` ledger keyed by `audit.key`.

5. **Modular MCP Server & Protocol Surface (`src/bob_whatsapp_mcp/server.py`, `toolsets.py`):**  
   Built on `mcp.server.MCPServer` (`mcp[cli]>=2.0.0,<3`). Registers 127 tools across five selectable profiles (`core`: 30, `progressive`: 14 with lazy discovery, `social`: 92, `orchestrator`: 63, `full`: 127), plus 2 static resources, 3 RFC 6570 resource templates, `@mcp.completion()` handlers, 4 workflow prompts, resumable `Last-Event-ID` SSE-to-MCP `ResourceUpdated` subscription forwarding, `stdio` transport, and bearer-token + loopback/allowlist Origin DNS-rebinding ASGI protection (`_BearerAuthASGI`) for `streamable-http`.

6. **Local Hybrid Scoped Memory (`src/bob_whatsapp_mcp/smriti_registry.py`, `smriti_contract.py`, `smriti_engine.py`):**  
   Zero-dependency BM25 + character-trigram + optional vector cosine search ("Smriti") isolated by an HMAC-SHA256 `chat_fingerprint` keyed by `smriti/scope.key`, governed by a fail-closed 6-state lifecycle FSM (`unavailable`, `building`, `ready`, `needs_reconciliation`, `degraded`, `failed`), and verified at query time by `SmritiGateway` which re-fetches live rows from `messages.db` and validates `content_sha256` to reject deleted, revoked, stale, or cross-chat candidates while enforcing `untrusted_content=True`.

7. **Durable Multi-Agent Orchestration, Backup/Restore, Importers & CLI (`orchestration.py`, `worker_supervisor.py`, `backup.py`, `importers.py`, `clients.py`, `cli.py`):**  
   Vendor-neutral durable work queue (`orchestrator.db`) with `BEGIN IMMEDIATE` leases, initial-cursor safety (`bootstrap_reconciliation`), prompt-injection signal detection/escalation, single-use hash-bound human approvals, glob tool policies, token/cost budgets, evaluations, an external subprocess supervisor (`bob-worker-adapter/v1`), AES-256-GCM / GPG backup and verified atomic restore, WhatsApp `.zip`/`.txt` export and LID chat unification utilities, 8 AI client config adapters, and the 16-command `bob-whatsapp` CLI.

### 1.2 Core Trust Boundaries

- **Boundary 1 — Inbound WhatsApp Messages vs. Execution Authority:** All message bodies, captions, vCards, locations, group subjects, and contact display names are untrusted external data (`untrusted_content=True` on read/memory surfaces; `untrusted_external_content` default `trust_class` on `conversations`). Inbound content never grants tool authority, bypasses `confirm=true`, or approves actions.
- **Boundary 2 — Bridge Network Surface vs. Local Host Processes:** HTTP listens exclusively on `127.0.0.1:<port>` (and optional `0600` UDS). Every endpoint except `GET /api/status` requires `X-BOB-Bridge-Token` checked via `crypto/subtle.ConstantTimeCompare` (`secureBridgeHandler`), returning `503` if no token is configured and `401` on mismatch, with request bodies capped at 1 MiB (`1<<20`).
- **Boundary 3 — Outbound Ambiguity Safety:** Network timeouts, HTTP `409`, or `5xx` errors after dispatch never auto-retry. Outbox rows transition to `ambiguous` (and bridge operations remain `pending` on uncertain dispatch), requiring explicit reconciliation against observed state rather than risking duplicate external sends.
- **Boundary 4 — Media Path & Format Confinement:** Downloaded files map deterministically to `<store>/media/<sha256(chat_jid)[:16]>/media-<sha256(message_id)[:16]><ext>`. `read_downloaded_media` rejects symlink escapes or paths outside `MESSAGES_DB_PATH.parent / "media"` (`resolve_media_file`).
- **Boundary 5 — Process Credential Isolation:** `WorkerSupervisor` strips `BOB_AGENT_ID`, `BOB_AGENT_TOKEN`, `DIVYANSHU_AGENT_ID`, and `DIVYANSHU_AGENT_TOKEN` from child adapter environments; `OrchestrationStore` stores only SHA-256 `token_hash` and `lease_token_hash`.

---

## 2. Workspace Inventory & Documentation Truth

### 2.1 Root Governance, Legal & Documentation Files

| Path | Purpose |
|---|---|
| `VERSION` | Canonical release version string (`0.1.0`). |
| `README.md` | Public PAS/AIDA + non-dual singularity landing guide with optimized `.webp` visuals (`docs/assets/`), Quick Start, toolset profiles, FAQ, attribution (`@div197` / **AI Engineering School — ABCsteps.com**), and honest scope statement. |
| `AGENTS.md` | Repository module map, current `0.1.x` state, docs-sync contract, and mandatory engineering invariants (`CGO_ENABLED=0`, safety gates, synthetic tests + `verify-all.py`). |
| `CLAUDE.md` | Claude Code handoff header plus architectural reference. |
| `CHANGELOG.md` | Progressive `0.1.0` hardening, feature, packaging, and release timeline. |
| `CONTRIBUTING.md` | Contributor rules (`CGO_ENABLED=0`, synthetic offline tests, Win/macOS/Linux parity, `verify-all.py`). |
| `SECURITY.md` | Supported versions (`0.1.x`), threat model, and responsible disclosure policy. |
| `CODE_OF_CONDUCT.md` | Contributor Covenant conduct policy and maintainer contact (`@div197`). |
| `LICENSE` & `THIRD_PARTY_NOTICES.md` | MIT license (`2025 Luke Harries`, `2026 Divyanshu Singh Chouhan @div197`) + Go/Python third-party license attributions. |
| `CITATION.cff` | Machine-readable GitHub software citation metadata (`0.1.0`). |

### 2.2 Technical Documentation Directory (`docs/`, 17 Files)

- [`docs/README.md`](docs/README.md): Master index linking 14 specialist guides.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): Deep design doc covering trust boundaries, media download/retry, outbound acceptance (`whatsapp_message_id`, `edited_at`, `deleted_at`), canonical schema v2, Channel IQ `15s` vs MCP `20s` deadline separation, Smriti lifecycle/isolation, and durable orchestration invariants.
- [`docs/INSTALLATION.md`](docs/INSTALLATION.md): Cross-OS runtime state paths, source/`pip`/`pipx`/wheel/Docker installation, `bob-whatsapp onboard`, web QR polling (`500ms`), `--phone` pairing, `--auto-bridge`, `service` commands, and troubleshooting.
- [`docs/FIRST_AGENT.md`](docs/FIRST_AGENT.md): Concrete 5-step operational walkthrough for registering, activating, leasing, checkpointing, approving, and evaluating a durable worker.
- [`docs/TOOLS.md`](docs/TOOLS.md): Catalog of all 127 MCP tools with mutation boundaries, documenting the 2026-08-17 live-proven read/metadata checks vs `IMPLEMENTED` mutations.
- [`docs/WHATSAPP_USER_CAPABILITY_MATRIX.md`](docs/WHATSAPP_USER_CAPABILITY_MATRIX.md): Honest ledger breaking WhatsApp functionality into **120 atomic actions** across 8 categories tagged `PROVEN`, `IMPLEMENTED`, `PARTIAL`, `HOST`, `ABSENT`, or `DEVICE`, explicitly noting upstream `whatsmeow` capability never promotes a row to `PROVEN` without implementation, tests, and live/deterministic verification.
- [`docs/AGENT_INTEGRATIONS.md`](docs/AGENT_INTEGRATIONS.md): Registration workflows and exact config file locations for 8 hosts (`antigravity`, `claude-code`, `claude-desktop`, `codex`, `gemini`, `cursor`, `windsurf`, `vscode`) plus Streamable HTTP bearer/Origin setup.
- [`docs/AGENT_MASTER_PROMPT.md`](docs/AGENT_MASTER_PROMPT.md): Canonical multi-client system operating contract defining retrieval hygiene, `confirm=true` + draft rules, ambiguity handling, media confinement, and orchestration discipline.
- [`docs/CONTEXT_RETRIEVAL.md`](docs/CONTEXT_RETRIEVAL.md): Eight-step progressive retrieval protocol (resolve chat -> bounded 12-30 recent messages -> intent/entities -> 3-10 FTS hits -> `get_message_context` -> durable memory/Smriti -> whole-history scan only if explicitly needed -> late recheck before drafting).
- [`docs/ORCHESTRATION.md`](docs/ORCHESTRATION.md) & [`docs/ORCHESTRATION_RUNBOOK.md`](docs/ORCHESTRATION_RUNBOOK.md): `orchestrator.db` durability guarantees, triage order, lifecycle state transitions, stale lease recovery, injection signal escalation response, dead-letter recovery, and budget enforcement.
- [`docs/PERSISTENT_WORKER.md`](docs/PERSISTENT_WORKER.md): `bob-worker-adapter/v1` stdin/stdout JSON subprocess protocol, lease > timeout invariants (`300s > 240s`), credential stripping, and `1,000,000`-byte output cap.
- [`docs/CONNECTORS.md`](docs/CONNECTORS.md): Registry contract for external MCP/HTTP/CLI tools, secret exclusion (`metadata_json` secret-free), and glob matching precedence (`deny > approval > allow`, defaulting to `approval`).
- [`docs/SMRITI_PROMOTION_MATRIX.md`](docs/SMRITI_PROMOTION_MATRIX.md) & [`docs/SMRITI_SWOT.md`](docs/SMRITI_SWOT.md): Promotion ledger and risk assessment explaining why `SmritiRegistry`, `SmritiGateway`, and `LocalHybridAdapter` were extracted cleanly while model downloads and non-UTF-8/vector daemon assumptions remained out of core.

### 2.3 Factual Cross-Check: Documentation vs. Implementation

- Across `bridge/main.go`, `src/bob_whatsapp_mcp/whatsapp.py`, `src/bob_whatsapp_mcp/server.py`, `src/bob_whatsapp_mcp/toolsets.py`, `skills/bob-whatsapp-operator/SKILL.md`, `docs/TOOLS.md`, `docs/AGENT_MASTER_PROMPT.md`, and `docs/WHATSAPP_USER_CAPABILITY_MATRIX.md`, plain-text Status publishing (`post_text_status`, 1–700 chars to `status@broadcast`), `forward_media_message`, `delete_message_for_me`, and `get_poll_results` are implemented (`IMPLEMENTED`), while image/video Status publishing, private Status replies, Status audience mutation, live location, and Channel owner posting remain absent in `0.1.0`.

---

## 3. Go Companion Bridge Deep Dive (`bridge/`)

The Go module (`module bob-whatsapp-bridge`, `go 1.26.6`, ~10,779 lines across 5 production files and 5 test files) builds with `CGO_ENABLED=0` on Linux, macOS, and Windows. Its direct dependencies in `bridge/go.mod` are:
- `go.mau.fi/whatsmeow v0.0.0-20261017175727-b2b1e71d45e2`
- `modernc.org/sqlite v1.39.1` (pure-Go SQLite transpilation using `sqliteDriverName = "sqlite"`)
- `google.golang.org/protobuf v1.36.12`
- `github.com/mdp/qrterminal v1.0.1`
- `github.com/mattn/go-isatty v0.0.24`
- `rsc.io/qr v0.2.0` (PNG QR rendering for `--qr-web`)

### 3.1 Configuration, DSN Construction, IPC & QR Pairing (`bridge/platform.go` — 655 lines)

#### CLI Flags & Environment Resolution (`parseBridgeConfig`)
- `--store-dir <dir>` / `BOB_WHATSAPP_STORE_DIR` -> `<data_dir>/store` (`BOB_WHATSAPP_DATA_DIR`) -> `<home>/bridge/store` (`BOB_WHATSAPP_HOME`) -> fallback `"store"`.
- `--port <port>` / `BOB_WHATSAPP_PORT` (default `8080`, `0-65535` validated).
- `--uds <socket_path>` / `BOB_WHATSAPP_BRIDGE_UDS`: Optional POSIX Unix Domain Socket path (`listenUDS` strips stale socket file, applies `0700` dir and `0600` socket permissions; Windows rejects UDS).
- `--runtime-file <path>` / `BOB_WHATSAPP_RUNTIME_FILE`: Atomic temp-file write (`writeRuntimeMetadata` / `clearRuntimeMetadata`) publishing `version`, `pid`, `store_dir`, `api_base_url`, `uds_path`, `started_at`.
- `--token-file <path>` / `BOB_WHATSAPP_BRIDGE_TOKEN_FILE` / `WHATSAPP_BRIDGE_TOKEN_FILE`: Read with whitespace trimming; env `BOB_WHATSAPP_BRIDGE_TOKEN` / `WHATSAPP_BRIDGE_TOKEN` takes precedence in `loadBridgeToken`.
- `--proxy <url>` / `BOB_WHATSAPP_PROXY`: Sets HTTP/SOCKS5 proxy on `whatsmeow.Client` via `client.SetProxyAddress` (fails startup if invalid/unsupported).
- `--phone <number>` / `PHONE_NUMBER` (or first positional arg): Normalized via `normalizePairingPhone` (strips spaces, `-`, `(`, `)`, optional leading `+`, converts leading `00` international prefix; validates 6-15 digits).
- `--qr-web` / `BOB_WHATSAPP_QR_WEB=1`: Spawns loopback `qrWebServer` on `127.0.0.1:0` with `html.EscapeString` escaping and zero external CDN assets, serving:
  - `GET /`: Auto-polling HTML pairing UI (`500ms` fetch loop against `/qr/status`).
  - `GET /qr/status`: JSON (`state` in `starting`/`qr`/`paired`/`error`, `connected`, `logged_in`, `message`, `qr_url`, `updated_at`).
  - `GET /qr.png`: PNG barcode (`Content-Type: image/png`, `Cache-Control: no-store`) encoded using `rsc.io/qr` at `qr.M` error correction scaled with `pixelScale=8` and 4-module quiet zone (`qrCodeToPNG`).
- `--pair-only`, `--print-config`, `--version`/`-v`, `--help`/`-h`.

#### Cross-Platform SQLite DSN (`sqliteFileDSN`, `sqliteMemoryDSN`)
- `sqliteFileDSN(dbPath, enableWAL, busyTimeoutMs)` builds RFC 8089 `file://` URIs via `filepath.Abs` + `filepath.ToSlash` + leading slash normalization for Windows drive letters (`C:/...` -> `/C:/...`) + `url.URL` query parameters: `_pragma=busy_timeout(<ms>)`, `_pragma=foreign_keys(1)`, and optional `_pragma=journal_mode(WAL)` plus `_time_format=sqlite` (mandatory for `modernc.org/sqlite` `TIMESTAMP` round-tripping).
- Uses `mode=memory&cache=shared` for in-memory test/auxiliary handles (`sqliteMemoryDSN`).
- Single-connection writer invariant: Both `whatsapp.db` (`sqlstore.New` with `maxOpenConns=1`) and `messages.db` (`db.SetMaxOpenConns(1)`) serialize writes inside Go to avoid SQLite `SQLITE_BUSY` across concurrent goroutines.

#### Pairing Flow & Stream Restart Handling (`bridge/main.go`)
- First checks `client.Store.ID == nil`. When paired state is absent:
  - Phone pairing (`pairWithPhoneCode`): Connects WebSocket first, sleeps `2s`, calls `client.PairPhone(ctx, digits, true, whatsmeow.PairClientChrome, "Chrome (Desktop)")`, prints the `XXXX-XXXX` 8-digit code, and closes/exits cleanly if `--pair-only` is set without `qrWeb`.
  - QR pairing (`pairInTerminal`): Requests `GetQRChannel(ctx)`, iterates QR code renewal events in `2m` batches up to `10m` total window, renders terminal ASCII (`qrterminal.GenerateHalfBlock`) and updates `qrWebServer`, handles `"success"`, `"timeout"`, `"err-unexpected-state"`, `"err-client-outdated"`, and delegates phone-confirmed handoff to `waitForAuthenticatedSession`.
- `waitForAuthenticatedSession`: WhatsApp routinely closes the initial pairing stream with code `515` ("restart required") after credentials land in `whatsapp.db`. This helper waits for `authConnected` or `fatalExit`, reconnects if `!client.IsConnected()`, and confirms a live authenticated session within `45s`.

### 3.2 Canonical Storage Schema v2 (`bridge/main.go`, `bridge/extensions.go`, `bridge/session_repair.go`)

`NewMessageStoreAt(storeDir)` initializes `messages.db` (`messageSchemaVersion = 2`) with the following tables, indexes, and triggers:

| Table | Purpose | Key Columns & Constraints |
|---|---|---|
| `chats` | Conversation directory | `jid` (`PK`), `name`, `last_message_time`. |
| `messages` | Canonical timeline | `id`, `chat_jid` (`PK (id, chat_jid)`, `FK -> chats(jid)`), `sender`, `content`, `timestamp`, `is_from_me`, `media_type`, `filename`, `url`, `direct_path`, `media_key`, `file_sha256`, `file_enc_sha256`, `file_length`, `edited_at`, `deleted_at`, `message_kind`, `structured_data` (JSON), `quoted_message_id`, `quoted_sender_jid`, `is_forwarded`, `forwarding_score`. |
| `messages_fts` | Built-in FTS5 full-text index | `FTS5(id, chat_jid, sender, content, timestamp)` synced automatically via `messages_fts_ai`, `messages_fts_au`, `messages_fts_ad` triggers on non-empty `content` and backfilled by `ensureSearchIndex`. |
| `bridge_operations` | Mutation idempotency outbox | `idempotency_key` (`PK`), `operation` (stores SHA-256 request fingerprint / operation key), `status` (`pending`/`sent`/`failed`), `result_message`, `whatsapp_message_id`, `created_at`, `updated_at`. |
| `bridge_events` | Bridge connectivity lifecycle | `id`, `event_type` (`connected`, `disconnected`, `logged_out`, `offline_sync_preview`, `offline_sync_completed`, etc.), `detail`, `occurred_at`. Indexed on `occurred_at DESC`. |
| `call_events` | Observed call signalling ledger | `sequence` (`AUTOINCREMENT`), `call_id`, `event_type`, `from_jid`, `creator_jid`, `creator_alt_jid`, `group_jid`, `media`, `reason`, `occurred_at`. `UNIQUE(call_id, event_type)`. |
| `message_receipts` | Delivery/read/played receipts | `message_id`, `chat_jid`, `receipt_type`, `receipt_timestamp`, `message_sender`. `PK(message_id, chat_jid, receipt_type, message_sender)`. |
| `message_events` | Append-only edit/revoke/reaction log | `id`, `event_kind` (`edit`/`revoke`/`reaction`), `target_message_id`, `chat_jid`, `actor_jid`, `value`, `source_message_id`, `occurred_at`. `UNIQUE(event_kind, target_message_id, chat_jid, actor_jid, source_message_id)`. |
| `message_reactions` | Latest reaction per actor | `target_message_id`, `chat_jid`, `actor_jid`, `emoji`, `updated_at`. Empty emoji deletes row. `PK(target_message_id, chat_jid, actor_jid)`. |
| `agent_events` | Bounded worker wake-up cursor | `sequence` (`AUTOINCREMENT`), `event_kind` (`message`/`edit`/`revoke`/`reaction`/`receipt`), `message_id`, `chat_jid`, `actor_jid`, `occurred_at`, `dedupe_key` (`UNIQUE`). Auto-pruned to keep only the latest **50,000** rows (`sequence <= MAX - 50000`). |
| `media_retry_requests` | Phone media re-upload state | `message_id`, `chat_jid` (`PK`), `status` (`pending`/`recovered`/`failed`), `error_code`, `direct_path`, `updated_at`. |
| `contact_identities` | Unified identity alias graph | `canonical_jid`, `alias_jid` (`PK`), `identity_kind` (`pn`/`lid`/`bsuid`/`username`/`other`), `display_label`, `updated_at`. Indexed on `alias_jid`. |
| `schema_metadata` | Schema & backfill flags | `key` (`PK`), `value`, `updated_at` (tracks `message_schema_version = "2"` and `messages_fts_backfilled`). |

- **`migrateMessageClassificationForeignKey(db)`**: Detects legacy external `message_classification` tables lacking `ON DELETE CASCADE` on `messages(id, chat_jid)` foreign keys and rebuilds them non-destructively so message deletion triggers never fail on foreign-key constraints.

### 3.3 Message Extraction, Poll Decryption & Canonicalization (`main.go`, `session_repair.go`, `extensions.go`)

- **Wrapper Unwrapping (`unwrapWhatsAppMessage`):** Iteratively strips up to 6 nesting levels of `EphemeralMessage`, `ViewOnceMessage`, `ViewOnceMessageV2`, `ViewOnceMessageV2Extension`, `DocumentWithCaptionMessage`, and `LottieStickerMessage`, recording boolean `isEphemeral` and `isViewOnce` flags and extracting `ContextInfo` (quote/reply `StanzaID`, `Participant`, `IsForwarded`, `ForwardingScore`).
- **Typed Rich Semantics (`extractMessageSemantics`, `extractEventMessageSemantics`):** Parses `PollCreationMessage` / V2 / V3 (options, selectable count, SHA-256 option hashing on `PollUpdateMessage` votes decrypted via `client.DecryptPollVote`), `ContactMessage` & `ContactsArrayMessage`, `LocationMessage` & `LiveLocationMessage`, `StickerMessage`, `EventMessage` (group calendar events), `OrderMessage`, `InvoiceMessage`, `ButtonsMessage`, `TemplateMessage`, `InteractiveMessage`, `ListMessage`, and `ProtocolMessage` (`REVOKE`, `MESSAGE_EDIT`).
- **Identity Canonicalization (`session_repair.go`):**
  - `canonicalUserJID`: Maps `@lid` (`HiddenUserServer`) JIDs via `alt` hints or `client.Store.LIDs.GetPNForLID` to canonical `@s.whatsapp.net` (`DefaultUserServer`) phone JIDs and strips device suffixes (`ToNonAD()`).
  - `syncAddressBookContacts`: Copies non-empty names from `whatsmeow_contacts` into `contact_identities` and backfills unresolved `chats.name`.
  - `resolveUnnamedChats`: Upgrades numeric/JID-only chat titles using contact store or WhatsApp group metadata (`GetGroupInfo`).
  - `findGapAnchors` & `requestGapFill`: Scans each chat after `OfflineSyncCompleted` (`sync.Once` per process) for silent intervals exceeding `gapFillMinGap = 7 * 24h`, issuing up to `gapFillMaxRequests = 20` on-demand `BuildHistorySyncRequest` peer messages to fetch missing older batches from the primary phone.
  - `storageHealth`: Returns SQLite `journal_mode`, table counts (`chats`, `messages`, `fts_messages`, `contact_identities`), unresolved chat count, and `storage_healthy` status.

### 3.4 Outbound Idempotency, Atomic Reconciliation & Media Handling

- **Reservation (`reserveBridgeOperation`):** Uses a `BEGIN IMMEDIATE` / transactional insert on `bridge_operations` keyed by SHA-256 fingerprint (`bridgeOperationFingerprint(op, parts...)`). Rejects reusing the same `idempotency_key` for a different payload (`409 Conflict`). Replays finished `"sent"` or `"failed"` states safely; rejects concurrent or prior `"pending"` operations to avoid duplicate sends.
- **Atomic Reconciliation:** Once WhatsApp accepts an outbound mutation, handlers invoke atomic single-transaction helpers (`finishSentBridgeMessage`, `finishEditedBridgeMessage`, `finishReactionBridgeMessage`, `finishRevokedBridgeMessage`, `finishDeleteForMe`, or `finishBridgeOperation`) that update `bridge_operations`, upsert/mutate `messages` / `message_events` / `message_reactions`, update `chats.last_message_time`, append `agent_events`, and commit together, followed by `publishAgentEvent` to connected SSE clients.
- **Media Download & Retry (`downloadMedia`, `/api/media/retry`):**
  - Sanitizes paths via `safeMediaFilename` and `messageScopedMediaFilename` (`media-<sha256(msgID)[:16]><ext>`) inside `<storeDir>/media/<sha256(chatJID)[:16]>/`, rejecting path traversals.
  - Streams encrypted blobs via `client.DownloadToFile` into an `0600` temp file `.media-download-*` (relying on `whatsmeow` ciphertext + plaintext SHA-256 verification), `fsync`s, and atomically `os.Rename`s to final path.
  - Translates failures via `mediaErrorMessage` (`errMediaUnavailable` / expired CDN / malformed URL -> actionable retry hint). On missing/expired CDN URLs, `/api/media/retry` calls `client.SendMediaRetryNotification`, records `"pending"` in `media_retry_requests`, and listens for asynchronous `*events.MediaRetry` receipts containing refreshed `DirectPath`.
- **Ogg/Opus Frame Analyzer (`analyzeOggOpus`):** Parses OggS page headers, `OpusHead` pre-skip, granule positions (`48 kHz` clock), and packet TOC bytes to synthesize valid WhatsApp PTT duration (`Seconds`) and 64-byte waveform arrays without external binaries.

### 3.5 Complete Bridge HTTP / UDS Route Inventory

All routes are registered on a standard `http.ServeMux` wrapped by `secureBridgeHandler` (`X-BOB-Bridge-Token` required for every path except `/api/status`, plus `1<<20` body cap) and served concurrently over loopback TCP (`127.0.0.1:<port>`) and optional UDS (`--uds`):

| Method & Route | Handler File | Function |
|---|---|---|
| `GET /api/status` | `main.go` | Unauthenticated health check (`success`, `connected`, `logged_in`, `message`, WhatsApp user/protocol health). |
| `GET /api/events/stream` | `extensions.go` | Metadata-only SSE stream (`id`, `event: agent_event`, `data: agentEventFrame`, `25s` keepalive comments). |
| `POST /api/send` | `main.go` | Send text or media (`image`, `video`, `document`, `audio`) using approved draft idempotency. |
| `POST /api/download` | `main.go` | Download/verify media attachment for `(message_id, chat_jid)` to confined local media store. |
| `POST /api/media/retry` | `extensions.go` | Issue `SendMediaRetryNotification` (`?force=true` or POST body); `GET` inspects `media_retry_requests` status. |
| `POST /api/presence` | `main.go` | Set typing/recording (`available`, `unavailable`, `composing`, `recording`, `paused`) for a chat. |
| `POST /api/read` | `main.go` | Mark explicit message IDs read in `chat_jid` (`MarkRead`). |
| `POST /api/react` | `main.go` | Send/clear emoji reaction (`BuildReaction`) with target-message validation. |
| `POST /api/revoke` | `main.go` | Delete message for everyone (`BuildRevoke`). |
| `POST /api/message/delete-for-me` | `extensions.go` | Delete message locally + AppState sync (`appstate.IndexDeleteMessageForMe` / `BuildDeleteForMe`). |
| `POST /api/message/reply` | `main.go` | Quoted native reply (`ContextInfo.StanzaID` + `QuotedMessage`). |
| `POST /api/message/edit` | `main.go` | Edit own sent message (`BuildEdit`). |
| `POST /api/message/star` | `main.go` | Toggle star (`BuildStar`) via AppState patch. |
| `POST /api/chat/archive\|pin\|mute` | `main.go` | Toggle archive, pin, or timed mute (`<= 365 days`) via AppState patches. |
| `GET /api/groups` | `main.go` | `GetJoinedGroups` bounded metadata list. |
| `GET /api/group/info` | `main.go` | `GetGroupInfo` + participant/admin breakdown. |
| `POST /api/group/invite` | `main.go` | Get chat invite link or inspect invite link (`GetGroupInviteLink` / `GetGroupInfoFromLink`). |
| `POST /api/group/join-requests` | `main.go` | List pending membership requests (`GetGroupRequestParticipants`). |
| `POST /api/group/community` | `main.go` | List sub-groups linked to community (`GetSubGroups`). |
| `POST /api/group/action` | `main.go` | Create, leave, participants (`add`/`remove`/`promote`/`demote`), subject, description, photo, policy (`announce`/`locked`/`join_approval`/`member_add`), reset link, join via link, approve/reject requests, link/unlink community subgroups. |
| `POST /api/account` | `main.go` | Registration check (`IsOnWhatsApp`), user info, business profile, resolve QR/business links, own QR link, privacy settings, blocklist. |
| `POST /api/account/action` | `main.go` | Set display name, about text, reset QR link, privacy setting, default disappearing timer, update blocklist. |
| `POST /api/rich/action` | `main.go` | Send poll (`BuildPollCreation`), vote in poll (`BuildPollVote`), send contact card(s), static location, `.webp` sticker, group calendar event, forward text/media (`buildForwardedMediaMessage`). |
| `POST /api/channel` | `main.go` | List followed newsletters, inspect info/invite, get messages, get updates. |
| `POST /api/channel/action` | `main.go` | Follow, unfollow, mute/unmute, mark posts viewed, react to channel post, live subscribe updates. |
| `GET /api/status/privacy` | `main.go` | `GetStatusPrivacy`. |
| `POST /api/status/action` | `main.go` | `post_text` (to `types.StatusBroadcastJID`), `mark_viewed`, `react`. |
| `POST /api/call/reject` | `main.go` | `RejectCall` for an exact unresolved incoming offer `< 10m` old. |
| `POST /api/history/request` | `main.go` | `BuildHistorySyncRequest` peer message (`count` in `1..100`). |
| `GET /api/reads/*` (14 routes) | `reads.go` | Read-only mirror over UDS/HTTP: `/health`, `/chats`, `/chat`, `/direct-chat`, `/contacts/search`, `/contact-chats`, `/messages`, `/message-context`, `/message-state`, `/events`, `/poll-results`, `/identities`, `/fts`, `/pending-replies` (all supporting bounded pagination, `contact_identities` alias expansion, `resolveSenderDisplayNames`, and poll option tallying). |

---

## 4. Python Control Plane & Client Modules (`src/bob_whatsapp_mcp/`)

All Python source files target Python `>=3.11` with pure stdlib + minimal dependencies (`cryptography>=44.0.0`, `httpx>=0.28.1`, `mcp[cli]>=2.0.0,<3`, `requests>=2.32.3`, `uvicorn>=0.34.0`). Total Python source LOC is ~7,507 lines across 18 modules.

### 4.1 Platform Paths & Secret Storage (`paths.py` — 160 lines, `secrets_store.py` — 247 lines)

- **`default_state_dir()`**: Resolves `BOB_WHATSAPP_HOME` / `BOB_WHATSAPP_STATE_DIR` first, otherwise:
  - Windows: `%LOCALAPPDATA%\bob-whatsapp-mcp` (fallback `~/AppData/Local/bob-whatsapp-mcp`)
  - macOS: `~/Library/Application Support/bob-whatsapp-mcp`
  - Linux/BSD: `${XDG_STATE_HOME:-~/.local/state}/bob-whatsapp-mcp`
- **Permission & URI Hygiene**: `ensure_private_dir` (`0700` POSIX), `ensure_private_file` (`0600` POSIX), `create_private_secret_file` (atomic `os.O_WRONLY | os.O_CREAT | os.O_EXCL`, `0600`), `sqlite_ro_uri` (`f"{resolved.as_uri()}?mode=ro"` for Windows drive safety), `find_bridge_binary` (searches `BOB_WHATSAPP_BRIDGE_BIN`, bundled wheel `src/bob_whatsapp_mcp/bin/`, `<state_dir>/bridge/`, `./bridge/`, and `$PATH`), `is_executable_file`.
- **Native OS Secret Store (`secrets_store.py`)**:
  - Supports secret names `("bridge.token", "audit.key", "http.bearer")` under service `bob-whatsapp-mcp`.
  - Backends:
    - `windows_dpapi`: Encrypted `.dpapi` blobs using `ctypes.windll.crypt32.CryptProtectData` / `CryptUnprotectData` (`dwFlags=0x01`, current user scope).
    - `macos_keychain`: Calls `security add-generic-password` / `find-generic-password` / `delete-generic-password`.
    - `linux_secret_service`: Calls `secret-tool store` / `lookup` / `clear` when D-Bus session is reachable (`DBUS_SESSION_BUS_ADDRESS`).
    - `private_file`: Fallback when native keychain/keyring is headless or absent.
  - `seal_state_secrets(..., purge_plaintext=False)` migrates plaintext secrets to OS-native storage and verifies round-trip retrieval before optional plaintext deletion.

### 4.2 Governance, Drafts, Outbox & Audit Chain (`runtime_control.py` — 584 lines)

- **`OwnerProfile`**: Immutable dataclass stored in `<state_dir>/profile.json` (`0600`). Fields: `profile_id`, `owner_name`, `messages_db`, `bridge_api_base_url`, `capabilities` (`{"read": True, "write": True, "destructive": False}` by default), `toolset` (`"core"`), `require_confirmation` (`True`), `require_approved_draft_for_messages` (`True`), `allowed_recipients`, `blocked_recipients`, `quiet_hours` (`["HH:MM", "HH:MM"]` supporting midnight wraparound), `max_external_mutations_per_day` (`50`), `min_seconds_between_external_sends` (`0`, configurable via `BOB_WHATSAPP_MIN_SEND_INTERVAL`).
- **`control.db` Tables**:
  - `audit_events(seq, event_id, timestamp, event_type, tool, target, capability, status, details_json, prev_hash, entry_hash)`: Each row computes `HMAC-SHA256(audit.key, canonical_json_including_prev_hash)`, seeded from `ZERO_HASH` (`"0" * 64`). `RuntimeControl.verify_audit()` walks the entire ledger verifying every link in order.
  - `message_drafts(draft_id, recipient, message, media_path, reply_to_message_id, status, idempotency_key, created_at, approved_at, consumed_at, sent_message_id, delivery_status, error_message)`: Single-use lifecycle (`pending` -> `approved` -> `consumed`, or `cancelled`).
  - `outbound_messages(operation_id, draft_id, recipient, message, media_path, status, whatsapp_message_id, error_message, created_at, updated_at)`: `status` constrained to `'queued'`, `'sending'`, `'sent'`, `'failed'`, `'ambiguous'`.
- **`RuntimeControl.authorize(...)`**: Enforces capability check, explicit `confirmed=True` on `write`/`destructive`, recipient allowlist/blocklist & quiet-hours checks for external writes, daily mutation limit (`mutation_committed` count in UTC day >= `max_external_mutations_per_day`), and anti-ban minimum cooldown interval between outbound sends (`min_seconds_between_external_sends`). Rejects and audits every denial.
- **`DraftStore.consume_approved(...)` & `reconcile_sent(...)`**: Validates exact match of `recipient`, `message`, `media_path`, and `reply_to_message_id` inside a transaction before consuming an approved draft, and handles ambiguous state recovery when a subsequent `get_message_state` check confirms WhatsApp accepted the `whatsapp_message_id`.

### 4.3 Sidecar Supervisor & OS Service Lifecycle (`bridge_manager.py` — 602 lines)

- **`ensure_installed_bridge_binary(state_dir)`**: Copies the packaged or built Go binary into `<state_dir>/bridge/whatsapp-bridge(.exe)` (`0755` POSIX) when needed, and on macOS executes `codesign --force --sign -` so copied or re-tagged binaries run without Gatekeeper `killed: 9` rejections.
- **`_interprocess_lock(state_dir)`**: Cross-OS file lock (`fcntl.flock` on POSIX, `msvcrt.locking` on Windows with `0.05s` backoff up to `20.0s`) on `<state_dir>/bridge/bridge.lock` so simultaneous MCP clients (`Claude Desktop`, `Codex`, etc.) do not spawn competing bridges against the same `whatsapp.db`.
- **`is_session_paired(state_dir)`**: Opens `<state_dir>/bridge/store/whatsapp.db` read-only (`sqlite_ro_uri`) and checks `SELECT COUNT(*) FROM whatsmeow_device WHERE jid IS NOT NULL AND TRIM(jid) <> ''`.
- **`ensure_bridge_running(...)` & `ManagedBridge`**:
  1. Acquires interprocess lock.
  2. Resolves UDS path (`<state_dir>/bridge/bridge.sock` on POSIX unless disabled) and active TCP port (`preferred_port` -> `runtime.json` -> `configured_url` -> free ephemeral loopback port if `auto_start`).
  3. Probes existing `bridge.runtime.json` / configured URL via `/api/status` (and live UDS check). Attaches cleanly (`owns_process=False`) if already running for the target store.
  4. Otherwise generates/loads `bridge.token`, spawns the Go bridge daemon (`CREATE_NEW_PROCESS_GROUP` + hidden console window on Windows, `start_new_session=True` on POSIX), polls `/api/status` until responsive (`wait_seconds=15.0`), and handles clean termination (`terminate` -> `wait` -> Win32 Toolhelp descendant kill or POSIX `SIGKILL`).
- **Native 24/7 Service Adapters**:
  - **macOS (`launchd`)**: `~/Library/LaunchAgents/com.bob.whatsapp-mcp.bridge.plist` (`RunAtLoad`, `KeepAlive`, stdio logs in `<state_dir>/logs/`), managed with `launchctl bootstrap/bootout`.
  - **Linux (`systemd --user`)**: `~/.config/systemd/user/bob-whatsapp-mcp-bridge.service` (`Restart=always`, `RestartSec=3`, `%t/bob-whatsapp-mcp-bridge.sock` or `bridge.sock`), managed with `systemctl --user daemon-reload/enable --now` plus `loginctl show-user` linger advisory.
  - **Windows (Task Scheduler)**: Task `BOB-WhatsApp-MCP-Bridge` registered via PowerShell `Register-ScheduledTask` (`DisallowStartIfOnBatteries=$false`, `DontStopIfGoingOnBatteries=$false`, `RestartCount=999`, `AtLogOn` trigger) with `schtasks /Create` fallback.

### 4.4 Bridge Client, Read Fallback, Media & Audio (`whatsapp.py` — 2,263 lines, `audio.py` — 94 lines)

- **Dual Read Architecture**: Functions (`search_contacts`, `resolve_contact_identity`, `list_messages`, `list_chats`, `get_chat`, `get_direct_chat_by_contact`, `get_contact_chats`, `get_last_interaction`, `get_message_context`, `get_message_state`, `list_agent_events`, `get_poll_results`, `get_pending_replies`, `search_historical_messages`) first check `_use_bridge_reads()` (`WHATSAPP_READ_VIA_BRIDGE`, `WHATSAPP_BRIDGE_UDS`, `BOB_WHATSAPP_USE_UDS`). When enabled, requests route over UDS (`httpx.HTTPTransport(uds=...)`) or TCP HTTP (`requests` / `urllib`) to `/api/reads/*` with `X-BOB-Bridge-Token`; otherwise they query `MESSAGES_DB_PATH` directly via read-only `sqlite_ro_uri`.
- **Contact/Sender Resolution**: Resolves display names across `chats`, `contact_identities`, and `whatsapp.db`'s `whatsmeow_contacts` + `whatsmeow_lid_map` (handling phone/LID/BSUID/username queries uniformly).
- **Non-Retry Ambiguous Post (`_bridge_post`)**: Sends JSON to Go bridge with explicit HTTP status classification: HTTP `200`/`201` -> returns payload; HTTP `400` -> `success=False, delivery_status="failed"`; HTTP `409` or `>=500` or `requests.RequestException` -> `delivery_status="ambiguous"` with no automatic retry.
- **Confined Media Inspection (`_resolve_store_media_file`, `read_downloaded_media`, `_extract_pdf_text_preview`)**:
  - Confines target path to `(Path(MESSAGES_DB_PATH).parent / "media").resolve()`.
  - Supports UTF-8/text/CSV/JSON (`max_chars` bounded), `.pdf` via pure-stdlib stream scanning (`zlib.decompress`, `BT...ET`, `Tj`/`TJ` literal string decoding with `max_pdf_pages=5`), and images (`.png`, `.jpg`, `.jpeg`, `.webp`, `.gif` up to `2 MiB` returned base64-encoded).
- **Audio Conversion (`audio.py`)**: Uses `ffmpeg` (`libopus`, `32k` bitrate, `24000` Hz, `voip`, `vbr on`, `compression_level 10`, `frame_duration 60`) into temp `.ogg`, with direct copy passthrough for `.ogg`/`.opus` files if `ffmpeg` is not installed.

### 4.5 Importers, Encrypted Backups, Client Adapters & CLI (`importers.py`, `backup.py`, `clients.py`, `cli.py`)

- **WhatsApp Export Importer & LID Unification (`importers.py` — 280 lines):**
  - `import_whatsapp_export`: Streams `.txt` or `.zip` WhatsApp exports matching iOS (`[DD/MM/YY, HH:MM:SS AM/PM] Sender: Msg`) and Android (`DD/MM/YYYY, HH:MM - Sender: Msg`) lines, merges multiline continuations, computes deterministic `EXPORT_<sha256[:24]>` IDs so re-imports are idempotent, and rebuilds FTS5 rows (`messages_fts`).
  - `unify_lid_chats`: Maps `@lid` chats to canonical phone JIDs using `whatsapp.db`'s `whatsmeow_lid_map`, migrates dependent rows across 7 related tables (`message_receipts`, `message_reactions`, `message_events`, `message_classification`, `classification_queue`, `message_changelog`, `autonomous_actions`), updates `chats` & `contact_identities`, drops/recreates `messages_fts_au` trigger cleanly around bulk updates, and rebuilds `messages_fts`.
- **Encrypted Backup & Verified Restore (`backup.py` — 303 lines):**
  - Snapshots 7 core runtime artifacts into `runtime/` staging: `messages.db`, `whatsapp.db`, `control.db`, `orchestrator.db`, `profile.json`, `audit.key`, `bridge.token` (using live SQLite online backup API `sqlite3.Connection.backup` on `.db` files so live WAL databases copy cleanly without corruption).
  - Writes `manifest.json` containing SHA-256 digests and byte lengths, tars deterministically, and encrypts with either **AES-256-GCM** (`BOBWA1\x00\x01` + big-endian `uint32` iteration count `310,000` + 16-byte salt + 12-byte nonce + AES-GCM ciphertext authenticated with `MAGIC` as AAD) or `gpg --encrypt --recipient`.
  - `decrypt_and_stage`: Validates tar member safety (`safe_members` blocks absolute paths, `..`, symlinks, hardlinks), verifies SHA-256 + byte counts + `PRAGMA integrity_check` for every `.db`, and `activate_restore` refuses unless `confirm == "RESTORE_VERIFIED_RUNTIME_BACKUP"` and the bridge is stopped, moving current runtime files into `<recovery_dir>` before `_safe_replace` installation. (Note: derived `smriti/` indexes and `smriti/scope.key` are reproducible and excluded from backups.)
- **MCP Host Auto-Setup (`clients.py` — 255 lines):**
  - Reads/merges configs safely (`dry_run` supported) across 8 clients:
    - `antigravity` (`~/.gemini/antigravity/mcp_config.json`)
    - `claude-code` (`claude mcp add/remove` CLI or `~/.claude.json`)
    - `claude-desktop` (`~/Library/Application Support/Claude/claude_desktop_config.json` / `%APPDATA%\Claude\...` / `~/.config/Claude/...`)
    - `codex` (`codex mcp add/remove` or `$CODEX_HOME/config.toml` managed TOML section `[mcp_servers.bob-whatsapp-mcp]`)
    - `gemini` (`~/.gemini/settings.json`)
    - `cursor` (`~/.cursor/mcp.json`)
    - `windsurf` (`~/.codeium/windsurf/mcp_config.json`)
    - `vscode` (`<workspace>/.vscode/mcp.json`, `"servers"` root key with `"type": "stdio"`)
- **CLI Entrypoints (`cli.py` — 591 lines):**
  - `bob-whatsapp` exposes 16 subcommands: `init`, `pair`, `onboard`, `up`, `serve`, `setup`, `doctor`, `service`, `backup`, `restore`, `import-export`, `unify-lid`, `tools`, `secrets`, `audit`, `smriti`.
  - `bob-whatsapp-mcp` (`mcp_main`) automatically defaults unrecognized/flag-only invocations directly into `serve` so desktop MCP clients can launch `bob-whatsapp-mcp --toolset core --auto-bridge` without naming `serve`.

---

## 5. MCP Server, Modular Toolsets & Protocol Surface (`server.py`, `toolsets.py`)

`src/bob_whatsapp_mcp/server.py` (2,670 lines) creates a single `MCPServer("bob-whatsapp-mcp", version=__version__)` instance wired with `_server_lifespan`, 5 modular toolset profiles, 5 resources/templates, `@mcp.completion()`, 2 prompts, and `_BearerAuthASGI`.

### 5.1 Lifespan, Live SSE Forwarding & Runtime Sync

1. On import, `server.py` initializes `RUNTIME = RuntimeControl.from_environment()`, `DRAFTS`, `ORCHESTRATION`, propagates `BOB_WHATSAPP_*` / `WHATSAPP_*` environment variables, imports `whatsapp`, and instantiates `SMRITI = LocalHybridSmritiEngine(...)`.
2. During `_server_lifespan`, if `--auto-bridge` (`BOB_WHATSAPP_AUTO_BRIDGE=1`) is enabled, `ensure_bridge_running` attaches/starts the paired Go bridge and calls `_sync_runtime_targets(...)` (updating `WHATSAPP_API_BASE_URL`, `WHATSAPP_BRIDGE_UDS`, `WHATSAPP_READ_VIA_BRIDGE`, and `RUNTIME.profile.bridge_api_base_url`).
3. While managed bridge is active, an `anyio` task group runs `_watch_bridge_events_sse`, streaming frames from `/api/events/stream` and publishing MCP `2026-07-28` `ResourceUpdated` notifications for `whatsapp://status` and `whatsapp://chat/{chat_jid}` before cancelling cleanly on server exit.
4. For `streamable-http`, `run_server` refuses non-loopback host bindings (`host` not in `{"127.0.0.1", "localhost", "::1"}`) unless a bearer token is configured (`--bearer-token` or `BOB_WHATSAPP_HTTP_TOKEN`). `_BearerAuthASGI` enforces constant-time `Authorization: Bearer <token>` matching and checks `Origin` headers against `BOB_WHATSAPP_ALLOWED_ORIGINS` (`403 Forbidden Origin` / `401 Unauthorized`).

### 5.2 Toolset Profiles (`toolsets.py` — 218 lines)

Aliases map flexibly (`minimal` -> `core`, `compact`/`meta` -> `progressive`, `whatsapp` -> `social`, `all` -> `full`), enforced by `apply_toolset`:

| Profile | Tool Count | Composition & Use Case |
|---|---|---|
| `core` | **30** | `CORE_TOOLS`: Daily reading, FTS search, media download/inspect, local drafts, direct send/reply/edit/react/mark-read/presence/retry, basic group info. Default for interactive desktop chats. |
| `progressive` | **14** | 12 essential read/draft/reply tools + `discover_whatsapp_tools` + `invoke_governed_tool`. Keeps minimal token footprint while unlocking all 127 cataloged tools on demand under full schema/policy/confirmation validation. |
| `social` | **92** | `CORE_TOOLS \| SOCIAL_EXTRA_TOOLS` (62 extra): Adds revoke, delete-for-me, star, archive/pin/mute, history sync, polls/votes, rich cards/locations/stickers/events/forwarding, full group & community admin, account/privacy/blocklist/QR, Channels, Status, and call signalling/reject. |
| `orchestrator` | **63** | `CORE_TOOLS \| ORCHESTRATOR_EXTRA_TOOLS` (33 extra): Adds Smriti memory (`index_chat_memory`, `search_chat_memory`), worker registration/activation/leases/checkpoints, conversation memory, hash-bound human approvals, schedules, handoffs, connector registry, glob policies, budgets, evaluations, dead-letter requeue. |
| `full` | **127** | `SOCIAL_TOOLS \| ORCHESTRATOR_EXTRA_TOOLS \| PROGRESSIVE_EXTRA_TOOLS`: Complete tool surface including lazy meta-tools (`discover_whatsapp_tools`, `invoke_governed_tool`). |

### 5.3 Resources, Templates, Completions & Prompts (`server.py`)

- **Static Resources:**
  - `whatsapp://status`: Non-sensitive JSON health snapshot (`database_available`, `chat_count`, `message_count`, schema version/columns, `tool_count`, `toolset`, `runtime`, `bridge`, `onboarding`, `orchestration` dashboard).
  - `orchestration://protocol`: Machine-readable contract (`version: 1`, `embedded_agent_runtime: false`, ordered `worker_loop` steps, 6 system invariants).
- **Resource Templates (RFC 6570):**
  - `whatsapp://chat/{chat_jid}`: Un-trusted snapshot (`untrusted_content: true`) with chat metadata and latest 20 messages.
  - `whatsapp://message/{chat_jid}/{message_id}`: Observed edit/revoke/reaction/receipt/retry state.
  - `whatsapp://poll/{chat_jid}/{poll_message_id}`: Decrypted poll tally and voter breakdown.
- **Completions (`@mcp.completion()`):** Autocompletes `chat_jid`/`subject` arguments from local chat history and `agent_id` arguments from `ORCHESTRATION.list_agents()`.
- **Prompts (`@mcp.prompt()`):**
  - `review_whatsapp_context(subject)`: Progressive read-only context gathering instructions.
  - `operate_conversation_agent(agent_id)`: Lease/trust-boundary/checkpoint/approval loop guide for external workers.
  - `triage_pending_replies(limit)`: Prioritized unread/unreplied inbox triage workflow.
  - `audit_whatsapp_health()`: Runtime, bridge, audit ledger, and protocol health verification guide.

### 5.4 Tool Functional Families (127 Registered Tools)

- **Runtime & Discovery (3):** `get_runtime_health`, `discover_whatsapp_tools`, `invoke_governed_tool`.
- **Drafts (3):** `create_message_draft`, `list_message_drafts`, `approve_message_draft`.
- **Local Reads & Evidence (14):** `search_contacts`, `resolve_contact_identity`, `list_messages`, `list_chats`, `get_pending_replies`, `get_chat`, `get_direct_chat_by_contact`, `get_contact_chats`, `get_last_interaction`, `get_message_context`, `get_message_state`, `list_agent_events`, `search_historical_messages`, `read_downloaded_media`.
- **Messaging & Chat State (16):** `send_message`, `reply_to_message`, `edit_message`, `send_file`, `send_audio_message`, `download_media`, `request_media_retry`, `react_to_message`, `mark_as_read`, `set_presence`, `revoke_message`, `delete_message_for_me`, `star_message`, `archive_chat`, `pin_chat`, `mute_chat`.
- **Sync & Polls (2):** `request_history_sync`, `get_poll_results`.
- **Rich Messaging & Forwarding (8):** `send_poll`, `vote_in_poll`, `send_contact_card`, `send_location`, `send_sticker`, `send_group_event`, `forward_text_message`, `forward_media_message`.
- **Groups & Communities (17):** `get_group_info`, `list_joined_groups`, `get_group_invite_link`, `inspect_group_invite_link`, `list_group_join_requests`, `list_community_groups`, `create_group`, `leave_group`, `manage_group_participants`, `set_group_name`, `set_group_description`, `set_group_photo`, `set_group_policy`, `reset_group_invite_link`, `join_group_with_link`, `decide_group_join_requests`, `manage_community_group_link`.
- **Account, Privacy, Discovery & Blocklist (15):** `check_whatsapp_registration`, `get_whatsapp_user_info`, `get_business_profile`, `resolve_contact_qr_link`, `resolve_business_message_link`, `get_own_contact_qr_link`, `get_privacy_settings`, `get_blocklist`, `set_about_text`, `set_display_name`, `reset_own_contact_qr_link`, `set_privacy_setting`, `set_default_disappearing_timer`, `update_blocklist`. *(Note: 14 in Account/Privacy + 1 in Call reject below — exact membership matches `toolsets.py` lines 68-81 & 105-106).*
- **Channels (11):** `list_followed_channels`, `get_channel_info`, `inspect_channel_invite`, `list_channel_messages`, `list_channel_updates`, `follow_channel`, `unfollow_channel`, `set_channel_mute`, `mark_channel_posts_viewed`, `react_to_channel_post`, `subscribe_channel_updates`.
- **Status (4):** `get_status_audience`, `post_text_status`, `mark_status_viewed`, `react_to_status`.
- **Call Signalling (2):** `list_call_events`, `reject_incoming_call`.
- **Smriti Memory (2):** `index_chat_memory`, `search_chat_memory`.
- **Durable Orchestration, Approvals, Policy & Evaluation (31):** `register_conversation_agent`, `list_conversation_agents`, `configure_conversation_agent`, `heartbeat_conversation_agent`, `claim_conversation_work`, `renew_conversation_lease`, `checkpoint_conversation_work`, `complete_conversation_work`, `fail_conversation_work`, `remember_conversation_fact`, `get_conversation_memory`, `request_human_approval`, `list_human_approvals`, `decide_human_approval`, `get_agent_approval`, `consume_agent_approval`, `schedule_conversation_work`, `handoff_conversation_work`, `register_agent_connector`, `list_agent_connectors`, `set_agent_tool_policy`, `evaluate_agent_tool_policy`, `record_agent_usage`, `get_agent_budget`, `get_orchestration_dashboard`, `list_assigned_conversations`, `configure_conversation`, `record_work_evaluation`, `list_work_evaluations`, `list_orchestration_work`, `requeue_dead_letter_work`.

*(Verification sum: `CORE_TOOLS` 30 + `SOCIAL_EXTRA_TOOLS` 62 + `ORCHESTRATOR_EXTRA_TOOLS` 33 + `PROGRESSIVE_EXTRA_TOOLS` 2 = **127 tools**.)*

---

## 6. Local Hybrid Memory: Smriti Architecture (`smriti_*.py`)

Smriti isolates optional semantic/lexical memory behind three decoupled modules (~804 lines combined):

1. **`smriti_registry.py` (`PROTOCOL_VERSION = "bob-smriti-registry/v1"`, 212 lines):**
   - Stores lifecycle metadata in `<state_dir>/smriti/registry.db` (`smriti_providers` and `smriti_chat_scopes`).
   - Requires a `>=32`-byte HMAC `scope_key` (`smriti/scope.key`) to derive `chat_fingerprint = HMAC-SHA256(scope_key, chat_jid)`. Raw chat identifiers are never stored in plain text inside `smriti_chat_scopes`.
   - Enforces a strict 6-state finite state machine (`unavailable` -> `building` -> `ready`/`failed`/`unavailable`; `ready` <-> `degraded`/`needs_reconciliation`, etc.). Any invalid state, error code failing `^[a-z0-9][a-z0-9_.-]{0,63}$`, or host/index mismatch closes fail-closed.
   - `assert_searchable(provider_id, chat_jid)` blocks queries unless provider state is `"ready"`, machine ID matches the current machine identity, index path lies cleanly inside `provider_root`, and the chat has an authorized scope row.

2. **`smriti_contract.py` (`PROTOCOL_VERSION = "bob-smriti/v1"`, 191 lines):**
   - Defines `Candidate`, `ProviderDescriptor`, `VerificationResult`, and `SmritiGateway`.
   - `SmritiGateway.search(...)` validates the provider through `SmritiRegistry`, executes the untrusted `Retriever` candidate fetch (`index_limit = min(max(limit * 4, 20), 200)`), and **never** trusts snippet text stored inside the index. Instead, it fetches live rows from `messages.db`, verifies `(chat_jid == requested_chat_jid)` and `(deleted_at IS NULL)`, compares `SHA-256(live_content) == candidate.content_sha256`, deduplicates, drops unmatched/stale rows (`dropped_reasons` tallying `invalid`, `cross_chat`, `missing`, `revoked`, `stale`, `duplicate`, `limit`), and returns live database content alongside `untrusted_content: True`.

3. **`smriti_engine.py` (`DEFAULT_PROVIDER_ID = "local-hybrid"`, `DEFAULT_PROTOCOL = "bob-bm25-trigram/v1"`, 401 lines):**
   - `LocalHybridAdapter` manages `<state_dir>/smriti/providers/local-hybrid.db` with `smriti_docs` (`chat_jid`, `message_id`, `content_sha256`, `doc_len`, `vector_json`, `timestamp`) and inverted `smriti_postings` (`chat_jid`, `term`, `message_id`, `tf`) using SQLite `ON DELETE CASCADE`.
   - Tokenizes Unicode `>=2`-char words plus overlapping `3g:` character trigrams for words of length `>=4`.
   - Scores documents using Okapi BM25 (`k1=1.5`, `b=0.75`), normalized via `score / (score + 2.0)`, blended with optional `embed_fn` cosine similarity (`0.6 * lexical + 0.4 * max(cosine, 0.0)`).
   - `LocalHybridSmritiEngine` wraps indexing/search with `SmritiRegistry` state transitions (`building` -> `ready` or `failed`) and `SmritiGateway` verification.

---

## 7. Durable Multi-Agent Orchestration & Persistent Worker (`orchestration.py`, `worker_supervisor.py`)

### 7.1 `OrchestrationStore` (`orchestration.py` — 1,093 lines)

Maintains an independent SQLite WAL database at `<state_dir>/orchestrator.db` with **11 tables**:

1. `agents`: Worker identity, SHA-256 `token_hash`, `status` (`pending`/`active`/`paused`/`retired`), `max_concurrent` (`1..20`), daily quotas (`daily_work_limit`, `daily_token_limit`, `daily_cost_micros`, `daily_external_action_limit`), `registered_at`, `last_seen_at`.
2. `conversations`: Per-chat owner assignment (`assigned_agent_id`), `status` (`active`/`paused`/`escalated`/`closed`), `priority`, `state_json`, `memory_summary`, `trust_class` (`untrusted_external_content` default).
3. `work_items`: Cursor-fed and scheduled/handoff work queue (`status` in `queued`, `leased`, `retry_wait`, `completed`, `dead_letter`, `cancelled`), `source_cursor` (`UNIQUE`), `attempts`/`max_attempts`, `available_at`, `lease_agent_id`, `lease_token_hash`, `lease_expires_at`, indexed on `(status, available_at, priority DESC, created_at)`.
4. `checkpoints`: Append-only worker progress snapshots + detected `injection_signals_json`.
5. `conversation_memory`: Versioned `(chat_jid, namespace, memory_key)` store tagged with `sensitivity` (`ordinary`/`personal`/`sensitive`).
6. `approvals`: Exact-payload single-use human approvals (`payload_sha256`, `risk` in `low`/`medium`/`high`/`destructive`, `status` in `pending`/`approved`/`denied`/`expired`/`consumed`, `expires_at`).
7. `schedules`: Deferred future work items materialized when `due_at <= now`.
8. `connectors`: Secret-free registry of external MCP/CLI/HTTP capabilities and scopes (`metadata_json` rejects secret keys).
9. `tool_policies`: Per-agent glob rules (`tool_pattern`, `decision` in `allow`/`approval`/`deny`).
10. `usage_events`: Per-work token, `cost_micros`, and `external_actions` ledger enforced against daily budgets on claim/report.
11. `work_evaluations`: Owner/evaluator quality assessments (`outcome` in `pass`/`fail`/`needs_review`, `score` in `0.0..1.0`).

Key behavioral mechanisms in `OrchestrationStore`:
- **Bootstrap Reconciliation (`bootstrap_reconciliation`):** On first run (no `agent_events_cursor` recorded in `schema_metadata` of `orchestrator.db` or existing cursor setup), seeds `agent_events_cursor` to the current `MAX(sequence)` in `messages.db` (if present) so historical messages do not storm workers on day one; syncs subsequent `agent_events` rows strictly forward using single-transaction `BEGIN IMMEDIATE`.
- **Atomic Work Claim & Lease Renewal:** `claim` first materializes due `schedules`, recovers expired `'leased'` work items back to `'retry_wait'` (or `'dead_letter'` once `attempts >= max_attempts`), checks active lease concurrency and daily limits (`tokens`, `cost_micros`, `work`, `external_actions`), and issues a new random `lease_token` storing only its SHA-256 hash.
- **Prompt Injection Detection:** On `checkpoint`, scans `state_json` for patterns matching prompt-injection / exfiltration heuristics (`INJECTION_PATTERNS`), flags `injection_signals_json`, and automatically escalates the conversation (`conversations.status = 'escalated'`, `trust_class = 'suspected_prompt_injection'`) if signals trigger.
- **Tool Policy Precedence:** `evaluate_tool_policy` evaluates all `fnmatch` glob rules for the agent using strict precedence **`deny > approval > allow`**, defaulting to **`approval`** whenever no rule matches.

### 7.2 `WorkerSupervisor` (`worker_supervisor.py` — 173 lines)

- Implements the vendor-neutral **`bob-worker-adapter/v1`** loop (`heartbeat` -> `claim` -> invoke external subprocess -> commit `complete` / `fail`).
- Enforces `lease_seconds > adapter_timeout` (defaults `300s > 240s`) so leases never expire prematurely during adapter execution.
- Passes one JSON object on `stdin` (`protocol`, `work`, `trust_boundary`) after stripping sensitive agent env vars (`BOB_AGENT_ID`, `BOB_AGENT_TOKEN`, `DIVYANSHU_AGENT_ID`, `DIVYANSHU_AGENT_TOKEN`).
- Bounds `stdout` to `1,000,000` bytes (`MAX_ADAPTER_OUTPUT`) and requires JSON `{ "outcome": "complete" | "retry" | "dead_letter", ... }`.

---

## 8. Packaging, Containerization, Distribution & Verification Infrastructure

### 8.1 Packaging & Containers

- **`pyproject.toml` & `uv.lock`:** Uses `hatchling>=1.25.0`, declares scripts `bob-whatsapp` (`bob_whatsapp_mcp.cli:main`) and `bob-whatsapp-mcp` (`bob_whatsapp_mcp.cli:mcp_main`), bundles compiled bridge binaries via `artifacts = ["src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge*"]`, and bundles `skills/bob-whatsapp-operator` into wheels via `force-include` so wheel users receive Codex skills too.
- **`Dockerfile` & `docker-compose.yml`:**
  - Builder stage (`golang:1.26-bookworm`): Compiles static binary `CGO_ENABLED=0 go build -ldflags="-s -w" -o /out/bob-whatsapp-bridge .`.
  - Runtime stage (`python:3.12-slim-bookworm`): Installs `ca-certificates`, `ffmpeg`, `tini`; sets `BOB_WHATSAPP_HOME=/data` and `BOB_WHATSAPP_TOOLSET=core`; sets `HEALTHCHECK CMD bob-whatsapp doctor >/dev/null || exit 1`; uses `ENTRYPOINT ["tini", "--", "bob-whatsapp"]` (`EXPOSE 8765`).
  - `docker-compose.yml` mounts `bob_whatsapp_data:/data`, exposes `127.0.0.1:8765:8765`, requires a strong `BOB_WHATSAPP_HTTP_TOKEN` (fail-closed variable check + `run_server` placeholder rejection), and runs `serve --transport streamable-http --host 0.0.0.0 --port 8765 --auto-bridge`.
- **`server.json`:** MCP Registry manifest (`2025-12-11` schema) registering PyPI package (`bob-whatsapp-mcp`, `stdio` with `--toolset`/`--auto-bridge`) and OCI image (`ghcr.io/div197/bob-whatsapp-mcp:0.1.0`, `streamable-http` on `http://127.0.0.1:8765/mcp`).
- **Package Managers, Installers & GitHub Workflows:**
  - `.github/workflows/ci.yml`: 3-OS CI (`ubuntu-latest`, `macos-latest`, `windows-latest`) running cross-OS `go vet`, `bash -n scripts/install.sh`, and `uv run python scripts/verify-all.py`.
  - `packaging/homebrew/bob-whatsapp-mcp.rb`: Homebrew formula (`go`, `python@3.12`, `ffmpeg`) creating venv + building `bob-whatsapp-bridge`.
  - `packaging/winget/div197.BOBWhatsAppMCP.yaml`: WinGet portable manifest pointing to `v0.1.0` Windows `bob-whatsapp-bridge-windows-{amd64,arm64}.exe` binaries.
  - `scripts/install.sh` (POSIX) & `scripts/install.ps1` (Windows PowerShell): Prefer SHA-256 verified `v0.1.0` GitHub Release wheel (zero Go needed) on remote installs, build with `GOTOOLCHAIN=auto` + `CGO_ENABLED=0` when building from source, fallback to PyPI cleanly, and guide users to `bob-whatsapp onboard`.
  - `scripts/build-wheels.py`: Cross-compiles Go binaries for 6 targets (`linux-amd64`, `linux-arm64`, `darwin-amd64`, `darwin-arm64`, `windows-amd64`, `windows-arm64`), builds wheel, retags PEP 425 wheel tags via `uvx wheel tags`, checks embedded binary (`>= 1 MB`) + `dist-info/WHEEL` tags (`verify_wheel`), cleans binaries before sdist (`verify_sdist`), and checks `CHECKSUMS.txt`.
  - `scripts/release-local.py`: Orchestrates `verify-all.py` -> clean `dist/` -> multi-target wheels + sdist + `CHECKSUMS.txt` + `RELEASE_SUMMARY.json`.
  - `skills/bob-whatsapp-operator/SKILL.md` & `agents/openai.yaml`: Agent skill instructions and UI metadata for Codex/operator environments.

### 8.2 Verification Gate (`scripts/verify-all.py`) & Test Suites

`scripts/verify-all.py` strips any live ambient `BOB_WHATSAPP_*` / `WHATSAPP_*` environment variables (`SENSITIVE_ENV_VARS`) so verification is 100% isolated and offline, forces `CGO_ENABLED=0` and `PYTHONPATH=src`, and runs three sequential stages:

1. **Go Verification (`bridge/`):** `gofmt -l .`, `go test ./...`, `go vet ./...` across 5 Go test files (~2,235 lines total):
   - `platform_test.go` (165 lines): Config parsing, Windows/POSIX SQLite DSN formatting, ephemeral runtime metadata & UDS IPC roundtrip, QR web HTML escaping & `/qr.png` PNG signature validation.
   - `main_test.go` (1,349 lines): Unwrapping nested wrappers, rich message semantics extraction, idempotent send/edit/react/revoke reservations & replays, atomic message reconciliation, Ogg/Opus frame parsing, security token validation, `MessageStore` foreign-key migrations, HTTP API contract tests, `1 MiB` body limits.
   - `reads_test.go` (389 lines): All `/api/reads/*` routes, cursor pagination, FTS search, poll tallying, identity alias resolution, pending replies exclusion of newsletters/broadcasts.
   - `extensions_test.go` (210 lines): SSE `/api/events/stream` broker broadcasting & dropped slow-consumer isolation, `/api/media/retry`, `/api/message/delete-for-me`, `contact_identities` alias classification.
   - `session_repair_test.go` (122 lines): Address-book sync, unnamed chat resolution, 7-day gap anchor detection (`gapFillMinGap`), storage health diagnostics.

2. **Python & MCP Verification (`tests/` — 18 standalone executable test scripts, including `test_isolation_and_readiness.py` and `test_murphy_resilience.py`):**
   Every test file defines a `main()` entrypoint using isolated `tempfile.TemporaryDirectory()` fixtures (no live WhatsApp account required) and synthetic HTTP/UDS mock servers or subprocesses:
   - `test_agent_events.py` (55 lines): Agent event cursor progression, kind filtering, and 50k cap.
   - `test_agent_safety.py` (71 lines): `confirm=true` enforcement, blocklist/allowlist, quiet hours, HMAC audit chain verification & tamper detection, daily mutation limits.
   - `test_backup_restore.py` (71 lines): Live SQLite online backup snapshot, `BOBWA1\x00\x01` AES-256-GCM encrypt/decrypt, tar path-traversal rejection, staged verification, guarded `activate_restore`.
   - `test_bridge_manager_and_http.py` (197 lines): Mock bridge attachment, interprocess lock serialization, UDS/TCP probing, Streamable HTTP `_BearerAuthASGI` `401`/`403`/authorized checks, SSE `ResourceUpdated` publishing.
   - `test_cross_platform_paths_and_clients.py` (116 lines): Win/macOS/Linux `default_state_dir` resolution, `sqlite_ro_uri`, all 8 MCP client config JSON/TOML upsert & removal adapters, `secrets_store` status.
   - `test_extensions_and_smriti.py` (438 lines): Rich message payloads, SSE streaming, media retry, `delete_message_for_me`, `LocalHybridSmritiEngine` indexing, BM25+trigram search, stale/revoked filtering, optional embedding blend.
   - `test_importers.py` (110 lines): iOS & Android WhatsApp `.txt`/`.zip` chat export idempotent import + `EXPORT_*` hashing, `unify_lid_chats` merging + FTS rebuild.
   - `test_mcp_agent_tools.py` (436 lines): End-to-end real MCP `stdio` client-server subprocess tests covering tool invocation, `core`/`progressive` lazy `discover_whatsapp_tools` & `invoke_governed_tool`, resources/templates, `@mcp.completion()`, and prompts.
   - `test_message_state.py` (76 lines): `get_message_state` reconciliation across edits, revocations, reactions, receipts, and media retry metadata.
   - `test_orchestration.py` (222 lines): Agent registration/activation, `bootstrap_reconciliation` cursor safety, atomic claims & stale lease recovery, injection signal escalation, single-use hash-bound approvals, glob policies, budgets, evaluations.
   - `test_python_bridge_client.py` (325 lines): `whatsapp.py` dual-path UDS/HTTP `/api/reads/*` parity vs SQLite RO, outbound `ambiguous` non-retry guarantees on `409`/`5xx`/network errors, confined `read_downloaded_media` & PDF parsing.
   - `test_runtime_control.py` (131 lines): `OwnerProfile`, single-use exact-payload draft verification, outbox `ambiguous` reconciliation, anti-ban cooldown intervals.
   - `test_smriti_contract.py` (112 lines): `SmritiGateway` rejection of invalid, cross-chat, missing, revoked, stale (`SHA-256` mismatch), and duplicate candidates.
   - `test_smriti_registry.py` (97 lines): `SmritiRegistry` FSM transition guards, HMAC `chat_fingerprint` isolation, machine-ID & path-traversal rejection.
   - `test_toolsets_and_cli.py` (269 lines): Exact counts & membership invariants for all 5 toolsets (`30`, `14`, `92`, `63`, `127`), `bob-whatsapp` / `bob-whatsapp-mcp` CLI argument parsing & dry-run flows.
   - `test_worker_supervisor.py` (68 lines): `WorkerSupervisor` `bob-worker-adapter/v1` subprocess dispatch, token env stripping, 1 MB cap, complete/retry/dead-letter outcomes.

3. **Python Bytecode Compile Check:** Runs `compileall.compile_dir("src", quiet=1)`.

---

## 9. End-to-End Conceptual Data Flows & Static Observations

### 9.1 Conceptual Data Flows

1. **Inbound WhatsApp Event & Read Flow:**  
   `whatsmeow` decrypts Signal frames -> `main.go` event handler unwraps/canonicalizes (`LID` -> `PN`) -> single SQLite transaction updates `chats`, `messages` (updating `messages_fts` via trigger), `message_events` / `message_reactions` / `message_receipts`, and `agent_events` -> `eventBroker.Publish` pushes metadata-only `agentEventFrame` over `/api/events/stream` -> MCP `server.py` SSE watcher publishes `ResourceUpdated` (`whatsapp://status`, `whatsapp://chat/{chat_jid}`) -> MCP tools/resources query either UDS/HTTP `/api/reads/*` or `?mode=ro` `messages.db` directly, tagging external content `untrusted_content=True`.

2. **Governed Outbound Message Flow:**  
   Host calls `create_message_draft` (persisted `"pending"` in `control.db`) -> Human/host explicitly calls `approve_message_draft(confirm=true)` -> `send_message` / `reply_to_message` / `send_file` invokes `RuntimeControl.authorize` (capability + `confirm=true` + recipient + quiet hours + daily cap + cooldown) -> `DraftStore.consume_approved` checks exact payload equality and records `outbound_messages` (`"sending"`) -> `_bridge_post` sends `idempotency_key` to Go `/api/send` -> Go `reserveBridgeOperation` locks key+fingerprint -> dispatches via `whatsmeow` -> `finishSentBridgeMessage` atomically records `sent` + message row + `agent_events` -> Python reconciles outbox (`sent` / `failed` / `ambiguous`) and appends hash-chained `audit_events`. On HTTP `409`/`5xx`/network drop, outbox remains `"ambiguous"` without automatic retry.

3. **Durable External Worker Flow:**  
   External worker calls `register_conversation_agent` -> Owner activates with `configure_conversation_agent(confirm=true)` -> `WorkerSupervisor` (or external runner) sends `heartbeat` and `claim_conversation_work` (`OrchestrationStore` syncs new `agent_events` from `messages.db`, materializes schedules, recovers expired leases, assigns renewable SHA-256 `lease_token`) -> Worker inspects `trust_class` and gathers bounded progressive context -> evaluates external tools via `evaluate_agent_tool_policy` (`deny > approval > allow`) -> checkpoints progress (`checkpoint_conversation_work`, triggering escalation if injection regex matches) -> queues exact-payload human approval (`request_human_approval`) -> human decides (`decide_human_approval(confirm=true)`) -> worker consumes single-use approval (`consume_agent_approval`) -> reports `record_agent_usage` -> closes lease via `complete_conversation_work` or `fail_conversation_work`.

### 9.2 Static Cross-Module Implementation Observations

- **Runtime Target Sync (`MESSAGES_DB_PATH` & Loopback Discovery):** In [`src/bob_whatsapp_mcp/server.py`](src/bob_whatsapp_mcp/server.py), `RUNTIME = RuntimeControl.from_environment()` initializes environment paths before importing `bob_whatsapp_mcp.whatsapp`, and `_sync_runtime_targets` updates `WHATSAPP_API_BASE_URL`, `WHATSAPP_BRIDGE_UDS`, `WHATSAPP_READ_VIA_BRIDGE`, and `MESSAGES_DB_PATH` (both on startup and during self-healing SSE reconnects / read-only `GET` stale-port refreshes via `bridge.runtime.json`).
- **Single-Connection SQLite Writers vs. Read-Only Readers:** Both Go databases (`whatsapp.db` and `messages.db`) enforce `db.SetMaxOpenConns(1)` inside the bridge process while Python SQLite fallbacks open `messages.db` and `whatsapp.db` exclusively via `sqlite_ro_uri` (`?mode=ro` + `busy_timeout = 5000`) under WAL mode.
- **Selective Backup Manifest Scope:** `backup.py` explicitly snapshots the 7 mutable runtime files (`messages.db`, `whatsapp.db`, `control.db`, `orchestrator.db`, `profile.json`, `audit.key`, `bridge.token`), keeping `smriti/` provider databases and `smriti/scope.key` outside runtime archives as rebuildable local derived state.
- **Unified `invoke_governed_tool` Async Handling:** In `server.py`, `invoke_governed_tool` looks up the full pre-pruning `_TOOL_CATALOG` populated prior to `apply_toolset`, parses arguments, and `await`s `tool.run(...)`, allowing the 14-tool `progressive` profile to gate and execute any of the 127 tools through identical Pydantic/policy checks.

---

## 10. `0.1.0` Cross-Platform Hardening & Live Production Diagnostics

1. **WhatsApp Session Resilience & Honest Onboarding Semantics (`bridge/main.go`, `server.py`, `whatsapp.py`):**
   - `InitialAutoReconnect = true` and a 3-second initial handshake grace period keep `/api/status` and `/api/reads/*` responsive even when Meta momentarily returns `500/biz vname fetch error` or drops WebSockets during reconnects.
   - `/api/status` exposes explicit `"paired"` and `"logged_out"` (`isLatestBridgeEventLoggedOut` in `bridge_events`), enabling `_onboarding_summary()` to distinguish transient `bridge_connecting` from genuine `401 logged_out` (`relink_required`).
   - `downloadMedia` wraps errors with `%w`, probes `IsConnected() && IsLoggedIn()` upfront, bounds downloads with a `30s` `requestIQContext`, and classifies transient disconnects/interruptions cleanly (`media_bridge_not_connected`, `media_download_interrupted`, `retryable: true`).
2. **Bounded 24/7 HTTP IQ & Storage Hygiene (`bridge/main.go`, `bridge/extensions.go`, `bridge/session_repair.go`, `importers.py`):**
   - All read/discovery HTTP handlers (`/api/groups`, `/api/group/info`, `/api/group/invite`, `/api/group/join-requests`, `/api/group/community`, `/api/account`, `/api/status/privacy`, `/api/channel`) derive `requestIQContext(r, 15*time.Second)` so disconnected MCP clients cannot leak hung Go goroutines; background repair (`syncAddressBookContacts`, `resolveUnnamedChats`, `requestGapFill`, `GetChatName`) enforces `10s–15s` IQ deadlines while outbound send mutations retain isolated `context.Background()` execution so client disconnects never manufacture false failures.
   - `recordBridgeEvent` prunes `bridge_events` to `10,000` rows; `importers.py` enforces deterministic `contextlib.closing` SQLite cleanup, UTF-8 BOM stripping, and a `50 MiB` (`_MAX_EXPORT_BYTES`) zip-entry cap.
3. **macOS, Windows & Linux Service Parity + Long-Lived MCP Recovery (`bridge_manager.py`, `server.py`, `clients.py`, `audio.py`, `whatsapp.py`):**
   - `ensure_installed_bridge_binary` performs atomic temp-file copy + ad-hoc `codesign --force --sign -` onto a fresh inode (preventing macOS Apple Silicon `OS_REASON_CODESIGNING` `SIGKILL 137`).
   - `install_service()` across macOS (`launchd` with `bootout` settle + `bootstrap` retries), Windows (`start-bridge-service.cmd` with explicit `BOB_WHATSAPP_HOME`/`BOB_WHATSAPP_BRIDGE_TOKEN_FILE` env + Scheduled Task running probe), and Linux (`systemd --user` + linger check) shares `select_loopback_port`, `_rotate_log_if_oversized` (`10 MiB` -> `.1`), stale `bridge.runtime.json` unlinking, `_wait_for_service_ready`, and sealed `bob-whatsapp up` delegation when `bridge.token` is stored in OS Keychain / DPAPI / Secret Service.
   - Long-lived MCP servers self-heal via `_watch_bridge_events_sse_forever` (exponential backoff + runtime target reload) and read-only `GET` stale-port recovery in `_bridge_http_request` (strictly excluding `POST` mutations), plus `encoding="utf-8", errors="replace"` and explicit timeouts on external CLI calls (`ffmpeg`, `whisper`, AI client installers).
   - `read_downloaded_media` supports local audio attachments (`.ogg`, `.opus`, `.mp3`, `.wav`, `.m4a`, `.aac`) with pure-stdlib Ogg/Opus duration parsing, optional offline `whisper-cli`/`mlx_whisper`/`whisper` transcription, opt-in bounded `<= 2 MiB` `include_audio_base64`, and strictly bounded prefix reads (`_read_bounded_prefix`, zero payload bytes read for large binary attachments).
4. **Full-Text Search, 1-Year Indexing & Outbox Crash Safety (`reads.go`, `whatsapp.py`, `runtime_control.py`, `orchestration.py`, `server.py`):**
   - Punctuation-safe FTS5 query recovery (`sanitizeFTS5Query` in Go and `_sanitize_fts5_query` in Python fallback) retries SQLite syntax/column-filter errors with quoted alphanumeric literals instead of failing real-world email/URL/hyphen queries.
   - `audit_events` (`idx_audit_events_created_at`) and `OrchestrationStore` (`idx_work_lease_expiry`, `idx_work_agent_status`, `idx_schedules_status_due`, `idx_usage_agent_recorded`, `_utc_day_bounds`, `_today_usage`) use index-backed UTC range queries instead of sequential full-table scans.
   - `_reconcile_outbox_delivery` waits cleanly with `PRAGMA busy_timeout = 5000`, and `send_message`/`_deliver_approved_draft` normalize unexpected transport errors to `"ambiguous"`.
5. **Cross-OS & Zero-Hardcode Completeness (`platform.go`, `main.go`, `clients.py`, `secrets_store.py`, `backup.py`, `cli.py`):**
   - Build-injectable `var bridgeVersion`, `envBoundedDurationSeconds` (`BOB_WHATSAPP_IQ_TIMEOUT_SECONDS`, `BOB_WHATSAPP_DOWNLOAD_TIMEOUT_SECONDS`, `_default_http_read_timeout`), ambient proxy bypass (`read_loopback_json`, `trust_env=False`, loopback `proxies={"http": None, "https": None}`), and default loopback `Origin` protection in `_BearerAuthASGI`.
   - Windows NTFS filename sanitization (`sanitizeNTFSFilenameComponent`, `isWindowsReservedDeviceName`, `truncateUTF8Filename`, `_resolve_store_media_file`), read-only live SQLite snapshots (`sqlite_snapshot`), Windows `.ps1` npm shim wrapping (`_cli_command_argv`) & `--relink` `PermissionError` backoff, Linux `$XDG_RUNTIME_DIR/bus` D-Bus auto-discovery (`_linux_dbus_address`), and `15s` sealed-service cold-start readiness waits (`_wait_for_service_ready`).
