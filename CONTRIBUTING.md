# Contributing to BOB WhatsApp MCP

We welcome contributions across Go, Python, packaging, documentation, and testing!

## Local Verification Gate

Before opening a pull request, run the full cross-platform verification gate:

```sh
uv sync
uv run python scripts/verify-all.py
```

All PRs must:
- Keep `CGO_ENABLED=0` compatibility in `bridge/` (`modernc.org/sqlite`).
- Keep tests 100% synthetic (no real phone numbers, JIDs, keys, tokens, or personal chat exports).
- Maintain parity across **Windows, macOS, and Linux** (`Path.as_uri()`, `filepath.ToSlash`, no POSIX-only runtime assumptions).
- Update `docs/` when adding tools, flags, or safety rules.
