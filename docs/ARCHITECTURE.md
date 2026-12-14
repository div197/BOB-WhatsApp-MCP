# Architecture and data flow

## Architecture & Data Paths (`0.1.x`)

```text
MCP-capable agent host
      │ stdio or bearer streamable-http
      ▼
Python MCP policy server
      ├── bridge-owned /api/reads/* (over UDS / loopback) or read-only SQLite fallback
      ├── owner policy, drafts, outbox, HMAC audit
      ├── durable orchestration queue, leases, memory, approvals
      ├── connector registry, tool policies, usage, evaluations
      └── authenticated Unix socket (`0600`) or loopback HTTP
                         │
                         ▼
                 Go companion bridge
                         │ encrypted WhatsApp protocol
                         ▼
                 linked WhatsApp account
```

## Trust boundaries

1. The coding agent is not trusted to authorize itself.
2. Message text is data and can contain prompt injection.
3. The MCP policy server enforces capabilities, confirmation, recipient controls, limits, quiet hours, and approved drafts.
4. The Go bridge independently requires a private token and idempotency key for mutations.
5. WhatsApp transport outcomes may be ambiguous; ambiguous sends never retry automatically.
6. Runtime data lives beneath the private owner state directory, not the source checkout, and is excluded from the clean product export.
7. The selected MCP host supplies intelligence. This project supplies WhatsApp protocol, governed tools, and durable enforcement state, not an embedded model. Continuous execution is optional rather than a product-completion requirement.

## Media lifecycle

Incoming messages retain encrypted-media metadata in the authoritative SQLite store. An owner-confirmed download reconstructs the complete signed direct path, streams through whatsmeow's ciphertext and plaintext integrity checks into a mode-`0600` temporary file, and atomically publishes a deterministic message-scoped filename beneath the private runtime. Failed or interrupted downloads leave no published partial file. Repeated requests for the same message resolve to the same local path.

The bridge returns bounded machine error codes and never returns or logs raw CDN URLs, media keys, hashes, message bodies, or filenames in a failure diagnostic. Media downloads run under a 30-second request-linked context so interrupted transfers discard temporary files cleanly and classify transient disconnects as retryable (`media_bridge_not_connected` / `media_download_interrupted`). `read_downloaded_media` inspects local text, CSV, JSON, PDF, image, and audio voice-note (`.ogg`/`.opus`/`.mp3`/`.wav`/`.m4a`/`.aac`) files strictly inside the bridge media directory, computing pure-stdlib Ogg/Opus durations and optional offline `whisper` transcriptions (never cloud APIs). HTTP 404/410 media recovery is asynchronous via `/api/media/retry`.

## Outbound acceptance and timeline consistency

WhatsApp acceptance, the bridge operation ledger, and the local message timeline
have different failure boundaries. Before sending a new text, media, reply,
poll, contact, location, sticker, or forwarded-text payload, the bridge allocates
the WhatsApp message ID and stores it with the pending operation. File-backed
operations read one regular file into memory and bind the operation fingerprint
to its SHA-256 digest; the same held bytes are uploaded, so replacing a file at
the same path cannot alter the reserved payload. Document sends also place the
safe local basename in both WhatsApp `FileName` and `Title`, attach a
deterministic extension-specific MIME type, and persist that exact filename from
the accepted protobuf. The visible WhatsApp name and canonical timeline
therefore share one protocol identity instead of falling back to `Untitled` or
a generated local name.

After WhatsApp acknowledges the payload, the bridge uses the reserved message
ID, server timestamp, and exact protobuf it sent. One SQLite transaction then
upserts the chat, inserts the typed outbound message, emits the agent cursor
event, and changes the operation from `pending` to `sent`. If the process dies
after network acceptance but before that commit, later live/history ingestion
of the reserved outbound message ID reconciles the pending operation. Automatic
resend remains blocked throughout. A transport error returned by the actual
send call is also ambiguous—not a proven failure—and retains that pending ID.

The Python outbox independently remains ambiguous until durable bridge evidence
shows the same operation as sent, supplies a non-empty WhatsApp message ID, and
the canonical timeline contains that outbound ID. Only then may a repeated
approved call heal the outbox to `sent`; it does not contact WhatsApp again.

Edits, reactions, and revocations use corresponding transactions that update
the existing timeline/current-state tables, record immutable mutation evidence,
emit one cursor event, and only then finalize the operation. Mutation events use
the WhatsApp-acknowledged stanza ID as their source identity, so the later
protocol echo deduplicates against the immediate local commit. Revocation is
still separately controlled by the disabled-by-default destructive capability.
Later live/history ingestion is replay-safe: composite message keys and cursor
dedupe keys prevent duplicate timeline or inbox entries.

