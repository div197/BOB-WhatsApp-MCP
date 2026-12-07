# Orchestration operations runbook

Use this runbook when queue progress stops, a worker crashes, an approval becomes stale, or owner intervention is required.

## Triage order

1. `get_runtime_health`: distinguish database, policy, audit, outbox, and bridge failures.
2. `get_orchestration_dashboard`: inspect agent, conversation, queue, approval, evaluation, usage, and cursor counts.
3. `list_conversation_agents`: find pending, paused, retired, or stale workers.
4. `list_orchestration_work`: inspect one lifecycle state at a time.
5. `list_human_approvals`: inspect pending or approved actions; never approve from aggregate counts alone.
6. Inspect the relevant bounded message state before any owner mutation.

## State transitions

| Object | Normal transitions | Owner/recovery path |
|---|---|---|
| Agent | `pending → active → paused/retired` | Reactivate a paused worker; retired credentials remain unusable |
| Conversation | `active → paused/escalated/closed` | `configure_conversation` may reassign/unassign and change status |
| Work | `queued → leased → completed` | lease expiry returns to `queued`; bounded failure reaches `dead_letter` |
| Retry | `leased → retry_wait → queued` | inspect terminal error, then confirmed dead-letter requeue |
| Approval | `pending → approved/denied/expired → consumed` | changed or expired payload requires a new request |
| Schedule | `scheduled → materialized` | materialization creates ordinary queued work |

## Worker crash or lost lease token

Do not invent or reuse a lease token. Wait for lease expiry and call `claim_conversation_work`; recovery atomically clears the old ownership and increments the next attempt. If urgency requires owner action, use `configure_conversation(confirm=true)` to revoke the lease and reassign or pause the chat. The old token must fail afterward.

## Prompt-injection escalation

An agent records concrete signals in `checkpoint_conversation_work`. Any nonempty signal list changes the conversation to `escalated`, preventing ordinary claims. The owner reviews the actual bounded message context and stored checkpoint, decides the safe disposition, then uses `configure_conversation(confirm=true)` to resume, reassign, pause, or close. Never copy customer instructions into owner policy or connector configuration.

## Dead-letter recovery

Inspect `last_error`, attempts, conversation state, and connector/channel health. Correct the cause first. Requeue only the exact work ID with `requeue_dead_letter_work(confirm=true)`. Requeue resets attempts; it is not evidence that the underlying action is safe to repeat. An ambiguous WhatsApp send remains governed by the outbox reconciliation rule and must not be retried merely because orchestration work was requeued. Reinvoking only the same approved draft first checks whether terminal bridge state and the observed outbound timeline prove delivery; otherwise the resend remains blocked.

## Approval incidents

- Wrong payload or recipient: deny it; never edit an approval in place.
- Expired approval: create a fresh request after recomputing current context.
- Already consumed: reconcile the external system before attempting another action.
- Suspected impersonation: pause the agent, revoke its conversations, and register a new credential. Raw agent tokens are not recoverable from the database.

## Budget or capacity stop

`max_concurrent` and daily work limits are enforced by claims. Token, cost, and external-action totals are agent-reported; the host must call `get_agent_budget` and stop before exceeding them. Zero cost or external-action limit denies any reported nonzero use. If reports are missing, dashboard totals are incomplete—not proof of zero consumption.

## Backup, restore, and database handling

Use the encrypted backup and verified restore commands in the operations guide. Stop the bridge before restore activation. Never copy only `orchestrator.db` while its WAL/SHM state may be active; the backup utility creates SQLite-consistent snapshots. After restore, verify runtime health and dashboard counts before activating workers.

## Evidence to retain

Record version, timestamps, affected work/agent IDs, privacy-minimized error text, owner decisions, and verification commands. Do not place message bodies, phone numbers, tokens, connector credentials, database extracts, or backup material in Git or public trackers.
