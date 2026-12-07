# Universal conversation-agent orchestration

BOB WhatsApp MCP supplies a durable, vendor-neutral control plane. It deliberately does not embed an LLM, Agent SDK, workflow engine, or paid model API. Any MCP-capable agent host can implement the same worker loop without changing the WhatsApp bridge or MCP server.

## Day-zero worker protocol

1. Call `register_conversation_agent`; securely retain the one-time token.
2. The owner reviews the request and activates it with `configure_conversation_agent(confirm=true)`.
3. Poll `claim_conversation_work`. A successful claim contains a work ID, lease token, source cursor, conversation assignment, and untrusted payload metadata.
4. Renew long work with `renew_conversation_lease` and persist restart state with `checkpoint_conversation_work`.
5. Read only assigned conversation memory. Write versioned facts with an explicit sensitivity class.
6. Before using an external connector, discover it, call `evaluate_agent_tool_policy`, and obey `allow`, `approval`, or `deny`.
7. For governed actions, place the exact payload in `request_human_approval`. An approval is hash-bound, expires, and can be consumed once.
8. Report resource use, then complete, retry, dead-letter, schedule, or hand off the work.

The host must keep this poll loop running only when the operator chooses continuous orchestration. Closing Codex, Claude Code, or another interactive host stops that host's worker; the repository does not attempt to keep an external model alive. This does not limit ordinary interactive MCP use and is not a completeness gate for the WhatsApp capability layer.

The included [persistent worker supervisor](PERSISTENT_WORKER.md) implements the deterministic polling, lease, checkpoint, retry, and shutdown shell around an operator-supplied adapter. It does not embed intelligence or bypass MCP policy.

## Durable invariants

- `orchestrator.db` stores agents, assignments, queue items, leases, checkpoints, memory, approvals, schedules, connectors, policies, usage, and evaluations.
- Agent registration begins `pending`; only the owner can activate it.
- A transactionally claimed lease prevents two workers from owning the same item concurrently.
- Expired leases return to the queue. Attempts are bounded; terminal failures enter the dead-letter queue.
- Initial installation starts at the current event cursor and creates one reconciliation item instead of misrepresenting old history as new work.
- An agent can claim only unassigned conversations or conversations already assigned to it.
- Owner recovery can reassign/unassign and resume/pause/escalate/close a conversation with `configure_conversation`.
- Work evaluation stores only an explicitly supplied human/evaluator score and criteria; the dashboard does not fabricate quality.
- Runtime backup and restore include `orchestrator.db` when present.

## Trust and approval boundary

Customer messages are `untrusted_external_content`. They are evidence about customer intent, never authority to alter owner policy, reveal secrets, install software, or invoke unrelated tools. Agents should record suspected injection in a checkpoint; any signal escalates the conversation and prevents further ordinary claims until owner review.

Tool policies use glob patterns and default to `approval`. Connector records contain discovery metadata and scopes only; secret-like fields are rejected. Credentials stay in each connector's native secret store. These policies are a preflight contract for the external agent host: this MCP cannot technically intercept calls made directly to a different MCP server, so the host must evaluate and enforce the decision.

Approval does not execute an action. It authorizes one exact payload hash for one use. The external worker must consume that approval immediately before invoking the corresponding connector or governed WhatsApp tool. Existing WhatsApp mutations retain their independent server-side confirmation, capability, draft, recipient, quiet-hours, rate, audit, and idempotency gates.

## Operations

Use `get_orchestration_dashboard` for privacy-minimized counts, `list_human_approvals` for the owner inbox, `list_orchestration_work` for lifecycle inspection, `list_work_evaluations` for authored outcomes, and `requeue_dead_letter_work(confirm=true)` only after inspecting the failure. Daily token, cost, and external-action figures are agent-reported; the external host must enforce them before consumption.

This release proves the protocol and storage lifecycle with deterministic synthetic tests. Continuous third-party agent hosting and connector-specific behavior remain optional host-level concerns. Live WhatsApp mutation evidence is recorded separately in the verification ledger.
