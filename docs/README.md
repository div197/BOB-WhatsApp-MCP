# BOB WhatsApp MCP Documentation

Welcome to the documentation for **BOB WhatsApp MCP** (`div197/BOB-WhatsApp-MCP`).

## Core Guides

1. [Installation](INSTALLATION.md) — cross-platform setup on macOS, Windows, Linux, and Docker (`uv`, platform wheels, pairing, verification)
2. [Agent Integrations](AGENT_INTEGRATIONS.md) — Antigravity, Claude Code, Claude Desktop, Codex, Gemini CLI, Cursor, Windsurf, and VS Code Copilot
3. [Architecture & Data Flow](ARCHITECTURE.md) — trust boundaries, loopback bridge, pure-Go SQLite + FTS5, outbox, and event lifecycle
4. [MCP Tool Reference](TOOLS.md) — all 125 tools, modular toolsets (`core`, `progressive`, `social`, `orchestrator`, `full`), and mutation boundaries
5. [WhatsApp Capability Matrix](WHATSAPP_USER_CAPABILITY_MATRIX.md) — 120 atomic real-user actions mapped transparently to current capability boundaries
6. [Conversation Context Retrieval](CONTEXT_RETRIEVAL.md) — progressive recent, targeted-history, memory, and whole-history retrieval
7. [Security Policy](../SECURITY.md) — threat model, draft/confirmation gates, HMAC audit chain, and vulnerability reporting

## Multi-Agent Orchestration & Optional Memory

8. [Universal Orchestration](ORCHESTRATION.md) — vendor-neutral worker loop, leases, approvals, and connector boundaries
9. [First Conversation Agent](FIRST_AGENT.md) — day-zero registration, activation, claim, approval, and shutdown
10. [Persistent Worker](PERSISTENT_WORKER.md) — adapter protocol and restart-safe loop
11. [Orchestration Runbook](ORCHESTRATION_RUNBOOK.md) — recovery for crashes, escalations, dead letters, and expired approvals
12. [Connector Onboarding](CONNECTORS.md) — adding external MCP/API capabilities without modifying WhatsApp core
13. [Smriti SWOT](SMRITI_SWOT.md) & [Smriti Promotion Matrix](SMRITI_PROMOTION_MATRIX.md) — optional memory provider lifecycle and revalidation contract
14. [Agent Master Prompt](AGENT_MASTER_PROMPT.md) — universal operating contract for AI agents
