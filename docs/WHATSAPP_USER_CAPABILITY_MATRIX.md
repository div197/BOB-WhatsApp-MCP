# WhatsApp user capability matrix

This ledger decomposes ordinary WhatsApp use into **120 atomic actions**. It is
an engineering map, not a claim that every phone UI feature belongs in an MCP.
The unit being assessed is one user-visible intention: read, find, send, change,
or govern one thing.

## Evidence states

| State | Meaning |
|---|---|
| **PROVEN** | Implemented and exercised against the owner's linked runtime, or deterministically proven where a live mutation would be destructive. |
| **IMPLEMENTED** | Present in the product with automated evidence, but that exact real-world path is not in the live verification ledger. |
| **PARTIAL** | Some necessary primitives exist, but the complete user intention is not available as one truthful operation. |
| **HOST** | Codex or another intelligent host can do this by composing existing reads/writes; it is not a native WhatsApp MCP operation. |
| **ABSENT** | Not exposed by this product. Upstream protocol support may make later implementation possible. |
| **DEVICE** | Primarily a phone, camera, microphone, operating-system, or call-media concern and outside the present MCP boundary. |

`Upstream` means the pinned whatsmeow library contains a relevant primitive;
it does **not** mean BOB WhatsApp MCP currently exposes or proves it. `UI`
means WhatsApp offers the action to users but no suitable pinned primitive was
verified during this audit.

## 1. Identity, contacts, and discovery (1–15)

| # | Atomic user action | State | Current evidence or boundary | Upstream |
|---:|---|---|---|---|
| 1 | Check whether the linked WhatsApp runtime is connected | PROVEN | `get_runtime_health` | yes |
| 2 | Pair this product as a linked device by QR | PROVEN | guided installation/runtime | yes |
| 3 | Pair by phone-number code | IMPLEMENTED | `bob-whatsapp pair --phone <E164>` / `--pair-only --phone` | yes |
| 4 | View the linked account identity | PARTIAL | runtime health exposes bounded identity | yes |
| 5 | Change own display name | IMPLEMENTED | synchronized `set_display_name` | yes |
| 6 | Change own About text | IMPLEMENTED | `set_about_text` | yes |
| 7 | Change own profile photo | ABSENT | no tool | yes |
| 8 | Search locally known contacts by name or number | PROVEN | `search_contacts` | local DB |
| 9 | Check whether a number is on WhatsApp | PROVEN | live bounded `check_whatsapp_registration` on 2026-08-17 | yes |
| 10 | View another user's profile photo metadata | IMPLEMENTED | picture ID only; signed URL withheld | yes |
| 11 | View another user's About/business metadata | PROVEN | bounded user metadata live-proven; missing Business profile returns a normal negative result | yes |
| 12 | Resolve a WhatsApp contact QR/link | IMPLEMENTED | `resolve_contact_qr_link` | yes |
| 13 | Resolve a business short link | IMPLEMENTED | `resolve_business_message_link` | yes |
| 14 | Add or edit a phone address-book contact | DEVICE | operating-system address book | no |
| 15 | Block or unblock a user | IMPLEMENTED | destructive `update_blocklist` | yes |

## 2. Chat discovery, reading, and organization (16–30)

| # | Atomic user action | State | Current evidence or boundary | Upstream |
|---:|---|---|---|---|
| 16 | List recent chats | PROVEN | `list_chats` | local DB |
| 17 | Open one chat by exact identity | PROVEN | `get_chat` | local DB |
| 18 | Resolve a direct chat from a contact | PROVEN | `get_direct_chat_by_contact` | local DB |
| 19 | List chats involving a contact | PROVEN | `get_contact_chats` | local DB |
| 20 | Read recent messages in a chat | PROVEN | `list_messages` | local DB |
| 21 | Paginate through older stored messages | PROVEN | `list_messages` | local DB |
| 22 | Search message text across history | PROVEN | `search_historical_messages` | local FTS |
| 23 | Filter messages by sender | PROVEN | `list_messages` | local DB |
| 24 | Filter messages by date/time range | PROVEN | instant-safe `after`/`before` | local DB |
| 25 | Retrieve context around one message | PROVEN | `get_message_context` | local DB |
| 26 | Find the last interaction with a person/chat | PROVEN | `get_last_interaction` | local DB |
| 27 | Summarize recent activity or pending messages | HOST | host composes bounded reads | composition |
| 28 | Archive or unarchive a chat | IMPLEMENTED | `archive_chat`; synchronized and retry-safe | yes |
| 29 | Pin or unpin a chat | IMPLEMENTED | `pin_chat`; synchronized and retry-safe | yes |
| 30 | Mute or unmute a chat | IMPLEMENTED | `mute_chat`; bounded or indefinite | yes |

