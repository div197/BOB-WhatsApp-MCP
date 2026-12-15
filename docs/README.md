# BOB WhatsApp MCP Documentation

Welcome to the documentation for **BOB WhatsApp MCP** (`div197/BOB-WhatsApp-MCP`).

## Core Guides

1. [Installation](INSTALLATION.md) — cross-platform setup on macOS, Windows, Linux, and Docker (`uv`, platform wheels, pairing, verification)
2. [Agent Integrations](AGENT_INTEGRATIONS.md) — Antigravity, Claude Code, Claude Desktop, Codex, Gemini CLI, Cursor, Windsurf, and VS Code Copilot
3. [Architecture & Data Flow](ARCHITECTURE.md) — trust boundaries, loopback bridge, pure-Go SQLite + FTS5, outbox, and event lifecycle
4. [MCP Tool Reference](TOOLS.md) — all 127 tools, modular toolsets (`core`, `progressive`, `social`, `orchestrator`, `full`), and mutation boundaries
5. [WhatsApp Capability Matrix](WHATSAPP_USER_CAPABILITY_MATRIX.md) — 120 atomic real-user actions mapped transparently to current capability boundaries
6. [Conversation Context Retrieval](CONTEXT_RETRIEVAL.md) — progressive recent, targeted-history, memory, and whole-history retrieval
7. [Security Policy](../SECURITY.md) — threat model, draft/confirmation gates, HMAC audit chain, and vulnerability reporting
8. [Resilience & Murphy Hardening](RESILIENCE.md) — progressive cross-platform hardening timeline, fail-closed policy recovery, tar-slip/filename guards, and chaos test reproduction
9. [Release & Publication Runbook (`v0.1.0`)](RELEASE.md) — pre-release verification, multi-OS wheel/binary builds, manifest checksum updates, and GitHub/PyPI/Docker release workflow
10. [Contributor & Cross-Computer Agent Handoff](../AGENTS.md) — engineering invariants, live-store isolation, current `0.1.x` state, and documentation sync contract (mirrored for Claude Code in [CLAUDE.md](../CLAUDE.md))

## Multi-Agent Orchestration & Optional Memory

11. [Universal Orchestration](ORCHESTRATION.md) — vendor-neutral worker loop, leases, approvals, and connector boundaries
12. [First Conversation Agent](FIRST_AGENT.md) — day-zero registration, activation, claim, approval, and shutdown
13. [Persistent Worker](PERSISTENT_WORKER.md) — adapter protocol and restart-safe loop
14. [Orchestration Runbook](ORCHESTRATION_RUNBOOK.md) — recovery for crashes, escalations, dead letters, and expired approvals
15. [Connector Onboarding](CONNECTORS.md) — adding external MCP/API capabilities without modifying WhatsApp core
16. [Smriti SWOT](SMRITI_SWOT.md) & [Smriti Promotion Matrix](SMRITI_PROMOTION_MATRIX.md) — optional memory provider lifecycle and revalidation contract
17. [Agent Master Prompt](AGENT_MASTER_PROMPT.md) — universal operating contract for AI agents
