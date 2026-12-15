#!/usr/bin/env python3
"""Safe cross-platform end-to-end stdio MCP contract test for BOB WhatsApp MCP."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

import anyio
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import ResourceTemplateReference


ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"

MUTATING_TOOLS = {
    "send_message",
    "send_file",
    "send_audio_message",
    "download_media",
    "react_to_message",
    "set_presence",
    "mark_as_read",
    "revoke_message",
    "delete_message_for_me",
    "request_history_sync",
    "request_media_retry",
    "reply_to_message",
    "edit_message",
    "star_message",
    "archive_chat",
    "pin_chat",
    "mute_chat",
    "create_group",
    "leave_group",
    "manage_group_participants",
    "set_group_name",
    "set_group_description",
    "set_group_photo",
    "set_group_policy",
    "reset_group_invite_link",
    "join_group_with_link",
    "decide_group_join_requests",
    "manage_community_group_link",
    "set_about_text",
    "set_display_name",
    "reset_own_contact_qr_link",
    "set_privacy_setting",
    "set_default_disappearing_timer",
    "update_blocklist",
    "send_poll",
    "vote_in_poll",
    "send_contact_card",
    "send_location",
    "send_sticker",
    "send_group_event",
    "forward_text_message",
    "forward_media_message",
    "follow_channel",
    "unfollow_channel",
    "set_channel_mute",
    "mark_channel_posts_viewed",
    "react_to_channel_post",
    "subscribe_channel_updates",
    "mark_status_viewed",
    "react_to_status",
    "post_text_status",
    "reject_incoming_call",
}
READ_ONLY_TOOLS = {
    "search_contacts",
    "resolve_contact_identity",
    "discover_whatsapp_tools",
    "list_messages",
    "list_chats",
    "get_pending_replies",
    "read_downloaded_media",
    "get_chat",
    "get_direct_chat_by_contact",
    "get_contact_chats",
    "get_last_interaction",
    "get_message_context",
    "get_message_state",
    "list_agent_events",
    "get_group_info",
    "list_joined_groups",
    "get_group_invite_link",
    "inspect_group_invite_link",
    "list_group_join_requests",
    "list_community_groups",
    "check_whatsapp_registration",
    "get_whatsapp_user_info",
    "get_business_profile",
    "resolve_contact_qr_link",
    "resolve_business_message_link",
    "get_own_contact_qr_link",
    "get_privacy_settings",
    "get_blocklist",
    "list_followed_channels",
    "get_channel_info",
    "inspect_channel_invite",
    "list_channel_messages",
    "list_channel_updates",
    "get_status_audience",
    "list_call_events",
    "search_historical_messages",
    "get_poll_results",
    "search_chat_memory",
    "list_message_drafts",
    "get_runtime_health",
    "get_conversation_memory",
    "list_human_approvals",
    "get_agent_approval",
    "list_agent_connectors",
    "evaluate_agent_tool_policy",
    "get_orchestration_dashboard",
    "list_conversation_agents",
    "get_agent_budget",
    "list_assigned_conversations",
    "list_orchestration_work",
    "list_work_evaluations",
}
ORCHESTRATION_WRITE_TOOLS = {
    "register_conversation_agent",
    "heartbeat_conversation_agent",
    "claim_conversation_work",
    "renew_conversation_lease",
    "checkpoint_conversation_work",
    "complete_conversation_work",
    "fail_conversation_work",
    "remember_conversation_fact",
    "request_human_approval",
    "decide_human_approval",
    "consume_agent_approval",
    "schedule_conversation_work",
    "handoff_conversation_work",
    "register_agent_connector",
    "set_agent_tool_policy",
    "record_agent_usage",
    "requeue_dead_letter_work",
    "configure_conversation_agent",
    "configure_conversation",
    "record_work_evaluation",
    "index_chat_memory",
}


def model_field(value, snake_name: str, json_name: str):
    if hasattr(value, snake_name):
        return getattr(value, snake_name)
    return getattr(value, json_name)


sys.path.insert(0, str(SRC_DIR))

from bob_whatsapp_mcp.paths import connect_sqlite


async def verify_mcp_contract() -> None:
    state_dir = tempfile.TemporaryDirectory()
    database_path = Path(state_dir.name) / "messages.db"
    with connect_sqlite(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT);
            CREATE TABLE messages (
                timestamp TEXT, sender TEXT, content TEXT, is_from_me INTEGER,
                chat_jid TEXT, id TEXT, media_type TEXT, PRIMARY KEY (id, chat_jid)
            );
            CREATE TABLE agent_events (
                sequence INTEGER PRIMARY KEY, event_kind TEXT, message_id TEXT,
                chat_jid TEXT, actor_jid TEXT, occurred_at TEXT
            );
            CREATE TABLE bridge_operations (
                idempotency_key TEXT PRIMARY KEY, operation TEXT NOT NULL, status TEXT NOT NULL,
                result_message TEXT, whatsapp_message_id TEXT, created_at TEXT, updated_at TEXT
            );
            INSERT INTO chats VALUES ('15555550123@s.whatsapp.net', 'Synthetic MCP Contact', '2026-08-15T12:01:00+05:30');
            INSERT INTO messages VALUES ('2026-08-15T11:59:00+05:30', '15555550123@s.whatsapp.net', 'Synthetic context before', 0, '15555550123@s.whatsapp.net', 'synthetic-message-before', NULL);
            INSERT INTO agent_events VALUES (1, 'message', 'synthetic-bootstrap-event', '15555550123@s.whatsapp.net', '15555550123@s.whatsapp.net', '2026-08-15T12:01:00+05:30');
            INSERT INTO messages VALUES ('2026-08-15T12:00:00+05:30', '15555550123@s.whatsapp.net', 'Synthetic non-empty contract fixture', 0, '15555550123@s.whatsapp.net', 'synthetic-message-1', NULL);
            INSERT INTO messages VALUES ('2026-08-15T12:01:00+05:30', '15555550123@s.whatsapp.net', 'Synthetic context after and latest', 0, '15555550123@s.whatsapp.net', 'synthetic-message-after', NULL);
            ALTER TABLE messages ADD COLUMN message_kind TEXT NOT NULL DEFAULT '';
            ALTER TABLE messages ADD COLUMN structured_data TEXT NOT NULL DEFAULT '{}';
            ALTER TABLE messages ADD COLUMN quoted_message_id TEXT NOT NULL DEFAULT '';
            ALTER TABLE messages ADD COLUMN quoted_sender_jid TEXT NOT NULL DEFAULT '';
            ALTER TABLE messages ADD COLUMN is_forwarded INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE messages ADD COLUMN forwarding_score INTEGER NOT NULL DEFAULT 0;
            UPDATE messages SET
                message_kind = 'reply',
                structured_data = '{"fixture":"typed semantics"}',
                quoted_message_id = 'synthetic-message-before',
                quoted_sender_jid = '15555550123@s.whatsapp.net',
                is_forwarded = 1,
                forwarding_score = 2
            WHERE id = 'synthetic-message-1';
            CREATE TABLE schema_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
            INSERT INTO schema_metadata VALUES ('message_schema_version', '2', CURRENT_TIMESTAMP);
            """
        )

    existing_pp = os.environ.get("PYTHONPATH", "")
    py_path = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "bob_whatsapp_mcp.cli", "serve", "--toolset", "full"],
        cwd=ROOT,
        env={
            **os.environ,
            "PYTHONPATH": py_path,
            "BOB_WHATSAPP_HOME": state_dir.name,
            "BOB_WHATSAPP_PROFILE": str(Path(state_dir.name) / "profile.json"),
            "BOB_WHATSAPP_MESSAGES_DB": str(database_path),
            "WHATSAPP_MESSAGES_DB": str(database_path),
            "BOB_WHATSAPP_API_BASE_URL": "http://127.0.0.1:0/api",
            "WHATSAPP_API_BASE_URL": "http://127.0.0.1:0/api",
        },
    )

    async with stdio_client(parameters) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            init = await session.initialize()
            server_info = model_field(init, "server_info", "serverInfo")
            assert server_info.name == "bob-whatsapp-mcp"
            assert server_info.version == "0.1.0"
            listed = await session.list_tools()
            tools = {tool.name: tool for tool in listed.tools}

            resources = await session.list_resources()
            assert any(str(resource.uri) == "whatsapp://status" for resource in resources.resources)
            assert any(str(resource.uri) == "orchestration://protocol" for resource in resources.resources)
            templates = await session.list_resource_templates()
            tmpl_list = model_field(templates, "resource_templates", "resourceTemplates")
            tmpl_uris = {str(model_field(t, "uri_template", "uriTemplate")) for t in tmpl_list}
            assert {"whatsapp://chat/{chat_jid}", "whatsapp://message/{chat_jid}/{message_id}", "whatsapp://poll/{chat_jid}/{poll_message_id}"} <= tmpl_uris
            prompts = await session.list_prompts()
            assert any(prompt.name == "review_whatsapp_context" for prompt in prompts.prompts)
            assert any(prompt.name == "operate_conversation_agent" for prompt in prompts.prompts)

            assert len(tools) == 127, f"Expected 127 MCP tools, found {len(tools)}"
            assert MUTATING_TOOLS <= tools.keys()
            assert ORCHESTRATION_WRITE_TOOLS <= tools.keys()

            for name in READ_ONLY_TOOLS:
                assert tools[name].annotations is not None
                assert model_field(tools[name].annotations, "read_only_hint", "readOnlyHint") is True

            for name in MUTATING_TOOLS:
                assert tools[name].annotations is not None
                assert model_field(tools[name].annotations, "read_only_hint", "readOnlyHint") is False
                properties = model_field(tools[name], "input_schema", "inputSchema").get("properties", {})
                assert "confirm" in properties, f"{name} lacks confirmation gate"
                assert properties["confirm"].get("default") is False

            for name in ORCHESTRATION_WRITE_TOOLS:
                assert tools[name].annotations is not None
                assert model_field(tools[name].annotations, "read_only_hint", "readOnlyHint") is False

            blocked_calls = {
                "send_message": {"recipient": "0000000000", "message": "MCP safety test"},
                "send_file": {"recipient": "0000000000", "media_path": "/tmp/no-file"},
                "send_audio_message": {"recipient": "0000000000", "media_path": "/tmp/no-audio"},
                "download_media": {"message_id": "no-message", "chat_jid": "no-chat"},
                "react_to_message": {"recipient": "0000000000", "message_id": "no-message", "emoji": "test"},
                "set_presence": {"recipient": "0000000000"},
                "mark_as_read": {"chat_jid": "no-chat", "message_ids": ["no-message"]},
                "revoke_message": {"chat_jid": "no-chat", "message_id": "no-message"},
                "delete_message_for_me": {"chat_jid": "no-chat", "message_id": "no-message"},
                "request_history_sync": {"chat_jid": "no-chat"},
                "request_media_retry": {"message_id": "no-message", "chat_jid": "no-chat"},
                "reply_to_message": {"chat_jid": "no-chat", "message": "reply", "quoted_message_id": "no-message", "quoted_sender_jid": "no-sender"},
                "edit_message": {"chat_jid": "no-chat", "message_id": "no-message", "message": "edit"},
                "star_message": {"chat_jid": "no-chat", "message_id": "no-message", "sender_jid": "no-sender", "from_me": False},
                "archive_chat": {"chat_jid": "no-chat"},
                "pin_chat": {"chat_jid": "no-chat"},
                "mute_chat": {"chat_jid": "no-chat"},
                "create_group": {"name": "Synthetic", "participant_jids": ["no-user"]},
                "leave_group": {"group_jid": "no-group"},
                "manage_group_participants": {"group_jid": "no-group", "participant_jids": ["no-user"], "action": "add"},
                "set_group_name": {"group_jid": "no-group", "name": "Synthetic"},
                "set_group_description": {"group_jid": "no-group", "description": "Synthetic"},
                "set_group_photo": {"group_jid": "no-group"},
                "set_group_policy": {"group_jid": "no-group", "policy": "announce"},
                "reset_group_invite_link": {"group_jid": "no-group"},
                "join_group_with_link": {"invite_code": "no-code"},
                "decide_group_join_requests": {"group_jid": "no-group", "participant_jids": ["no-user"], "decision": "reject"},
                "manage_community_group_link": {"community_jid": "no-community", "child_group_jid": "no-group", "linked": False},
                "set_about_text": {"text": "Synthetic"},
                "set_display_name": {"name": "Synthetic"},
                "reset_own_contact_qr_link": {},
                "set_privacy_setting": {"privacy_type": "online", "privacy_value": "match_last_seen"},
                "set_default_disappearing_timer": {"duration_seconds": 0},
                "update_blocklist": {"user_jid": "no-user", "action": "block"},
                "send_poll": {"recipient": "no-chat", "question": "Synthetic?", "options": ["A", "B"]},
                "vote_in_poll": {"recipient": "no-chat", "poll_chat_jid": "no-chat", "poll_message_id": "no-message", "poll_sender_jid": "no-user", "selected_options": ["A"]},
                "send_contact_card": {"recipient": "no-chat", "display_name": "Synthetic", "vcard": "BEGIN:VCARD\nVERSION:3.0\nFN:Synthetic\nEND:VCARD"},
                "send_location": {"recipient": "no-chat", "latitude": 0.0, "longitude": 0.0},
                "send_sticker": {"recipient": "no-chat", "sticker_path": "/tmp/synthetic.webp"},
                "send_group_event": {"recipient": "no-chat", "name": "Sync", "start_time": 1790000000},
                "forward_text_message": {"recipient": "no-chat", "source_chat_jid": "source-chat", "source_message_id": "no-message"},
                "forward_media_message": {"recipient": "no-chat", "source_chat_jid": "source-chat", "source_message_id": "no-message"},
                "follow_channel": {"channel_jid": "123@newsletter"},
                "unfollow_channel": {"channel_jid": "123@newsletter"},
                "set_channel_mute": {"channel_jid": "123@newsletter", "muted": True},
                "mark_channel_posts_viewed": {"channel_jid": "123@newsletter", "server_ids": [1]},
                "react_to_channel_post": {"channel_jid": "123@newsletter", "server_id": 1, "reaction": "ok"},
                "subscribe_channel_updates": {"channel_jid": "123@newsletter"},
                "mark_status_viewed": {"message_id": "no-status", "sender_jid": "no-user"},
                "react_to_status": {"message_id": "no-status", "sender_jid": "no-user", "reaction": "ok"},
                "post_text_status": {"text": "Synthetic Status"},
                "reject_incoming_call": {"call_id": "no-call", "caller_jid": "no-user"},
                "approve_message_draft": {"draft_id": "no-draft"},
                "decide_human_approval": {"approval_id": "no-approval", "approve": False},
                "register_agent_connector": {
                    "connector_name": "synthetic", "transport": "mcp",
                    "endpoint_hint": "configured by host", "capabilities": [], "required_scopes": [],
                },
                "set_agent_tool_policy": {"agent_id": "no-agent", "tool_pattern": "*", "decision": "deny"},
                "requeue_dead_letter_work": {"work_id": "no-work"},
                "configure_conversation_agent": {"agent_id": "no-agent"},
                "configure_conversation": {"chat_jid": "no-chat"},
                "record_work_evaluation": {"work_id": "no-work", "evaluator": "owner", "outcome": "needs_review", "score": 0.5},
            }
            for name, arguments in blocked_calls.items():
                blocked = await session.call_tool(name, arguments)
                assert not model_field(blocked, "is_error", "isError"), f"{name}: {blocked.content}"
                blocked_text = " ".join(item.text for item in blocked.content if hasattr(item, "text"))
                assert "confirmation_required" in blocked_text, f"{name}: {blocked_text}"

            created = await session.call_tool(
                "create_message_draft", {"recipient": "0000000000", "message": "Local draft safety test"}
            )
            created_text = " ".join(item.text for item in created.content if hasattr(item, "text"))
            created_payload = json.loads(created_text)
            recovery_draft_id = created_payload["draft"]["id"]
            recovery_message_id = "synthetic-reconciled-outbound"
            recovery_message = "Local draft safety test"
            with connect_sqlite(Path(state_dir.name) / "control.db") as connection:
                connection.execute(
                    "UPDATE message_drafts SET status='consumed', consumed_at=CURRENT_TIMESTAMP WHERE id=?",
                    (recovery_draft_id,),
                )
                connection.execute(
                    """INSERT INTO outbound_messages
                    (idempotency_key, draft_id, recipient, message_sha256, status, attempts,
                     last_error, whatsapp_message_id, created_at, updated_at)
                    VALUES (?, ?, '0000000000', ?, 'ambiguous', 1, 'synthetic timeout', NULL,
                            CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                    (recovery_draft_id, recovery_draft_id, hashlib.sha256(recovery_message.encode()).hexdigest()),
                )
            with connect_sqlite(database_path) as connection:
                connection.execute(
                    """INSERT INTO messages
                    (timestamp, sender, content, is_from_me, chat_jid, id, media_type)
                    VALUES (CURRENT_TIMESTAMP, 'owner', ?, 1, '0000000000', ?, NULL)""",
                    (recovery_message, recovery_message_id),
                )
                connection.execute(
                    """INSERT INTO bridge_operations
                    VALUES (?, 'synthetic-send-fingerprint', 'sent', 'Message sent to 0000000000', ?,
                            CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                    (recovery_draft_id, recovery_message_id),
                )
            reconciled_send = await session.call_tool(
                "send_message",
                {"recipient": "0000000000", "message": recovery_message, "draft_id": recovery_draft_id, "confirm": True},
            )
            reconciled_payload = json.loads(" ".join(item.text for item in reconciled_send.content if hasattr(item, "text")))
            assert reconciled_payload["success"] is True
            assert reconciled_payload["delivery"]["status"] == "sent"
            assert reconciled_payload["delivery"]["whatsapp_message_id"] == recovery_message_id

            status_resource = await session.read_resource("whatsapp://status")
            status_payload = json.loads(" ".join(item.text for item in status_resource.contents if hasattr(item, "text")))
            assert status_payload["message_schema_version"] == 2
            assert status_payload["typed_message_ingestion_ready"] is True
            assert status_payload["tool_count"] == 127
            assert status_payload["toolset"] == "full"
            assert status_payload["onboarding"]["action_required"] in {"pair_required", "missing_bridge_binary", "start_bridge"}

            pending_res = await session.call_tool("get_pending_replies", {"since_hours": 8760, "limit": 10})
            pending_payload = json.loads(" ".join(item.text for item in pending_res.content if hasattr(item, "text")))
            assert pending_payload["success"] is True and pending_payload["untrusted_content"] is True

            health_res = await session.call_tool("get_runtime_health", {})
            health_payload = json.loads(" ".join(item.text for item in health_res.content if hasattr(item, "text")))
            assert health_payload["onboarding"]["action_required"] == status_payload["onboarding"]["action_required"]
            assert isinstance(health_payload["onboarding"]["next_step"], str) and health_payload["onboarding"]["next_step"]
            assert health_payload["database"]["available"] is True
            assert health_payload["database"]["chats"] == status_payload["chat_count"]
            assert health_payload["database"]["messages"] == status_payload["message_count"]
            assert health_payload["database"]["message_schema_version"] == status_payload["message_schema_version"]

            chat_snap = await session.read_resource("whatsapp://chat/15555550123@s.whatsapp.net")
            chat_snap_payload = json.loads(" ".join(item.text for item in chat_snap.contents if hasattr(item, "text")))
            assert chat_snap_payload["success"] is True and len(chat_snap_payload["recent_messages"]) >= 1

            msg_snap = await session.read_resource("whatsapp://message/15555550123@s.whatsapp.net/synthetic-message-1")
            msg_snap_payload = json.loads(" ".join(item.text for item in msg_snap.contents if hasattr(item, "text")))
            assert msg_snap_payload["success"] is True and msg_snap_payload["states"][0]["message"]["id"] == "synthetic-message-1"

            comp = await session.complete(
                ref=ResourceTemplateReference(type="ref/resource", uri="whatsapp://chat/{chat_jid}"),
                argument={"name": "chat_jid", "value": "1555"},
            )
            assert "15555550123@s.whatsapp.net" in comp.completion.values

            idx_res = await session.call_tool(
                "index_chat_memory", {"chat_jid": "15555550123@s.whatsapp.net", "confirm": True}
            )
            idx_payload = json.loads(" ".join(item.text for item in idx_res.content if hasattr(item, "text")))
            assert idx_payload["success"] is True

            search_res = await session.call_tool(
                "search_chat_memory", {"chat_jid": "15555550123@s.whatsapp.net", "query": "fixture"}
            )
            search_payload = json.loads(" ".join(item.text for item in search_res.content if hasattr(item, "text")))
            assert search_payload["available"] is True and search_payload["results"][0]["source_message_id"] == "synthetic-message-1"

            batch_blocked = await session.call_tool(
                "index_chat_memory", {"chat_jid": "*", "confirm": False}
            )
            batch_blocked_payload = json.loads(" ".join(item.text for item in batch_blocked.content if hasattr(item, "text")))
            assert batch_blocked_payload["success"] is False

            batch_idx = await session.call_tool(
                "index_chat_memory", {"chat_jid": "*", "confirm": True}
            )
            batch_idx_payload = json.loads(" ".join(item.text for item in batch_idx.content if hasattr(item, "text")))
            assert batch_idx_payload["success"] is True and batch_idx_payload["indexed_chats"] >= 1

            batch_search = await session.call_tool(
                "search_chat_memory", {"chat_jid": "*", "query": "fixture"}
            )
            batch_search_payload = json.loads(" ".join(item.text for item in batch_search.content if hasattr(item, "text")))
            assert batch_search_payload["available"] is True and any(
                item.get("source_message_id") == "synthetic-message-1" for item in batch_search_payload["results"]
            )

            ordered_context = await session.call_tool(
                "get_message_context", {"message_id": "synthetic-message-1", "before": 1, "after": 1}
            )
            ordered_payload = json.loads(" ".join(item.text for item in ordered_context.content if hasattr(item, "text")))
            assert ordered_payload["context"]["message"]["message_kind"] == "reply"
            assert ordered_payload["context"]["message"]["is_forwarded"] is True

            equivalent_offset = await session.call_tool(
                "list_messages",
                {"after": "2026-08-15T06:30:00+00:00", "limit": 10, "include_context": False},
            )
            equivalent_payload = json.loads(" ".join(item.text for item in equivalent_offset.content if hasattr(item, "text")))
            assert [m["id"] for m in equivalent_payload["messages"]] == ["synthetic-message-after"]

    print("PASS: cross-platform stdio, 127 tools, annotations, resources, completions, Smriti, and typed reads")
    state_dir.cleanup()


if __name__ == "__main__":
    anyio.run(verify_mcp_contract)
