#!/usr/bin/env python3
"""Verify private cursor-based agent event consumption using synthetic metadata."""

from contextlib import closing
import importlib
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
                CREATE TABLE agent_events(
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_kind TEXT NOT NULL, message_id TEXT NOT NULL,
                    chat_jid TEXT NOT NULL, actor_jid TEXT NOT NULL,
                    occurred_at TEXT NOT NULL, dedupe_key TEXT NOT NULL UNIQUE
                );
                INSERT INTO agent_events(event_kind,message_id,chat_jid,actor_jid,occurred_at,dedupe_key)
                VALUES
                  ('message','m1','chat-a','sender-a','2026-08-15T10:00:00Z','message:chat-a:m1'),
                  ('reaction','m1','chat-a','sender-b','2026-08-15T10:01:00Z','reaction:chat-a:m1'),
                  ('message','m2','chat-b','sender-c','2026-08-15T10:02:00Z','message:chat-b:m2');
                """
            )
        os.environ["BOB_WHATSAPP_MESSAGES_DB"] = str(database)
        os.environ["WHATSAPP_MESSAGES_DB"] = str(database)
        whatsapp = importlib.import_module("bob_whatsapp_mcp.whatsapp")
        whatsapp.MESSAGES_DB_PATH = str(database)

        latest = whatsapp.list_agent_events(limit=2)
        assert [event["sequence"] for event in latest["events"]] == [2, 3]
        assert latest["next_cursor"] == 3
        assert all("content" not in event for event in latest["events"])

        incremental = whatsapp.list_agent_events(after_cursor=1, limit=10, chat_jid="chat-a")
        assert [event["event_kind"] for event in incremental["events"]] == ["reaction"]
        assert incremental["next_cursor"] == 2

        invalid = whatsapp.list_agent_events(event_kinds="message,unknown")
        assert invalid["success"] is False

    print("PASS: bounded metadata-only inbox, cursor continuation, filters, and validation")


if __name__ == "__main__":
    main()
