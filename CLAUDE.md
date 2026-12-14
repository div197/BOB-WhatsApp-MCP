# Claude Code Guide — BOB WhatsApp MCP

Follow `@AGENTS.md` in the repository root as the authoritative project and handoff guide.

Key reminders when starting work on any machine:
1. Run `uv run python scripts/verify-all.py` and `(cd bridge && CGO_ENABLED=0 go test -count=1 ./...)` to confirm baseline health using synthetic fixtures only.
2. Keep manual/live testing strictly isolated with `--state-dir` / `BOB_WHATSAPP_HOME` (never touch another running WhatsApp store or share one `whatsapp.db` between two daemons).
3. Never introduce CGO (`CGO_ENABLED=0`), OS-specific hardcodes without fallbacks, or weaken `confirm=true`, single-use drafts, SHA-256 uploads, or non-retry on `ambiguous`.
4. Read [AGENTS.md](AGENTS.md), [docs/README.md](docs/README.md), [CHANGELOG.md](CHANGELOG.md), and [docs/RESILIENCE.md](docs/RESILIENCE.md) for current `0.1.x` engineering state, and keep `AGENTS.md`, `CHANGELOG.md`, and `docs/` synced before every commit/push so the next computer/agent stays up to date.
