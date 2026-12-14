# MCP tool reference

The full server profile exposes 127 tools (`core` 30, `progressive` 14 lazy-discovery, `social` 92, `orchestrator` 63, `full` 127) alongside MCP `2026-07-28` resource templates (`whatsapp://chat/{chat_jid}`, `whatsapp://message/{chat_jid}/{message_id}`, `whatsapp://poll/{chat_jid}/{poll_message_id}`), argument completions, and SSE-driven `subscriptions/listen` updates. Tool annotations communicate intent to compatible hosts; server-side policy remains authoritative.

This reference documents contracts, not proof level. Consult the
[capability matrix](WHATSAPP_USER_CAPABILITY_MATRIX.md) for `PROVEN` versus
`IMPLEMENTED` status and operational boundaries. A normal negative result—such as no Business
profile or no pending join requests—is a successful read, not a transport
failure.

Legacy contact, chat, message, interaction, and context reads return explicit dictionaries with a `success` field and named data fields instead of internal Python objects or presentation text.

## Runtime and local control

| Tool | Purpose | Mutation boundary |
|---|---|---|
| `get_runtime_health` | Policy, audit, outbox, database, and bridge diagnostics | Read only |
| `discover_whatsapp_tools` | Lazily search cataloged tool summaries and schemas (`progressive`/`full`) | Read only |
| `invoke_governed_tool` | Invoke any cataloged tool through full validation and `confirm=true` gates | Matches target tool (`destructiveHint=true`) |
| `create_message_draft` | Create a local proposed text message | Local write |
| `list_message_drafts` | Inspect draft and delivery state | Read only |
| `approve_message_draft` | Approve one exact local draft | Local write plus confirmation |

## Local WhatsApp evidence

| Tool | Purpose |
|---|---|
| `search_contacts` | Find locally stored contacts and synced phonebook identity aliases |
| `resolve_contact_identity` | Resolve phone numbers, `@lid`, `@username`, and BSUID aliases across `contact_identities` |
| `list_messages` | Query matching messages with pagination and resolved `sender_name`; optional overlapping context is deduplicated by exact chat/message identity |
| `list_chats` | Query chats and optional last-message metadata |
| `get_pending_replies` | Return bounded active DMs and groups waiting on a reply (newest message is inbound; broadcasts/newsletters excluded) |
| `get_chat` | Inspect one chat |
| `get_direct_chat_by_contact` | Resolve a direct chat from a contact identifier |
| `get_contact_chats` | List chats involving a contact |
| `get_last_interaction` | Retrieve the most recent interaction |
| `get_message_context` | Retrieve bounded context around one message; accepts exact chat identity when required to resolve ambiguity |
| `get_message_state` | Reconcile edits, revocation, reactions, receipts, and outbound identity |
| `list_agent_events` | Consume new live event metadata with a cursor |
| `search_historical_messages` | Search the configured local FTS index |
| `read_downloaded_media` | Safely inspect a previously downloaded text, CSV, JSON, PDF, DOCX, XLSX, PPTX, HTML, ICS, image, or audio voice-note attachment confined within the bridge media store (with optional bounded `include_audio_base64` and local offline transcription) |

## Bridge-backed read

| Tool | Purpose |
|---|---|
| `get_group_info` | Retrieve current group metadata from the linked channel |
| `list_joined_groups` | Retrieve current joined groups |
| `get_group_invite_link` | Read the current invite link for an administered group |
| `inspect_group_invite_link` | Inspect invite metadata without joining |
| `list_group_join_requests` | List pending membership requests |
| `list_community_groups` | List groups linked beneath a community |

## Confirmed WhatsApp mutations

