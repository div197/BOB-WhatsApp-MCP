# Smriti temporary-to-stable promotion matrix

Checked at: 2026-08-16 Asia/Kolkata

> **0.1.0 Release Note:** The registry/gateway substrate below promoted cleanly into `0.1.0`, joined by the shipped zero-dependency local BM25 + character-trigram engine (`src/bob_whatsapp_mcp/smriti_engine.py`, `index_chat_memory` / `search_chat_memory`, `bob-whatsapp smriti`) while keeping model-specific downloads out of core dependencies.

Private research beneath the operator runtime remains evidence, not distributable source. This matrix records what each research class taught the stable product and prevents future work from either losing proven mechanisms or copying private/machine-specific artifacts blindly.

| Private research class | Proven value | Stable disposition | Remaining gate |
|---|---|---|---|
| Per-message semantic pilot | Local multilingual similarity, exact source/model fingerprints | Redesign behind model-neutral adapter | Portable adapter and broader evaluation |
| Immutable-generation provider | Candidate verification and atomic activation | Semantics retained in lifecycle contract | Portable generation manager and install proof |
| Incremental event provider | Cursor resume, edit replacement, revoke deletion, reconciliation | Semantics specified; implementation remains private | Port behind adapter with source-event tests |
| Lifecycle recovery prototype | Cross-process leases, WAL-safe replacement, expiry rebuild | Registry state model promoted | Durable supervisor and recovery telemetry |
| Dual Smriti packet | Bounded relationship and optional corpus evidence | Redesign as token-aware evidence envelope | Hybrid ranking, episode expansion, token budgets |
| Gita corpus experiment | Generic local corpus retrieval and commentary/translation failure evidence | Retain as operator opt-in research | Generic corpus registry; never universal default |
| Two authorized conversation indexes | Scale contrast and qualitative failure discovery | Never publish; derived runtime data only | Reproducible local rebuild for each operator |
| Scientific protocol and automatic evaluation | Falsification, adjacency and held-out evaluation direction | Preserve as research doctrine and SWOT gates | Larger blinded relevance evaluation |
| Failure-injection suites | Atomicity, replay, expiry and stale-state proof | Patterns promoted into deterministic stable tests | Clean-machine and long-running soak proof |
| Research checkpoints | Restart-safe claim boundaries | Summarized in maintained documentation | Continue appending evidence privately |

## Stable components now promoted

### Lifecycle and authorization registry

`smriti_registry.py` provides model-neutral provider identity, strict lifecycle transitions, owner-only storage, private-root confinement, secret-keyed exact chat scope, generation/cursor telemetry, and bounded machine error codes.

### Evidence gateway contract

`smriti_contract.py` treats adapter output only as candidate message IDs, scores, and content digests. It independently enforces registry readiness, exact chat authorization, adapter identity, result bounds, finite scores, deduplication, current source re-fetch, revocation filtering, and digest freshness. Returned bodies are current authoritative evidence but remain `untrusted_content=true` and require a final recheck before action.

## Intentionally not promoted

- Personal messages, contact identifiers, relationship labels, vectors, indexes, model caches, and absolute paths.
- A mandatory Ollama, EmbeddingGemma, cloud-model, vector-database, or Agent SDK dependency.
- Gita or any worldview-specific corpus as a universal product default.
- Retrieval-quality claims beyond the documented small diagnostics.
- Semantic MCP tools before portable provider operation and complete result-policy proof.

## Next implementation sequence

1. Add a portable adapter interface test kit.
2. Port atomic full-build and incremental event consumption to the adapter boundary.
3. Add FTS/vector hybrid and episode retrieval with abstention.
4. Prove optional install, migration, backup/export, rebuild and uninstall.
5. Add read-only MCP status/search tools with the exact evidence envelope.
6. Restart each supported host and execute live discovery plus authorized retrieval proof.
