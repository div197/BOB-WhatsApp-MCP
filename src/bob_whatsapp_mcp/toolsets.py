"""Modular MCP toolsets for BOB WhatsApp MCP so any agent can match context budget to scope."""

from __future__ import annotations

from typing import Iterable


CORE_TOOLS: frozenset[str] = frozenset(
    {
        "get_runtime_health",
        "create_message_draft",
        "list_message_drafts",
        "approve_message_draft",
        "search_contacts",
        "resolve_contact_identity",
        "list_messages",
        "list_chats",
        "get_pending_replies",
        "get_chat",
        "get_direct_chat_by_contact",
        "get_contact_chats",
        "get_last_interaction",
        "get_message_context",
        "get_message_state",
        "list_agent_events",
        "search_historical_messages",
        "send_message",
        "reply_to_message",
        "edit_message",
        "send_file",
        "send_audio_message",
        "download_media",
        "read_downloaded_media",
        "react_to_message",
        "mark_as_read",
        "set_presence",
        "request_media_retry",
        "get_group_info",
        "list_joined_groups",
    }
)

SOCIAL_EXTRA_TOOLS: frozenset[str] = frozenset(
    {
        "revoke_message",
        "delete_message_for_me",
        "star_message",
        "archive_chat",
        "pin_chat",
        "mute_chat",
        "request_history_sync",
        "get_poll_results",
        "get_group_invite_link",
        "inspect_group_invite_link",
        "list_group_join_requests",
        "list_community_groups",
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
        "check_whatsapp_registration",
        "get_whatsapp_user_info",
        "get_business_profile",
        "resolve_contact_qr_link",
        "resolve_business_message_link",
        "get_own_contact_qr_link",
        "get_privacy_settings",
        "get_blocklist",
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
        "list_followed_channels",
        "get_channel_info",
        "inspect_channel_invite",
        "list_channel_messages",
        "list_channel_updates",
        "follow_channel",
        "unfollow_channel",
        "set_channel_mute",
        "mark_channel_posts_viewed",
        "react_to_channel_post",
        "subscribe_channel_updates",
        "get_status_audience",
        "post_text_status",
        "mark_status_viewed",
        "react_to_status",
        "list_call_events",
        "reject_incoming_call",
    }
)

ORCHESTRATOR_EXTRA_TOOLS: frozenset[str] = frozenset(
    {
        "index_chat_memory",
        "search_chat_memory",
        "register_conversation_agent",
        "list_conversation_agents",
        "configure_conversation_agent",
        "heartbeat_conversation_agent",
        "claim_conversation_work",
        "renew_conversation_lease",
        "checkpoint_conversation_work",
        "complete_conversation_work",
        "fail_conversation_work",
        "remember_conversation_fact",
        "get_conversation_memory",
        "request_human_approval",
        "list_human_approvals",
        "decide_human_approval",
        "get_agent_approval",
        "consume_agent_approval",
        "schedule_conversation_work",
        "handoff_conversation_work",
        "register_agent_connector",
        "list_agent_connectors",
        "set_agent_tool_policy",
        "evaluate_agent_tool_policy",
        "record_agent_usage",
        "get_agent_budget",
        "get_orchestration_dashboard",
        "list_assigned_conversations",
        "configure_conversation",
        "record_work_evaluation",
        "list_work_evaluations",
        "list_orchestration_work",
        "requeue_dead_letter_work",
    }
)

PROGRESSIVE_EXTRA_TOOLS: frozenset[str] = frozenset(
    {
        "discover_whatsapp_tools",
        "invoke_governed_tool",
    }
)

PROGRESSIVE_TOOLS: frozenset[str] = frozenset(
    {
        "get_runtime_health",
        "search_contacts",
        "resolve_contact_identity",
        "list_chats",
        "get_pending_replies",
        "list_messages",
        "get_message_context",
        "search_historical_messages",
        "read_downloaded_media",
        "create_message_draft",
        "send_message",
        "reply_to_message",
        "discover_whatsapp_tools",
        "invoke_governed_tool",
    }
)

SOCIAL_TOOLS: frozenset[str] = CORE_TOOLS | SOCIAL_EXTRA_TOOLS
ORCHESTRATOR_TOOLS: frozenset[str] = CORE_TOOLS | ORCHESTRATOR_EXTRA_TOOLS
FULL_TOOLS: frozenset[str] = SOCIAL_TOOLS | ORCHESTRATOR_EXTRA_TOOLS | PROGRESSIVE_EXTRA_TOOLS

TOOLSET_ALIASES = {
    "core": "core",
    "minimal": "core",
    "progressive": "progressive",
    "compact": "progressive",
    "meta": "progressive",
    "social": "social",
    "whatsapp": "social",
    "orchestrator": "orchestrator",
    "full": "full",
    "all": "full",
}

TOOLSET_MAP = {
    "core": CORE_TOOLS,
    "progressive": PROGRESSIVE_TOOLS,
    "social": SOCIAL_TOOLS,
    "orchestrator": ORCHESTRATOR_TOOLS,
    "full": FULL_TOOLS,
}


def toolset_tags(tool_name: str) -> list[str]:
    return [profile for profile in ("progressive", "core", "social", "orchestrator", "full") if tool_name in TOOLSET_MAP[profile]]


def normalize_toolset(name: str | None) -> str:
    cleaned = (name or "core").strip().lower()
    if cleaned not in TOOLSET_ALIASES:
        supported = ", ".join(sorted(TOOLSET_MAP))
        raise ValueError(f"Unknown toolset {name!r}; expected one of: {supported}")
    return TOOLSET_ALIASES[cleaned]


def tools_for_toolset(name: str | None) -> frozenset[str]:
    return TOOLSET_MAP[normalize_toolset(name)]


def tools_to_remove(registered_names: Iterable[str], toolset: str | None) -> list[str]:
    allowed = tools_for_toolset(toolset)
    return [name for name in registered_names if name not in allowed]