## 3. Text composition and message lifecycle (31–45)

| # | Atomic user action | State | Current evidence or boundary | Upstream |
|---:|---|---|---|---|
| 31 | Draft an exact text message without sending | PROVEN | `create_message_draft` | local control |
| 32 | Review pending and delivered drafts | PROVEN | `list_message_drafts` | local control |
| 33 | Approve one exact draft | PROVEN | `approve_message_draft` | local control |
| 34 | Send approved text to a person | PROVEN | `send_message` | yes |
| 35 | Send approved text to a group | IMPLEMENTED | same JID send path | yes |
| 36 | Compose a reply using conversation context | HOST | host reads context and drafts | composition |
| 37 | Translate a message before sending | HOST | host intelligence | composition |
| 38 | Quote/reply to a specific message | IMPLEMENTED | `reply_to_message`; exact approved draft | yes |
| 39 | Forward a message | IMPLEMENTED | `forward_text_message` and `forward_media_message` | yes |
| 40 | Edit a sent message | IMPLEMENTED | `edit_message`; exact approved draft | yes |
| 41 | Delete own sent message for everyone | IMPLEMENTED | retry-safe `revoke_message`; destructive gate | yes |
| 42 | Delete a message only from local view | IMPLEMENTED | `delete_message_for_me` app-state sync; destructive gate | yes |
| 43 | Star or unstar a message | IMPLEMENTED | `star_message`; synchronized app state | yes |
| 44 | Copy message text | HOST | read result can be reused by host | composition |
| 45 | Inspect edit/revoke/reaction/receipt state | PROVEN | `get_message_state` | local DB |

## 4. Media, documents, and rich messages (46–60)

| # | Atomic user action | State | Current evidence or boundary | Upstream |
|---:|---|---|---|---|
| 46 | Send an image from a local file | PROVEN | `send_file` | yes |
| 47 | Send a video from a local file | IMPLEMENTED | `send_file` media routing | yes |
| 48 | Send a document from a local file | PROVEN | `send_file` | yes |
| 49 | Send ordinary audio from a local file | PROVEN | `send_audio_message` | yes |
| 50 | Send audio as a voice-note message | PROVEN | `send_audio_message` conversion path | yes |
| 51 | Download received image media | PROVEN | verified `download_media` | yes |
| 52 | Download received video/Status media | PROVEN | verified `download_media` | yes |
| 53 | Download received audio/document media | IMPLEMENTED | generic verified download path | yes |
| 54 | Reuse downloaded media in another send | HOST | host composes download + approved send | composition |
| 55 | Understand or summarize downloaded media | HOST | host/model concern | composition |
| 56 | Transcribe a downloaded voice note | HOST | host/model concern | composition |
| 57 | Send a sticker | IMPLEMENTED | bounded WebP `send_sticker` | yes |
| 58 | Send an animated GIF | PARTIAL | may send file, but no GIF semantic contract | yes |
| 59 | Share a contact card | IMPLEMENTED | bounded vCard `send_contact_card` | yes |
| 60 | Share current or live location | PARTIAL | static `send_location`; live location absent | yes |

## 5. Interaction, receipts, polls, and events (61–75)

