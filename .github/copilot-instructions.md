# GitHub Copilot Instructions — BOB WhatsApp MCP

Read `AGENTS.md` and `docs/README.md` before editing code or docs.

- **Pure-Go Bridge (`bridge/`)**: Build/test with `CGO_ENABLED=0` (`modernc.org/sqlite`, zero CGO). Always run `gofmt`, `go vet ./...`, `GOOS=windows go vet ./...`, and `go test -count=1 ./...`.
- **Python MCP Server (`src/bob_whatsapp_mcp/`)**: Keep all tools fail-closed (`confirm=true`, single-use exact-payload approved drafts, SHA-256 uploads, non-retry on `ambiguous`). Use `connect_sqlite` / `ClosingSQLiteConnection` for SQLite handle safety on Windows.
- **Verification**: Keep tests synthetic (`tests/test_*.py`), run `uv run python scripts/verify-all.py` after every change, and update `CHANGELOG.md`, `AGENTS.md`, and `docs/` before pushing.
