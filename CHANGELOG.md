# Changelog

## 0.1.0 — Foundation Cross-Platform Release

- Initialized clean public-ready `BOB-WhatsApp-MCP` architecture extracted without personal data or private git history.
- Migrated Go bridge from CGO `mattn/go-sqlite3` to pure-Go `modernc.org/sqlite` (`CGO_ENABLED=0`) with built-in FTS5 support and cross-OS SQLite URI DSNs.
- Added configurable bridge `--store-dir`, `--port` (including ephemeral `0`), `--runtime-file`, `--token-file`, `--proxy`, `--qr-web` (localhost PNG QR page), and OS-aware companion labels.
- Built cross-platform `bob-whatsapp` / `bob-whatsapp-mcp` Python package with OS-native state directories (`%LOCALAPPDATA%`, `~/Library/Application Support`, `$XDG_STATE_HOME`), auto-managed bridge sidecar, native OS service installers (`launchd`, `systemd --user`, Windows Task Scheduler), and multi-client `setup` adapters (Antigravity, Claude Code, Claude Desktop, Codex, Gemini CLI, Cursor, Windsurf, VS Code).
- Added modular MCP toolsets (`core` 28, `progressive` 12 lazy-discovery, `social` 90, `orchestrator` 61, `full` 125) and dual transports (`stdio` + bearer-authenticated `streamable-http` with Origin verification).
- Added bridge-owned SQLite read gateway (`/api/reads/*`), optional token-authenticated Unix domain socket IPC (`--uds`, `BOB_WHATSAPP_USE_UDS=1`), normalized `contact_identities` graph (`resolve_contact_identity`), and bridge CLI introspection (`--version`, `--help`, `--print-config`, `whatsmeow` protocol build diagnostics).
- Added MCP `2026-07-28` enhancements: RFC 6570 Resource Templates (`whatsapp://chat/{chat_jid}`, `whatsapp://message/{chat_jid}/{message_id}`, `whatsapp://poll/{chat_jid}/{poll_message_id}`), `@mcp.completion()` JID/agent autocomplete, progress reporting, and real-time Go SSE (`/api/events/stream`) -> `InMemorySubscriptionBus` push notifications.
- Added asynchronous expired-media retry (`request_media_retry` / `*events.MediaRetry`), poll vote tally aggregation (`get_poll_results`), `delete_message_for_me`, `forward_media_message`, `send_group_event`, and `post_text_status`.
- Added cross-platform secret store (`secrets_store.py` supporting Windows DPAPI, macOS Keychain, Linux `secret-tool`, and chmod-`0600` fallback), active local hybrid BM25+trigram Smriti memory engine (`smriti_engine.py` verified via `SmritiGateway`), and offline packager (`scripts/release-local.py` + `packaging/` Homebrew & WinGet manifests).
- Added built-in AES-256-GCM encrypted backup/restore (with optional GPG), LID-to-PN chat unification, and iOS/Android `.zip`/`.txt` WhatsApp export importer.
- Added cross-platform verification gate (`scripts/verify-all.py`), 6-target CGO-free Go build matrix, PEP 425 wheel builder (`--verify`), installers (`install.sh` / `install.ps1`), Dockerfiles, and `server.json` MCP Registry manifest.
