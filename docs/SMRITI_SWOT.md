# Smriti engineering SWOT and promotion boundary

Checked at: 2026-08-16 Asia/Kolkata

> **0.1.0 Release Note:** Following this `2026-08-16` promotion assessment, BOB WhatsApp MCP shipped the zero-dependency hybrid BM25 + character-trigram engine (`src/bob_whatsapp_mcp/smriti_engine.py`, MCP tools `index_chat_memory` / `search_chat_memory`, CLI `bob-whatsapp smriti`) operating strictly behind `SmritiRegistry` + `SmritiGateway` with live source re-fetch, SHA-256 verification, and `untrusted_content=true`. External neural embedding vectors remain optional rather than a required dependency.

Smriti is the optional local memory-provider direction for BOB WhatsApp MCP. It helps an external intelligent agent retrieve evidence from long conversation history without making the WhatsApp core itself intelligent. The stable product currently contains the model-neutral lifecycle/authorization registry and evidence gateway contract; semantic indexing and retrieval remain experimental and are not MCP tools.

## Strengths

- The authoritative WhatsApp store preserves message IDs, current edit/revocation state, timestamps, media metadata, and a bounded cursor ledger.
- The MCP layer treats customer text as untrusted evidence and separates reads, drafts, approvals, and mutations.
- Local SQLite, explicit runtime directories, encrypted backup, clean export, and idempotent operations provide a strong substrate for optional derived memory.
- Private experiments proved source/model fingerprinting, immutable generations, atomic activation, incremental edit/revoke handling, crash recovery, exact reconciliation, and useful multilingual semantic retrieval.
- The stable registry is model-neutral. EmbeddingGemma through Ollama can be one adapter without becoming a mandatory product dependency.

## Weaknesses

- Per-message similarity does not reliably represent dialogue episodes, chronology, identity, negation, or changing intent.
- The private implementation still uses brute-force scans, character budgets, full rebuild batches, and machine-specific adapter paths.
- Retrieval evidence is small: one 12-anchor Gita diagnostic and two authorized relationship corpora do not establish universal quality.
- Media meaning, imported-transcript provenance, original speaker/time recovery, and multilingual OCR/transcription are incomplete.
- The stable registry and gateway intentionally do not index or expose an MCP tool.

## Opportunities

- Hybrid FTS5/vector retrieval can combine exact facts with semantic recall.
- Episode construction can preserve turns and surrounding evidence instead of returning isolated messages.
- Token-aware packets with source IDs can reduce agent context cost while allowing exact re-fetch before action.
- A generic adapter can support local Ollama, another local runtime, or an owner-selected remote provider without changing WhatsApp transport.
- Derived indexes can remain disposable and reproducible from operator-owned evidence.

## Threats

- Customer messages can contain prompt injection; similarity does not make retrieved text trustworthy.
- A similar private message may still be unauthorized for the current agent or conversation.
- Stale vectors after edits or revocations can produce incorrect or privacy-violating recall.
- Model changes can silently alter ranking unless exact identity and representation versions are bound.
- Unofficial-protocol interruption can stop new evidence capture independently of Smriti correctness.
- Retrieval scores are not truth, relationship importance, intent, or next-token prediction.

## Stable promotion decision

Promote only the universal control substrate now: model-neutral provider metadata, strict lifecycle transitions, private-root path confinement, exact per-chat authorization through secret-keyed HMAC fingerprints, bounded machine error codes, candidate-only adapters, authoritative source revalidation, deterministic tests, and clean-export coverage.

Do not expose semantic search through MCP until result envelopes carry source IDs, chat scope, current-state verification, `untrusted_content=true`, provider/model provenance, and explicit degraded/unavailable state. The agent must re-fetch exact current evidence before drafting or acting.

## Next engineering gates

1. Define the provider adapter and portable installer without a mandatory model dependency.
2. Port the proven atomic/incremental engine behind that interface.
3. Add hybrid retrieval and episode construction with held-out evaluation.
4. Add authorization and trust annotations to every result.
5. Prove installation, migration, backup/export, rebuild, uninstall, and clean-machine behavior.
6. Only then add optional MCP tools and require a host restart for discovery testing.