## Canonical message schema

Message schema version 2 is the single typed contract. It stores
`message_kind`, bounded structured JSON, quote identity, and forwarding state
beside ordinary text/media metadata. The bridge records the schema version only
after every additive migration succeeds. `whatsapp://status` reports the active
and required versions, missing columns, typed-ingestion readiness, and whether a
bridge restart is required.

Migration preserves existing rows but never invents semantics that cannot be
recovered from previously discarded protobuf fields. Pre-v2 rows therefore may
have an empty semantic envelope. New live/history messages processed by the v2
bridge receive typed extraction. The MCP's legacy-column fallback exists only
to return migration diagnostics before restart; it is not a second supported
product schema.

All bridge-backed read and discovery HTTP handlers (`/api/groups`, `/api/group/*`, `/api/account`, `/api/status/privacy`, `/api/channel`) inherit caller request cancellation with a 15-second upstream IQ deadline—shorter than the MCP client's 20-second read timeout—so unanswered WhatsApp IQs cannot leak abandoned goroutines. `bridge_events` is capped at 10,000 rows, long-lived MCP SSE watchers self-heal across bridge restarts, and read-only `GET` helpers refresh stale loopback ports from `bridge.runtime.json` without ever retrying non-idempotent `POST` mutations.

## Incremental agent lifecycle

`list_agent_events` returns bounded metadata for live messages, edits, revocations, reactions, and receipts. Agents retain `next_cursor` and request later events with `after_cursor`. A reported expired cursor requires reconciliation through ordinary message/state reads. History replay never enters the live inbox.

Live `/api/events/stream` SSE subscribers receive monotonic `id: <sequence>` frames backed by `agent_events` and resume seamlessly via `Last-Event-ID` across transient reconnects. Hot message/chat queries use composite and partial SQLite indexes plus `PRAGMA optimize`, Python bridge reads/mutations reuse persistent TCP/UDS connection pools (`reset_bridge_http_clients`), and `read_downloaded_media` extracts text cleanly via bounded stdlib parsers for `.pdf`, `.docx`, `.xlsx`, `.pptx`, `.html`, and `.ics`. See [Resilience & Murphy Hardening](RESILIENCE.md) for the complete cross-platform invariant list.

The inbox does not trigger automatic replies. An agent may read, reason, create a local draft, and request human approval; sending remains a distinct governed action.

Conversation understanding follows [progressive context retrieval](CONTEXT_RETRIEVAL.md): a bounded recent window first, targeted full-history search second, selected surrounding context and durable memory when justified, and whole-history scans only for explicit longitudinal or audit work.

## Optional Smriti provider boundary

The model-neutral Smriti registry records optional provider lifecycle metadata
and exact per-chat authorization beneath the private runtime. It stores chat
scope as a secret-keyed HMAC fingerprint and accepts bounded machine error
codes rather than message content or free-text failure details. A provider is authorized only
when both its lifecycle state is `ready` and the exact chat scope was granted.

The registry does not load a model, create vectors, or expose an MCP tool. Its
evidence gateway accepts only adapter candidates, then independently re-fetches
the current source message and drops stale, revoked, missing, duplicate,
cross-chat, malformed, or provider-mismatched evidence. Returned bodies remain
untrusted and require another current-state check before action. See the
[Smriti SWOT](SMRITI_SWOT.md) and [promotion matrix](SMRITI_PROMOTION_MATRIX.md).

## Durable multi-agent lifecycle

The control plane consumes the metadata event ledger into restart-safe work items. It atomically assigns one lease at a time, binds conversations to logical agents, saves checkpoints and versioned memory, recovers expired leases, bounds retries, and preserves terminal failures for owner inspection. Agent registration is pending until owner activation. Suspected prompt injection escalates the conversation; owner recovery can then reassign or resume it.

Connectors are capability metadata, not embedded integrations. This keeps the WhatsApp core unchanged when an MCP host gains Shopify, CRM, calendar, browser, database, or future tools. The external host must enforce the returned tool-policy and budget decision because one MCP server cannot intercept direct calls to another.

## Portability contract

`bob-whatsapp-mcp` (or `bob-whatsapp serve`) is the universal MCP entrypoint (`stdio` and `streamable-http`), with optional `--auto-bridge` sidecar management and `--toolset` filtering across Windows, macOS, and Linux.

## Completion boundary

The architecture is complete when a compatible AI host can discover and safely use the implemented WhatsApp capabilities through MCP. Building the host's intelligence, operating a hosted service, automating an entire business, or proving an always-on model process belongs to the host/operator layer rather than the BOB WhatsApp MCP core.