| # | Atomic user action | State | Current evidence or boundary | Upstream |
|---:|---|---|---|---|
| 61 | Add a reaction to a message | PROVEN | `react_to_message` | yes |
| 62 | Remove one's reaction | PROVEN | empty-reaction path verified | yes |
| 63 | Observe reactions received | PROVEN | stored events/message state | yes |
| 64 | Mark one or more messages as read | PROVEN | `mark_as_read` | yes |
| 65 | Observe sent/delivered/read receipts | PROVEN | `get_message_state` | yes |
| 66 | Show typing/composing presence | PROVEN | `set_presence` | yes |
| 67 | Stop typing presence | PROVEN | paused presence path | yes |
| 68 | Show recording presence | IMPLEMENTED | `set_presence` mode | yes |
| 69 | Observe another user's online/typing state | PARTIAL | events may arrive; no dedicated query tool | yes |
| 70 | Create a poll | IMPLEMENTED | validated `send_poll` | yes |
| 71 | Vote in a poll | IMPLEMENTED | encrypted `vote_in_poll`; requires stored poll secret | yes |
| 72 | Read poll results/vote updates | IMPLEMENTED | `get_poll_results` aggregates latest decrypted votes per voter when poll secret is retained | yes |
| 73 | Create an event in a group | IMPLEMENTED | `send_group_event` (`EventMessage`) | yes |
| 74 | Respond to a group event | ABSENT | no tool | UI |
| 75 | Add a calendar/reminder from a message | HOST | external connector + approval | composition |

## 6. Groups and communities (76–90)

| # | Atomic user action | State | Current evidence or boundary | Upstream |
|---:|---|---|---|---|
| 76 | Retrieve current group metadata | PROVEN | `get_group_info` | yes |
| 77 | List joined groups | PROVEN | live `list_joined_groups` on 2026-08-17 | yes |
| 78 | Create a group | IMPLEMENTED | `create_group` | yes |
| 79 | Leave a group | IMPLEMENTED | destructive `leave_group` | yes |
| 80 | Add a participant | IMPLEMENTED | `manage_group_participants` | yes |
| 81 | Remove a participant | IMPLEMENTED | destructive participant action | yes |
| 82 | Promote a participant to admin | IMPLEMENTED | destructive participant action | yes |
| 83 | Demote a group admin | IMPLEMENTED | destructive participant action | yes |
| 84 | Change group name | IMPLEMENTED | `set_group_name` | yes |
| 85 | Change group description | IMPLEMENTED | `set_group_description` | yes |
| 86 | Change group photo | IMPLEMENTED | bounded JPEG `set_group_photo` | yes |
| 87 | Restrict messaging to admins | IMPLEMENTED | `set_group_policy` | yes |
| 88 | Create/reset/use a group invite link | IMPLEMENTED | read, inspect, reset, and join tools | yes |
| 89 | Approve or reject join requests | IMPLEMENTED | list and destructive decision tools | yes |
| 90 | Create/link/unlink community subgroups | IMPLEMENTED | community creation/list/link controls | yes |

## 7. Status and channels (91–105)

| # | Atomic user action | State | Current evidence or boundary | Upstream |
|---:|---|---|---|---|
| 91 | List stored Status updates | PROVEN | Status chat/message reads | local DB |
| 92 | Read Status text/captions and metadata | PROVEN | message reads | local DB |
| 93 | Download Status image/video | PROVEN | live `download_media` proof | yes |
| 94 | Summarize Status activity | HOST | host composes reads | composition |
| 95 | Post a text Status | IMPLEMENTED | `post_text_status` to `status@broadcast` | yes |
| 96 | Post an image/video Status | ABSENT | no tool | experimental |
| 97 | Reply privately to a Status | ABSENT | no reply tool | yes |
| 98 | React to a Status | IMPLEMENTED | exact stored-item `react_to_status` | yes |
| 99 | Mark a Status as viewed | IMPLEMENTED | sender-reconciled `mark_status_viewed` | yes |
| 100 | Read or change Status audience/privacy | PARTIAL | current audience read; mutation absent | yes |
| 101 | List followed channels | PROVEN | live bounded `list_followed_channels` on 2026-08-17 | yes |
| 102 | Read channel messages | PROVEN | live bounded post read; update-IQ reads remain timeout-bounded but unproven | yes |
| 103 | Follow or unfollow a channel | IMPLEMENTED | governed follow/unfollow tools | yes |
| 104 | Mute or unmute a channel | IMPLEMENTED | governed `set_channel_mute` | yes |
| 105 | React to or mark a channel post viewed | IMPLEMENTED | exact post IDs and stable operations | yes |

## 8. Calls, privacy, devices, and recovery (106–120)

