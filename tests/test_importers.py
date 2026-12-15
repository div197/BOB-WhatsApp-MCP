#!/usr/bin/env python3
"""Verify cross-platform LID chat unification and WhatsApp chat export importers."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bob_whatsapp_mcp.importers import import_whatsapp_export, unify_lid_chats
from bob_whatsapp_mcp.paths import connect_sqlite


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        state = Path(directory)
        store = state / "bridge" / "store"
        store.mkdir(parents=True)

        with connect_sqlite(store / "whatsapp.db") as wa:
            wa.execute("CREATE TABLE whatsmeow_lid_map(lid TEXT, pn TEXT)")
            wa.execute("INSERT INTO whatsmeow_lid_map VALUES ('10000001', '15550001111')")

        with connect_sqlite(store / "messages.db") as msg:
            msg.executescript(
                """
                CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT);
                CREATE TABLE contact_identities (
                    canonical_jid TEXT NOT NULL, alias_jid TEXT NOT NULL,
                    identity_kind TEXT NOT NULL, display_label TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (canonical_jid, alias_jid)
                );
                CREATE TABLE messages (
                    id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TEXT,
                    is_from_me INTEGER, media_type TEXT, filename TEXT,
                    edited_at TEXT, deleted_at TEXT, message_kind TEXT DEFAULT '',
                    structured_data TEXT DEFAULT '{}', PRIMARY KEY(id, chat_jid)
                );
                CREATE VIRTUAL TABLE messages_fts USING fts5(id, chat_jid, sender, content, timestamp);
                CREATE TRIGGER messages_fts_ai AFTER INSERT ON messages
                WHEN new.content IS NOT NULL AND new.content <> '' BEGIN
                  INSERT INTO messages_fts(rowid, id, chat_jid, sender, content, timestamp)
                  VALUES (new.rowid, new.id, new.chat_jid, new.sender, new.content, new.timestamp);
                END;
                CREATE TRIGGER messages_fts_ad AFTER DELETE ON messages BEGIN
                  DELETE FROM messages_fts WHERE rowid = old.rowid;
                END;
                INSERT INTO chats VALUES ('10000001@lid', '10000001', '2026-08-15T10:05:00Z');
                INSERT INTO chats VALUES ('15550001111@s.whatsapp.net', 'Alice Example', '2026-08-15T10:00:00Z');
                INSERT INTO messages VALUES ('m1', '10000001@lid', 'Alice', 'hello duplicate', '2026-08-15T10:00:00Z', 0, '', '', '2026-08-15T10:01:00Z', NULL, '', '{}');
                INSERT INTO messages VALUES ('m1', '15550001111@s.whatsapp.net', 'Alice', 'hello duplicate', '2026-08-15T10:00:00Z', 0, '', '', NULL, NULL, '', '{}');
                INSERT INTO messages VALUES ('m2', '10000001@lid', 'Alice', 'only on lid', '2026-08-15T10:05:00Z', 0, '', '', NULL, NULL, '', '{}');
                """
            )

        dry = unify_lid_chats(state, dry_run=True)
        assert dry == {"chats": 1, "duplicates_removed": 1, "messages_moved": 1}

        merged = unify_lid_chats(state, dry_run=False)
        assert merged == {"chats": 1, "duplicates_removed": 1, "messages_moved": 1}

        with connect_sqlite(store / "messages.db") as msg:
            assert msg.execute("SELECT COUNT(*) FROM chats").fetchone()[0] == 1
            assert msg.execute("SELECT COUNT(*) FROM messages WHERE chat_jid='15550001111@s.whatsapp.net'").fetchone()[0] == 2
            assert msg.execute("SELECT edited_at FROM messages WHERE id='m1'").fetchone()[0] == "2026-08-15T10:01:00Z"
            fts_hit = msg.execute(
                "SELECT chat_jid FROM messages_fts WHERE messages_fts MATCH 'only'"
            ).fetchone()
            assert fts_hit is not None and fts_hit[0] == "15550001111@s.whatsapp.net"
            linked_aliases = {
                row[0]
                for row in msg.execute(
                    "SELECT alias_jid FROM contact_identities WHERE canonical_jid='15550001111@s.whatsapp.net'"
                ).fetchall()
            }
            assert linked_aliases == {"15550001111@s.whatsapp.net", "10000001@lid"}

        zip_path = Path(directory) / "WhatsApp Chat - Alice.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr(
                "_chat.txt",
                "[15/08/26, 11:00:00 AM] Alice Example: Imported line 1\ncontinued line\n"
                "[15/08/26, 11:02:00 AM] Me: Reply from phone\n",
            )

        res1 = import_whatsapp_export(
            zip_path,
            chat_jid="15550001111@s.whatsapp.net",
            chat_name="Alice Example",
            self_sender_names=("Me",),
            state_dir=state,
        )
        assert res1 == {"parsed": 2, "inserted": 2, "skipped": 0}
        res2 = import_whatsapp_export(
            zip_path,
            chat_jid="15550001111@s.whatsapp.net",
            chat_name="Alice Example",
            self_sender_names=("Me",),
            state_dir=state,
        )
        assert res2 == {"parsed": 2, "inserted": 0, "skipped": 2}

        bom_txt = Path(directory) / "bom-chat.txt"
        bom_txt.write_bytes(b"\xef\xbb\xbf15/08/26, 11:05 AM - Alice Example: BOM line\n")
        res_bom = import_whatsapp_export(
            bom_txt,
            chat_jid="15550001111@s.whatsapp.net",
            chat_name="Alice Example",
            state_dir=state,
        )
        assert res_bom == {"parsed": 1, "inserted": 1, "skipped": 0}

        # Mixed SQLite space timestamp newer than imported ISO-T entry must not be overwritten chronologically backward
        with connect_sqlite(store / "messages.db") as msg:
            msg.execute(
                "UPDATE chats SET last_message_time = '2026-08-15 12:00:00+00:00' WHERE jid = '15550001111@s.whatsapp.net'"
            )
            msg.commit()
        older_txt = Path(directory) / "older-export.txt"
        older_txt.write_text("15/08/26, 11:10 AM - Alice Example: Older than 12:00\n", encoding="utf-8")
        res_older = import_whatsapp_export(
            older_txt,
            chat_jid="15550001111@s.whatsapp.net",
            chat_name="Alice Example",
            state_dir=state,
        )
        assert res_older == {"parsed": 1, "inserted": 1, "skipped": 0}
        with connect_sqlite(store / "messages.db") as msg:
            assert (
                msg.execute("SELECT last_message_time FROM chats WHERE jid = '15550001111@s.whatsapp.net'").fetchone()[0]
                == "2026-08-15 12:00:00+00:00"
            )

        # Unicode narrow no-break space, compact am/pm, and European dot dates parse cleanly without leaking locks
        intl_txt = Path(directory) / "intl-chat.txt"
        intl_txt.write_text(
            "[15.12.26, 10:15\u202fam] Alice Example: NNBSP dot date line\n"
            "15/12/26, 10:16am - Me: Compact meridiem line\n",
            encoding="utf-8",
        )
        res_intl = import_whatsapp_export(
            intl_txt,
            chat_jid="15550001111@s.whatsapp.net",
            chat_name="Alice Example",
            self_sender_names=("Me",),
            state_dir=state,
        )
        assert res_intl == {"parsed": 2, "inserted": 2, "skipped": 0}

    print("PASS: LID chat unification and idempotent iOS/Android WhatsApp export import")


if __name__ == "__main__":
    main()
