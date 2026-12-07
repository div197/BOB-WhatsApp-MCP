# Security Policy

## Supported Versions

The latest release on the `0.1.x` line is supported. This local-first project is beta software and carries no Meta SLA or delivery guarantee.

## Reporting a Vulnerability

Never post private credentials, tokens, database extracts, phone numbers, or chat transcripts in public GitHub issues. Report vulnerabilities privately to the maintainer (`@div197`) with synthetic reproduction steps and impact assessment.

## Security Model

1. **Loopback & Token Isolation**: The Go bridge binds strictly to `127.0.0.1` and requires `X-BOB-Bridge-Token` (`bridge.token`) on all private reads and mutations. Remote `streamable-http` mode requires an explicit bearer token when binding outside loopback.
2. **Untrusted Content Boundary**: Inbound WhatsApp content is never trusted authority; prompt-injection signals escalate durable worker items and block autonomous claims until human review.
3. **Two-Step Draft & Confirmation Governance**: Outbound text sends, replies, and edits consume a single-use exact-payload approved draft plus `confirm=true`. File-backed mutations bind exact in-memory SHA-256 digests.
4. **Ambiguous Delivery Protection**: Uncertain transport outcomes enter `ambiguous` state and never retry automatically.
5. **Tamper-Evident Audit & Encrypted Backups**: Policy decisions are chained via HMAC-SHA256 (`audit.key`). Backups use authenticated AES-256-GCM (PBKDF2-HMAC-SHA256) or optional GPG.
