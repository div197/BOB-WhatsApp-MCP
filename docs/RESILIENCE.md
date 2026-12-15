# Resilience & Murphy's-Law Hardening Journey

**BOB WhatsApp MCP** (`div197/BOB-WhatsApp-MCP`) treats every external message, corrupted config, crashed sidecar, concurrent SQLite handle, and archive boundary as hostile by default.

---

## 1. Progressive Cross-Platform Hardening Timeline

| Phase | Focus | Key Guarantees Implemented |
|---|---|---|
| **Stage 1: Pure-Go Foundation** | Zero-CGO cross-OS portability | Migrated Go bridge from CGO `mattn/go-sqlite3` to `modernc.org/sqlite` (`CGO_ENABLED=0`) with WAL mode, `SetMaxOpenConns(1)`, and built-in FTS5; dual `stdio` + bearer-authenticated `streamable-http` MCP server. |
| **Stage 2: Safety & Cryptographic Controls** | Fail-closed outbound gating | Approved single-use drafts bound to `(recipient, content)`, explicit `confirm=true`, anti-ban burst throttling, non-retry on `ambiguous` delivery, HMAC-SHA256 hash-chained audit log, AES-256-GCM encrypted backup archives, and OS native secret sealing (DPAPI / Keychain / libsecret). |
| **Stage 3: Side-by-Side & Multi-OS Lifecycle** | Multi-profile isolation & Windows parity | SHA-256 `store_id` bridge fingerprinting via `/api/bridge-identity`, non-hijack foreign `:8080` port guard, `ClosingSQLiteConnection` / `connect_sqlite` eliminating Windows `[WinError 32]` SQLite sharing locks, wrapper `.bat`/`.cmd` PID adoption, `taskkill /T` tree stop, and Windows UTF-8 (`CP 65001`) + Virtual Terminal ANSI init in `pairInTerminal`. |
| **Stage 4: Canonical Time & JID Normalization** | Elimination of lexical skew & device suffix drift | Unified UTC SQLite `_time_format=sqlite`, `sqlTimestampJulianExpr` / `_sqlite_julian_expr` chronological ordering across ISO-`T`, SQLite space, and legacy Go timestamps, AD-suffixed (`:device`) sender lookup normalization, and formatted international phone matching. |
| **Stage 5: Murphy's-Law Chaos & Stress Matrix** | Adversarial inputs, corruption, contention, and OS traps | Fail-closed corrupt `profile.json` recovery, Windows DOS reserved filename neutralization, FTS5 punctuation & literal wildcard routing, cross-OS tar-slip & manifest escape blocking, crashed sidecar metadata recovery, and 10-thread SQLite WAL contention tests. |
| **Stage 6: State-of-the-Art Throughput, Replay & Document Intelligence** | Sub-millisecond SQLite plans, zero-gap SSE replay, pooled RPCs, zero-dep rich documents & strict Origin gate | Composite & partial SQLite indexes + `PRAGMA optimize`, monotonic `Last-Event-ID` SSE replay from `agent_events`, persistent TCP/UDS connection pooling with `reset_bridge_http_clients()`, zip-bomb/XXE-safe stdlib extraction for `.pdf` (`/FlateDecode` + UTF-16BE), `.docx`, `.xlsx`, `.pptx`, `.html`, and `.ics`, default loopback Origin enforcement in `_BearerAuthASGI`, and workflow MCP prompts (`triage_pending_replies`, `audit_whatsapp_health`). |

---

## 2. Failure Modes Neutralized by Design

### Corrupt or Malformed Owner Policy (`runtime_control.py`)
- Empty, truncated, non-UTF-8, non-object, or type-corrupted `profile.json` files (such as `capabilities: []`, `allowed_recipients: "..."`, `"require_confirmation": null`, `quiet_hours: ["99:99", "07:00"]`, or non-integer intervals) never crash MCP startup, `doctor`, or `restore`.
- `RuntimeControl.from_environment()` warns clearly on `stderr` and enters **fail-closed mode** via `_fail_closed_profile()` (`capabilities={"read": False, "write": False, "destructive": False}`, `require_confirmation=True`, `require_approved_draft_for_messages=True`).
- Runtime evaluation inside `_in_quiet_hours()` also treats any invalid timestamp string fail-closed (`True`).