| Tool | Purpose | Additional boundary |
|---|---|---|
| `send_message` | Send exact approved text | Approved single-use draft and idempotency key |
| `send_file` | Send local media/document (with optional caption and `~` expansion) | Stable operation ID; exact bytes plus safe basename are bound, and documents carry protocol filename/title with deterministic MIME metadata |
| `send_audio_message` | Send voice/audio media | Stable operation ID |
| `download_media` | Download and cryptographically verify message media locally | Owner confirmation, message-scoped private storage, atomic publication, and machine-readable failure code |
| `request_media_retry` | Request encrypted phone re-upload for expired (404/410) media | Owner confirmation and stable operation ID |
| `react_to_message` | Add or remove a reaction with governed target reconciliation | Owner confirmation and stable operation ID |
| `set_presence` | Set composing/recording presence | Owner confirmation |
| `mark_as_read` | Send read receipts | Owner confirmation |
| `request_history_sync` | Request older history from the primary phone | Owner confirmation |
| `revoke_message` | Delete a sent message for everyone with a stable operation ID and reconciled outcome | Destructive capability plus confirmation |
| `delete_message_for_me` | Delete one stored message locally across the owner's linked devices via app-state sync | Destructive capability, confirmation, and stable operation ID |
| `reply_to_message` | Send exact approved text as a native reply to one message | Approved single-use draft, exact quoted identity, and idempotency |
| `edit_message` | Replace text in one previously sent message | Approved single-use draft and idempotency |
| `star_message` | Star or unstar one exact message across linked devices | Owner confirmation and stable operation ID |
| `archive_chat` | Archive or unarchive a chat across linked devices | Owner confirmation and stable operation ID |
| `pin_chat` | Pin or unpin a chat across linked devices | Owner confirmation and stable operation ID |
| `mute_chat` | Mute indefinitely/temporarily or unmute a chat across linked devices | Owner confirmation, bounded duration, and stable operation ID |

No tool automatically replies, forwards unread messages, or converts an inbound event into an outbound mutation. Native replies still require an exact approved draft and explicit owner confirmation.

## Rich messages

| Tool | Purpose | Boundary |
|---|---|---|
| `send_poll` | Create a poll with 2–12 unique options | Confirmation, bounded text, selectable-count validation, and stable operation ID |
| `vote_in_poll` | Submit encrypted selections against one stored poll | Confirmation, exact poll chat/message/sender identity, locally retained poll secret, and stable operation ID |
| `get_poll_results` | Aggregate decrypted poll option tallies and latest voter selections | Read only; marks payload `untrusted_content` |
| `send_contact_card` | Send one bounded vCard contact | Confirmation, structurally bounded vCard, and stable operation ID |
| `send_location` | Send a static latitude/longitude with optional name/address | Confirmation, coordinate and text bounds, and stable operation ID; not live location |
| `send_sticker` | Upload and send a WebP sticker | Confirmation, absolute regular WebP file of at most 1 MiB, and stable operation ID |
| `send_group_event` | Send a native WhatsApp calendar event invitation | Confirmation, bounded name/timespan, and stable operation ID |
| `forward_text_message` | Re-send governed stored text with native forwarded metadata | Confirmation, exact source identity, and stable operation ID |
| `forward_media_message` | Forward governed image/video/audio/document/sticker media | Confirmation, exact source identity, and stable operation ID |

All ordinary message reads expose a typed semantic envelope: `message_kind`,
bounded `structured_data`, quote identity, and forwarding metadata. Live poll
updates are decrypted when the linked-device secret is available and selections
are resolved against stored poll options (`get_poll_results` aggregates latest
decrypted votes per voter); historical updates truthfully remain `decrypted: false`
when that evidence is unavailable. Forwarding reads the current governed local
message and rejects missing or deleted content.

`whatsapp://status` is the migration gate. Schema version 2 is canonical; old
databases remain readable only to make restart/migration diagnostics available,
not as a second supported semantic mode.

## Channels

| Tool | Purpose | Boundary |
|---|---|---|
| `list_followed_channels` | List bounded metadata for followed Channels | Read only; signed picture URLs and raw protocol objects omitted |
| `get_channel_info` | Read one followed Channel | Read only; exact Channel JID |
| `inspect_channel_invite` | Inspect an invite without following | Read only; bounded invite input |
| `list_channel_messages` | Page through up to 100 Channel posts | Read only; bounded count and server cursor |
| `list_channel_updates` | Read reaction/view-count updates | Read only; bounded count, RFC3339 time, server cursor, and a 15-second upstream deadline; some accounts may receive no protocol response |
| `follow_channel` | Follow one Channel | Confirmation and stable operation ID |
| `unfollow_channel` | Unfollow one Channel | Destructive capability, confirmation, and stable operation ID |
| `set_channel_mute` | Mute or unmute a Channel | Confirmation and stable operation ID |
| `mark_channel_posts_viewed` | Report 1–100 posts viewed | Confirmation, positive unique server IDs, and stable operation ID |
| `react_to_channel_post` | Add/remove one Channel-post reaction | Confirmation, exact server ID, bounded reaction, and stable operation ID |
| `subscribe_channel_updates` | Request temporary live updates | Confirmation and stable operation ID; duration is server-selected |