| # | Atomic user action | State | Current evidence or boundary | Upstream |
|---:|---|---|---|---|
| 106 | Start a one-to-one voice call | DEVICE | no call media stack | no |
| 107 | Start a one-to-one video call | DEVICE | no call media stack | no |
| 108 | Start or join a group call | DEVICE | no call media stack | no |
| 109 | Reject an incoming call | IMPLEMENTED | exact recorded-offer `reject_incoming_call` | yes |
| 110 | View/manage call history | PARTIAL | live signalling ledger only; no historical sync or management | yes |
| 111 | Share screen during a call | DEVICE | call/OS media concern | UI |
| 112 | Read privacy settings | PROVEN | fresh live `get_privacy_settings` on 2026-08-17 | yes |
| 113 | Change last-seen/online visibility | IMPLEMENTED | typed destructive privacy tool | yes |
| 114 | Change profile-photo/About visibility | IMPLEMENTED | typed destructive privacy tool | yes |
| 115 | Change read-receipt privacy | IMPLEMENTED | typed destructive privacy tool | yes |
| 116 | Set default disappearing-message timer | IMPLEMENTED | four validated standard durations | yes |
| 117 | Request older history from the primary phone | PROVEN | `request_history_sync` | yes |
| 118 | Consume new message/event metadata by cursor | PROVEN | `list_agent_events` | local DB |
| 119 | Recover safely after restart without duplicate send | PROVEN | outbox/idempotency/audit design | local control |
| 120 | View or unlink all linked devices | DEVICE | product is one linked device, not account UI | UI |

## What the matrix says

This product is already strongest where an AI agent needs reliable WhatsApp
memory and governed action: connection health, local history, exact retrieval,
text/file/audio delivery, incoming media, reactions, receipts, presence, event
cursors, idempotency, approvals, and recovery. Host intelligence can turn those
primitives into summaries, contextual drafts, translation, transcription, and
connector workflows without hard-coding an agent into the WhatsApp core.

The largest honest gap is **interaction breadth**, not intelligence. The next
high-leverage slices are:

1. Complete the remaining message semantics: media forwarding and delete-for-me;
   text forwarding, native reply, edit, star, archive, pin, and mute are implemented.
2. Complete the remaining rich-message semantics: aggregate poll-result
   calculation and live-location updates remain; typed polls, vote updates,
   contacts, static locations, stickers, replies, forwarding metadata, and
   ordinary media/text are ingested under canonical schema v2.
3. Live-prove the implemented group control plane on owner-selected reversible
   fixtures; participants, settings, invitations, approvals, and community links
   are now present behind confirmation and audit discipline.
4. Complete Status publishing/reply/receipt controls after privacy and audience
   contracts; the subscriber-side Channel control plane is implemented.
5. Live-prove the implemented account/privacy surface on explicitly selected
   settings; type/value validation and destructive policy are now designed.

Calls, camera capture, OS contacts, screen sharing, and linked-device account
management should not distort the near-term roadmap. They require device/media
or account-control boundaries unlike the current message-oriented MCP.

## Research basis

The external capability boundary was checked on 2026-08-17 against WhatsApp's
official feature announcements and the pinned whatsmeow source. In particular:

- [WhatsApp polls and captioned forwarding](https://about.fb.com/news/2023/05/whatsapp-polls-updates-sharing-with-captions/)
- [WhatsApp Status and Channels](https://about.fb.com/news/2025/06/helping-you-find-more-channels-businesses-on-whatsapp/)
- [WhatsApp Web calling capabilities](https://about.fb.com/news/2026/07/whatsapp-web-calling-new-features/amp/)
- [whatsmeow capability and limitation summary](https://github.com/tulir/whatsmeow/blob/main/README.md)
- [whatsmeow group operations](https://github.com/tulir/whatsmeow/blob/main/group.go)
- [whatsmeow channel/newsletter operations](https://github.com/tulir/whatsmeow/blob/main/newsletter.go)

These links establish user-facing or upstream possibility only. The row states
remain grounded in this repository's implementation and verification evidence.

## Maintenance rule

A row advances to **PROVEN** only with a named implementation path, automated
contract evidence, and—when safe and owner-authorized—a privacy-minimized live
ledger entry. Upstream capability alone never advances a row. Recount this
ledger whenever a row changes; do not use the number as a release-quality score.
