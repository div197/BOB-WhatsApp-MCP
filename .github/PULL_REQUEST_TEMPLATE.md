## Summary

- What does this PR change and why?

## Pre-Submission Checklist

- [ ] Keeps `CGO_ENABLED=0` compatibility in `bridge/` (`modernc.org/sqlite`)
- [ ] Preserves fail-closed gates (`confirm=true`, single-use exact-payload drafts, SHA-256 uploads, non-retry on `ambiguous`)
- [ ] Adds synthetic-only tests under `tests/` (zero real phone numbers, JIDs, keys, or chat data)
- [ ] Ran `uv run python scripts/verify-all.py` and verified macOS/Windows/Linux `go vet ./...`
- [ ] Updated `CHANGELOG.md` and `docs/` where behavior changed
