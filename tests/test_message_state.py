#!/usr/bin/env python3
"""Verify read-only message reconciliation using synthetic local state."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bob_whatsapp_mcp.paths import connect_sqlite


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        database = Path(directory) / "messages.db"
        with connect_sqlite(database) as connection:
            connection.executescript(
                """
                CREATE TABLE messages(
                    id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TEXT,
                    is_from_me INTEGER, media_type TEXT, filename TEXT,
                    edited_at TEXT, deleted_at TEXT, PRIMARY KEY(id, chat_jid)
                );
                CREATE TABLE message_events(
                    event_kind TEXT, target_message_id TEXT, chat_jid TEXT, actor_jid TEXT,
                    value TEXT, source_message_id TEXT, occurred_at TEXT
                );
                CREATE TABLE message_reactions(
                    target_message_id TEXT, chat_jid TEXT, actor_jid TEXT, emoji TEXT, updated_at TEXT
                );
                CREATE TABLE message_receipts(
                    message_id TEXT, chat_jid TEXT, receipt_type TEXT,
                    receipt_timestamp TEXT, message_sender TEXT
                );
                CREATE TABLE bridge_operations(
                    idempotency_key TEXT, operation TEXT, status TEXT, created_at TEXT,
                    updated_at TEXT, whatsapp_message_id TEXT
                );
                INSERT INTO messages VALUES(
                    'message-1', 'synthetic-chat', 'synthetic-sender', 'corrected',
                    '2026-08-15T10:00:00Z', 1, '', '', '2026-08-15T10:01:00Z', NULL
                );
                INSERT INTO message_events VALUES(
                    'edit', 'message-1', 'synthetic-chat', 'synthetic-sender',
                    'corrected', 'edit-1', '2026-08-15T10:01:00Z'
                );
                INSERT INTO message_reactions VALUES(
                    'message-1', 'synthetic-chat', 'synthetic-reader', '👍', '2026-08-15T10:02:00Z'
                );
                INSERT INTO message_receipts VALUES(
                    'message-1', 'synthetic-chat', 'read', '2026-08-15T10:03:00Z', 'synthetic-reader'
                );
                INSERT INTO bridge_operations VALUES(
                    'draft-1', 'send_message', 'sent', '2026-08-15T10:00:00Z',
                    '2026-08-15T10:00:01Z', 'message-1'
                );
                """
            )
        os.environ["BOB_WHATSAPP_MESSAGES_DB"] = str(database)
        os.environ["WHATSAPP_MESSAGES_DB"] = str(database)
        from bob_whatsapp_mcp.whatsapp import get_message_state

        result = get_message_state("message-1", "synthetic-chat")
        assert result["success"] is True and len(result["states"]) == 1
        state = result["states"][0]
        assert state["message"]["content"] == "corrected"
        assert state["events"][0]["event_kind"] == "edit"
        assert state["reactions"][0]["emoji"] == "👍"
        assert state["receipts"][0]["receipt_type"] == "read"
        assert state["outbound_operations"][0]["idempotency_key"] == "draft-1"
    print("PASS: message intent, mutation, reaction, receipt, and outbound correlation")


if __name__ == "__main__":
    main()