This is the subscriber control plane. Channel creation, administration, and
posting are not implied. On 2026-08-17, followed-Channel metadata and bounded
post reads were live-proven against the owner's linked runtime. The same runtime
did not receive a protocol response for update-IQ reads, which now fail within a
bounded deadline. Channel mutations remain `IMPLEMENTED`, not live `PROVEN`.

## Status interactions

| Tool | Purpose | Boundary |
|---|---|---|
| `get_status_audience` | Read Status privacy modes and exact member lists | Read only; current server state |
| `post_text_status` | Publish a plain-text WhatsApp Status update to the owner's Status audience | Confirmation, bounded text (1–700 chars), and stable operation ID |
| `mark_status_viewed` | Mark one stored Status item viewed | Confirmation, exact stored message/sender reconciliation, original timestamp, and stable operation ID |
| `react_to_status` | Add/remove a reaction on one stored Status item | Confirmation, exact stored message/sender reconciliation, bounded reaction, and stable operation ID |

Image/video Status publishing, private replies, and audience mutation remain absent. Existing Status interactions reconcile against the local governed store.

## Call signalling—not call media

| Tool | Purpose | Boundary |
|---|---|---|
| `list_call_events` | Read bounded signalling lifecycle metadata observed after ledger installation | Read only; cursor and event filters; no raw nodes, audio, or video |
| `reject_incoming_call` | Reject one exact incoming one-to-one offer | Destructive confirmation, stable operation ID, exact call/caller match, unresolved lifecycle, and offer age of at most ten minutes |

The ledger records offer, group-offer notice, accept, preaccept, transport, relay-latency, terminate, remote-reject, and local-reject metadata. It is not synchronized historical call history and cannot start, answer, join, hear, record, or transmit a call.

## Group administration

| Tool | Purpose | Boundary |
|---|---|---|
| `create_group` | Create a group, community, or community-linked group | Confirmation and stable operation ID |
| `leave_group` | Leave a group | Destructive capability and stable operation ID |
| `manage_group_participants` | Add/remove members or promote/demote admins | Conservatively destructive; exact participant JIDs |
| `set_group_name` | Change the group subject | Confirmation and stable operation ID |
| `set_group_description` | Set or clear the group description | Confirmation and stable operation ID |
| `set_group_photo` | Set a bounded JPEG or remove the photo | Confirmation, absolute local path, and stable operation ID |
| `set_group_policy` | Change announce, metadata-lock, join-approval, or member-add policy | Confirmation and stable operation ID |
| `reset_group_invite_link` | Invalidate the old invite and create a new one | Destructive capability and stable operation ID |
| `join_group_with_link` | Join from an exact invite code | Confirmation and stable operation ID |
| `decide_group_join_requests` | Approve or reject exact pending members | Destructive capability and stable operation ID |
| `manage_community_group_link` | Link or unlink a child group beneath a community | Destructive capability and stable operation ID |

All group mutations are bound to the complete request payload at the bridge. Reusing an operation ID with altered participants, text, policy, or target is rejected before WhatsApp is contacted.

## Identity and account privacy

| Tool | Purpose | Boundary |
|---|---|---|
| `check_whatsapp_registration` | Check up to 100 normalized international numbers | Read only |
| `get_whatsapp_user_info` | Read bounded About, picture ID, LID, and verified-name metadata | Read only; no signed photo URL |
| `get_business_profile` | Read a public business profile | Read only |
| `resolve_contact_qr_link` | Resolve a contact QR code/link | Read only |
| `resolve_business_message_link` | Resolve a business short link | Read only |
| `get_own_contact_qr_link` | Read the account's current contact link | Read only |
| `get_privacy_settings` | Fetch current privacy categories directly | Read only |
| `get_blocklist` | List blocked user JIDs without server hash | Read only |
| `set_about_text` | Set or clear About text | Confirmation and stable operation ID |
| `set_display_name` | Set the synchronized push/display name | Confirmation and stable operation ID |
| `reset_own_contact_qr_link` | Revoke and replace the contact QR link | Destructive capability and stable operation ID |
| `set_privacy_setting` | Set one validated category/value pair | Destructive capability and exact enum validation |
| `set_default_disappearing_timer` | Set off, 24-hour, 7-day, or 90-day default | Destructive capability and stable operation ID |
| `update_blocklist` | Block or unblock one user/LID | Destructive capability and stable operation ID |