### Windows & POSIX Filesystem Edge Cases (`bridge/main.go`)
- `safeMediaFilename()` strips path separators (`/` and `\`), control characters (`< 0x20`, `0x7f`), and reserved characters (`<>:"/\|?*`), bounds multi-byte UTF-8 names via `truncateUTF8Filename()`, caps extension length (`boundedMediaExtension()`), and neutralizes Windows DOS device stems (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`, with or without extensions/trailing spaces) via `isWindowsReservedDeviceName()`.
- `messageScopedMediaFilename()` hashes the `message_id` and preserves only the bounded sanitized extension so attachment paths stay within POSIX `NAME_MAX` and Windows NTFS 255-character limits.

### FTS5 Search Skew, Punctuation & Wildcard Traps (`bridge/reads.go`, `whatsapp.py`)
- `/api/reads/fts` and `search_historical_messages()` sort all FTS5 and `LIKE` fallback branches chronologically via `sqlTimestampJulianExpr("timestamp")` / `_sqlite_julian_expr("timestamp")` instead of lexical text sorting.
- Queries containing no alphanumeric tokens (such as `"---"` or `"+++"`) are routed directly to escaped `LIKE` (`hasSearchableTokenRune()` in Go / `any(ch.isalnum() ...)` in Python) because SQLite FTS5 `unicode61` does not tokenize standalone punctuation.
- Literal SQL wildcards (`%`, `_`, `\`) and `chat_jid` filters are escaped through `sqlLikeEscaper` / `_escape_sql_like` with `ESCAPE '\'`.

### Encrypted Backup Tampering & Tar-Slip Defense (`backup.py`)
- Single-byte mutations anywhere in `.tar.bobenc` AES-256-GCM ciphertext or authentication tags fail decryption before extraction starts.
- `safe_members()` enforces `filter="data"` and inspects both `PurePosixPath` and `PureWindowsPath` to reject relative `..`, absolute paths, backslashes `\`, Windows drive prefixes (`C:`), symlinks, hardlinks, and special device entries.
- `verify_staging()` verifies every manifest target resolves strictly inside `staging.resolve()` (`is_relative_to`) and validates `.db` integrity via `PRAGMA integrity_check`.

### Crashed Sidecars & Concurrent SQLite Contention (`bridge_manager.py`, `platform.go`, `paths.py`)
- Malformed or stale `bridge.runtime.json` values (`"pid": "invalid"`, dead PIDs, unreachable loopback ports) are parsed defensively via `_safe_int()`, rejected by `bridge_matches_state()`, and cleaned prior to spawning a new sidecar; `removeUDSSocketFile()` removes orphaned Unix socket paths on startup; `_posix_uid()` guards POSIX UID lookups when service tooling runs on Windows; `pairInTerminal()` exits cleanly on `Ctrl+C`/`SIGINT`; and `--print-config` exposes `store_id`, `log_file`, and `pair_sync_wait` for offline identity inspection.
- Deterministic SQLite handle closing (`ClosingSQLiteConnection`) + `PRAGMA optimize` and `PRAGMA wal_checkpoint(TRUNCATE)` on `MessageStore.Close()` ensures clean backup snapshots, compact WAL frames, and optimized index statistics across concurrent readers and writers.

### High-Throughput Indexes, Pooled IPC & Zero-Gap SSE Replay (`bridge/main.go`, `bridge/extensions.go`, `whatsapp.py`, `server.py`)
- Secondary composite and partial SQLite indexes (`idx_chats_last_message_time`, `idx_messages_chat_timestamp`, `idx_messages_timestamp`, `idx_messages_sender`, `idx_messages_chat_from_me_ts`, `idx_messages_media_type_ts`, `idx_bridge_operations_status_updated`) keep inbox triage, message scans, contact lookups, media queries, and 24/7 operation retention index-backed as stores scale; `checkpointAndOptimizeStore()` periodically checkpoints WAL frames, runs `PRAGMA optimize`, and retires terminal (`sent`/`failed`) operations older than 180 days while preserving `pending`/`ambiguous` blockers indefinitely.
- Media ingestion (`extractMediaDirectPath` / `storeMessageDirectPath`) captures `direct_path` across live, outbound, and history-synced media rows so CDN-rotated or URL-less attachments remain downloadable via `DirectPath`.
- `/api/events/stream` emits monotonic `id: <sequence>` frames backed by `recordAgentEventSeq()` and replays missed `agent_events` rows when reconnecting clients send `Last-Event-ID`, coordinated with `_watch_bridge_events_sse(..., cursor=...)`.
- `_bridge_http_request()` reuses persistent UDS (`httpx.Client`) and TCP keep-alive (`requests.Session` `HTTPAdapter`) pools while preserving standard mock seams and releasing sockets via `reset_bridge_http_clients()`.
- `read_downloaded_media()` reads bounded bytes (`size_bytes`-aware, skipping large multi-hundred-MB binaries) and extracts text safely from compressed UTF-16BE `/FlateDecode` `.pdf` streams (capped against decompression bombs), `.docx`, `.xlsx`, `.pptx` (capped zip member budgets + DTD/entity blocking), `.html`/`.htm`, and folded RFC 5545 `.ics` events using only the Python standard library.
- `_BearerAuthASGI` enforces loopback-only browser `Origin` validation even when `BOB_WHATSAPP_ALLOWED_ORIGINS` is unset.

---

## 3. Reproducing the Chaos & Verification Suites

Run the authoritative synthetic verification gate:
```sh
uv run python scripts/verify-all.py
```

Run Go cross-platform vet + chaos tests directly:
```sh
(cd bridge && CGO_ENABLED=0 go vet ./... && CGO_ENABLED=0 GOOS=windows go vet ./... && CGO_ENABLED=0 go test -count=1 ./...)
```

Run the dedicated Python Murphy chaos suite directly:
```sh
uv run python tests/test_murphy_resilience.py
```

Targeted stress coverage lives in:
- `bridge/reads_test.go` (`TestMurphyFTSPunctuationWildcardsAndChronology`, `TestMurphySafeMediaFilenameAndNilProto`)
- `bridge/extensions_test.go` (`TestSSEResumableLastEventIDAndIndexes`)
- `tests/test_isolation_and_readiness.py` (`test_real_bridge_binary_cli_and_identity` offline compiled Go bridge CLI/identity parity)
- `tests/test_bridge_manager_and_http.py` (default/allowlisted `_BearerAuthASGI` origin defense)
- `tests/test_murphy_resilience.py` (corrupt fail-closed `profile.json`, 10-thread WAL R/W contention + online snapshots, crashed `bridge.runtime.json`, AES-GCM tamper + cross-OS tar-slip/manifest escape, punctuation/wildcard search, persistent HTTP pooling, SSE `Last-Event-ID` cursor replay, and zip-bomb/XXE-safe PDF/Office/HTML/ICS attachment extraction)
