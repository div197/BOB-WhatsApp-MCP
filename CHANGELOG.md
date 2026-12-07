# Changelog

## 0.1.0 — Foundation Cross-Platform Release

- Initialized clean public-ready `BOB-WhatsApp-MCP` architecture extracted without personal data or private git history.
- Migrated Go bridge from CGO `mattn/go-sqlite3` to pure-Go `modernc.org/sqlite` (`CGO_ENABLED=0`) with built-in FTS5 support and cross-OS SQLite URI DSNs.
- Added configurable bridge `--store-dir`, `--port` (including ephemeral `0`), `--runtime-file`, `--token-file`, `--proxy`, `--qr-web` (localhost PNG QR page), and OS-aware companion labels.
- Built cross-platform `bob-whatsapp` / `bob-whatsapp-mcp` Python package with OS-native state directories (`%LOCALAPPDATA%`, `~/Library/Application Support`, `$XDG_STATE_HOME`), auto-managed bridge sidecar, native OS service installers (`launchd`, `systemd --user`, Windows Task Scheduler), and multi-client `setup` adapters (Antigravity, Claude Code, Claude Desktop, Codex, Gemini CLI, Cursor, Windsurf, VS Code).
- Added modular MCP toolsets (`core` 26, `social` 83, `orchestrator` 57, `full` 114) and dual transports (`stdio` + bearer-protected `streamable-http`).
- Added built-in AES-256-GCM encrypted backup/restore (with optional GPG), LID-to-PN chat unification, and iOS/Android `.zip`/`.txt` WhatsApp export importer.
- Added cross-platform verification gate (`scripts/verify-all.py`), 6-target CGO-free Go build matrix, PEP 425 wheel builder, installers (`install.sh` / `install.ps1`), Dockerfiles, and `server.json` MCP Registry manifest.