The bridge rejects privacy values that are valid for a different category. Profile reads omit devices and signed picture transport URLs; blocklist reads omit WhatsApp's internal server hash.

`list_messages.limit` bounds matching rows before optional context expansion. Context windows can increase the returned count, but overlapping rows are returned only once, remain inside explicit `after`/`before` boundaries, and are ordered by their actual timestamp instant. `after` and `before` accept ISO-8601 offsets and compare equivalent instants consistently.

Media failures expose privacy-safe codes rather than CDN URLs, keys, or raw bridge errors. Current codes distinguish unavailable/expired media, access denial, integrity failure, interruption, bridge unavailability, and generic local failure. A non-retryable result forbids blind repetition; older WhatsApp media may require a separately implemented asynchronous media-retry-receipt workflow.

## Durable agent workers

| Tool | Purpose | Boundary |
|---|---|---|
| `register_conversation_agent` | Create a pending logical worker and one-time credential | Local write; owner activation still required |
| `list_conversation_agents` | Inspect agents and limits without credentials | Read only |
| `configure_conversation_agent` | Activate, pause, retire, and set limits | Owner confirmation |
| `heartbeat_conversation_agent` | Refresh authenticated worker liveness | Authenticated local write |
| `claim_conversation_work` | Ingest events and atomically lease eligible work | Authenticated local write |
| `renew_conversation_lease` | Extend one matching lease | Authenticated local write |
| `checkpoint_conversation_work` | Persist restart state and injection signals | Authenticated local write |
| `complete_conversation_work` | Mark leased work complete | Authenticated local write |
| `fail_conversation_work` | Retry with bounds or dead-letter | Authenticated local write |
| `schedule_conversation_work` | Create durable future work | Authenticated local write |
| `handoff_conversation_work` | Transfer a conversation to an active agent | Authenticated local write |
| `configure_conversation` | Owner reassign/unassign and lifecycle recovery | Owner confirmation |

## Memory and human governance

| Tool | Purpose | Boundary |
|---|---|---|
| `remember_conversation_fact` | Upsert versioned namespaced memory | Current lease only |
| `get_conversation_memory` | Read assigned conversation memory | Authenticated read |
| `index_chat_memory` | Authorize one chat (or `'*'` for top active chats) and build its local hybrid BM25+trigram Smriti index | Owner confirmation and SmritiRegistry chat scope |
| `search_chat_memory` | Query scoped Smriti index (`chat_jid` or `'*'` across authorized chats) with live `messages.db` SHA-256 verification | Read only via SmritiGateway (`untrusted_content: true`) |
| `request_human_approval` | Queue an exact hash-bound action payload | Current lease only |
| `list_human_approvals` | Inspect the local owner inbox | Read only |
| `decide_human_approval` | Approve or deny the exact pending payload | Owner confirmation |
| `get_agent_approval` | Inspect the requesting agent's decision | Authenticated read |
| `consume_agent_approval` | Consume a matching approval exactly once | Authenticated local write |

## Connectors, policy, resources, and evaluation

| Tool | Purpose | Boundary |
|---|---|---|
| `register_agent_connector` | Register secret-free connector capabilities | Owner confirmation |
| `list_agent_connectors` | Discover registered capabilities and scopes | Read only |
| `set_agent_tool_policy` | Set glob-based allow/approval/deny rules | Owner confirmation |
| `evaluate_agent_tool_policy` | Preflight one prospective external tool | Authenticated read; host enforcement required |
| `record_agent_usage` | Report tokens, cost micros, and external actions | Current lease only |
| `get_agent_budget` | Compare reported daily usage with owner limits | Authenticated read |
| `record_work_evaluation` | Store an explicitly authored score/outcome | Owner confirmation |
| `list_work_evaluations` | List authored evaluation records | Read only |
| `get_orchestration_dashboard` | Inspect privacy-minimized lifecycle counts | Read only |
| `list_assigned_conversations` | List only a worker's assigned conversations | Authenticated read |
| `list_orchestration_work` | Inspect work by lifecycle state | Read only |
| `requeue_dead_letter_work` | Return inspected terminal work to the queue | Owner confirmation |

Connector tool policy, budgets, and approvals are durable coordination contracts. An external agent host must obey them; this server cannot intercept calls that the host makes directly to another MCP server. WhatsApp mutations continue to enforce their own independent server-side gates.
