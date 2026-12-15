"""Cross-platform history importers and LID chat canonicalization utilities."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import sqlite3
from typing import Any
import zipfile

from bob_whatsapp_mcp.paths import default_state_dir, sqlite_connection, sqlite_ro_uri


DEPENDENT_TABLES = (
    "message_receipts",
    "message_reactions",
    "message_events",
    "message_classification",
    "classification_queue",
    "message_changelog",
    "autonomous_actions",
)

FTS_UPDATE_TRIGGER = (
    "DROP TRIGGER IF EXISTS messages_fts_au",
    """
    CREATE TRIGGER messages_fts_au AFTER UPDATE OF content, sender, timestamp, chat_jid ON messages BEGIN
      DELETE FROM messages_fts WHERE rowid = old.rowid;
      INSERT INTO messages_fts(rowid, id, chat_jid, sender, content, timestamp)
        SELECT new.rowid, new.id, new.chat_jid, new.sender, new.content, new.timestamp
        WHERE new.content IS NOT NULL AND new.content <> '';
    END
    """,
)

# Matches iOS "[DD/MM/YY, HH:MM:SS AM/PM]" and Android "DD/MM/YYYY, HH:MM - ..." (including NNBSP \u202f and dot dates)
_IOS_LINE = re.compile(
    r"^[\u200e\u200f]*\[(\d{1,2}[./]\d{1,2}[./]\d{2,4}),\s*(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[APap][Mm])?)\]\s*(.+)$"
)
_ANDROID_LINE = re.compile(
    r"^[\u200e\u200f]*(\d{1,2}[./]\d{1,2}[./]\d{2,4}),\s*(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[APap][Mm])?)\s*-\s*(.+)$"
)


def _is_unresolved_name(name: str | None, user: str) -> bool:
    cleaned = (name or "").strip()
    return not cleaned or cleaned == user or cleaned.strip("+0123456789 @.lidswhatsapp") == ""


def _timestamp_sort_key(raw: Any) -> tuple[float, str]:
    text = str(raw or "").strip()
    if not text:
        return (0.0, "")
    normalized = text.replace(" +0000 UTC", "+00:00").replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return (parsed.timestamp(), text)
    except ValueError:
        return (0.0, text)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def unify_lid_chats(state_dir: Path | None = None, *, dry_run: bool = False) -> dict[str, int]:
    """Merge direct chats stored under a WhatsApp LID into their canonical phone-number JID chat."""
    resolved = (state_dir or default_state_dir()).expanduser().resolve()
    store_dir = resolved / "bridge" / "store"
    messages_db = store_dir / "messages.db"
    whatsapp_db = store_dir / "whatsapp.db"
    if not messages_db.is_file() or not whatsapp_db.is_file():
        raise FileNotFoundError(f"Expected both messages.db and whatsapp.db under {store_dir}")

    totals = {"chats": 0, "duplicates_removed": 0, "messages_moved": 0}
    with sqlite_connection(
        messages_db.resolve().as_uri(),
        uri=True,
        timeout=5,
        pragmas=("PRAGMA busy_timeout = 5000",),
    ) as conn:
        conn.execute("ATTACH DATABASE ? AS wa", (sqlite_ro_uri(whatsapp_db),))
        pairs = conn.execute(
            """
            SELECT DISTINCT c.jid, l.pn FROM chats c
            JOIN wa.whatsmeow_lid_map l ON c.jid = l.lid || '@lid'
            WHERE l.pn <> ''
            """
        ).fetchall()
        if not dry_run and _table_exists(conn, "messages_fts"):
            for stmt in FTS_UPDATE_TRIGGER:
                conn.execute(stmt)
        for lid_jid, pn_user in pairs:
            lid_user = lid_jid.split("@", 1)[0]
            pn_jid = f"{pn_user}@s.whatsapp.net"
            dupes = conn.execute(
                """
                SELECT COUNT(*) FROM messages l
                JOIN messages p ON p.id = l.id AND p.chat_jid = ?
                WHERE l.chat_jid = ?
                """,
                (pn_jid, lid_jid),
            ).fetchone()[0]
            total_lid_msgs = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_jid = ?", (lid_jid,)).fetchone()[0]
            totals["chats"] += 1
            totals["duplicates_removed"] += dupes
            totals["messages_moved"] += max(0, total_lid_msgs - dupes)
            if dry_run:
                continue

            lid_chat = conn.execute("SELECT name, last_message_time FROM chats WHERE jid = ?", (lid_jid,)).fetchone()
            pn_chat = conn.execute("SELECT name, last_message_time FROM chats WHERE jid = ?", (pn_jid,)).fetchone()
            lid_name, lid_last = lid_chat if lid_chat else (None, None)
            if pn_chat is None:
                chosen_name = None if _is_unresolved_name(lid_name, lid_user) else lid_name
                conn.execute("INSERT INTO chats(jid, name, last_message_time) VALUES (?, ?, ?)", (pn_jid, chosen_name, lid_last))
            else:
                pn_name, pn_last = pn_chat
                updates: list[str] = []
                params: list[Any] = []
                if _is_unresolved_name(pn_name, pn_user) and not _is_unresolved_name(lid_name, lid_user):
                    updates.append("name = ?")
                    params.append(lid_name)
                if lid_last and (not pn_last or _timestamp_sort_key(lid_last) > _timestamp_sort_key(pn_last)):
                    updates.append("last_message_time = ?")
                    params.append(lid_last)
                if updates:
                    conn.execute(f"UPDATE chats SET {', '.join(updates)} WHERE jid = ?", (*params, pn_jid))

            conn.execute(
                """
                UPDATE messages AS p SET
                  edited_at = COALESCE(p.edited_at, (SELECT l.edited_at FROM messages l WHERE l.id = p.id AND l.chat_jid = ?)),
                  deleted_at = COALESCE(p.deleted_at, (SELECT l.deleted_at FROM messages l WHERE l.id = p.id AND l.chat_jid = ?))
                WHERE p.chat_jid = ?
                  AND EXISTS (SELECT 1 FROM messages l WHERE l.id = p.id AND l.chat_jid = ?)
                """,
                (lid_jid, lid_jid, pn_jid, lid_jid),
            )
            conn.execute(
                """
                DELETE FROM messages WHERE chat_jid = ?
                  AND EXISTS (SELECT 1 FROM messages p WHERE p.id = messages.id AND p.chat_jid = ?)
                """,
                (lid_jid, pn_jid),
            )
            conn.execute("UPDATE messages SET chat_jid = ? WHERE chat_jid = ?", (pn_jid, lid_jid))
            for table in DEPENDENT_TABLES:
                if _table_exists(conn, table):
                    conn.execute(f"UPDATE OR IGNORE {table} SET chat_jid = ? WHERE chat_jid = ?", (pn_jid, lid_jid))
                    conn.execute(f"DELETE FROM {table} WHERE chat_jid = ?", (lid_jid,))
            if _table_exists(conn, "contact_identities"):
                label = "" if _is_unresolved_name(lid_name, lid_user) else (lid_name or "")
                conn.execute("UPDATE OR IGNORE contact_identities SET canonical_jid = ? WHERE canonical_jid = ?", (pn_jid, lid_jid))
                conn.execute("DELETE FROM contact_identities WHERE canonical_jid = ?", (lid_jid,))
                for alias, kind in ((pn_jid, "pn"), (lid_jid, "lid")):
                    conn.execute(
                        """
                        INSERT INTO contact_identities(canonical_jid, alias_jid, identity_kind, display_label, updated_at)
                        VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                        ON CONFLICT(canonical_jid, alias_jid) DO UPDATE SET
                          identity_kind = excluded.identity_kind,
                          display_label = CASE WHEN excluded.display_label <> '' THEN excluded.display_label ELSE contact_identities.display_label END,
                          updated_at = CURRENT_TIMESTAMP
                        """,
                        (pn_jid, alias, kind, label),
                    )
            conn.execute("DELETE FROM chats WHERE jid = ?", (lid_jid,))
        if not dry_run:
            conn.commit()
    return totals


def _parse_export_datetime(date_part: str, time_part: str) -> datetime | None:
    cleaned_date = date_part.strip().replace(".", "/")
    cleaned_time = " ".join(time_part.strip().upper().split())
    cleaned_time = re.sub(r"(\d)(AM|PM)$", r"\1 \2", cleaned_time)
    for dfmt in ("%d/%m/%y", "%d/%m/%Y", "%m/%d/%y", "%m/%d/%Y"):
        for tfmt in ("%I:%M:%S %p", "%I:%M %p", "%H:%M:%S", "%H:%M"):
            try:
                parsed = datetime.strptime(f"{cleaned_date} {cleaned_time}", f"{dfmt} {tfmt}")
                return parsed.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


def parse_whatsapp_export_text(text: str) -> list[dict[str, Any]]:
    """Parse standard iOS/Android WhatsApp exported chat text into structured entries."""
    entries: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r\n")
        match = _IOS_LINE.match(line) or _ANDROID_LINE.match(line)
        if match:
            dt = _parse_export_datetime(match.group(1), match.group(2))
            rest = match.group(3)
            if dt is not None and ": " in rest:
                sender, body = rest.split(": ", 1)
                entries.append(
                    {
                        "timestamp": dt,
                        "sender": sender.strip(),
                        "content": body.strip(),
                    }
                )
                continue
        if entries:
            entries[-1]["content"] = (entries[-1]["content"] + "\n" + line).strip()
    return entries


_MAX_EXPORT_BYTES = 50 * 1024 * 1024


def _read_export_text(export_path: Path) -> str:
    if export_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(export_path) as archive:
            txt_names = [n for n in archive.namelist() if n.lower().endswith(".txt")]
            if not txt_names:
                raise ValueError("No .txt transcript found inside WhatsApp export zip.")
            preferred = next((n for n in txt_names if n.endswith("_chat.txt")), txt_names[0])
            info = archive.getinfo(preferred)
            if info.file_size > _MAX_EXPORT_BYTES:
                raise ValueError(f"WhatsApp export entry exceeds {_MAX_EXPORT_BYTES} bytes limit.")
            with archive.open(info, "r") as stream:
                raw = stream.read(_MAX_EXPORT_BYTES + 1)
            if len(raw) > _MAX_EXPORT_BYTES:
                raise ValueError(f"WhatsApp export entry exceeds {_MAX_EXPORT_BYTES} bytes limit.")
            return raw.decode("utf-8", errors="replace").lstrip("\ufeff")
    if export_path.stat().st_size > _MAX_EXPORT_BYTES:
        raise ValueError(f"WhatsApp export file exceeds {_MAX_EXPORT_BYTES} bytes limit.")
    return export_path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")


def import_whatsapp_export(
    export_path: Path,
    *,
    chat_jid: str,
    chat_name: str = "",
    self_sender_names: tuple[str, ...] = (),
    state_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, int]:
    """Import messages from a standard WhatsApp .zip or .txt export into messages.db idempotently."""
    resolved_state = (state_dir or default_state_dir()).expanduser().resolve()
    messages_db = Path(
        resolved_state / "bridge" / "store" / "messages.db"
    )
    if not messages_db.is_file():
        raise FileNotFoundError(f"Message database not found at {messages_db}")

    raw_text = _read_export_text(export_path.expanduser().resolve())
    parsed = parse_whatsapp_export_text(raw_text)
    self_set = {name.strip().lower() for name in self_sender_names if name.strip()}

    inserted = 0
    skipped = 0
    with sqlite_connection(messages_db, timeout=5, pragmas=("PRAGMA busy_timeout = 5000",)) as conn:
        if not dry_run:
            existing_chat = conn.execute("SELECT name, last_message_time FROM chats WHERE jid = ?", (chat_jid,)).fetchone()
            latest = max(parsed, key=lambda e: e["timestamp"])["timestamp"].isoformat() if parsed else None
            if existing_chat is None:
                conn.execute("INSERT INTO chats(jid, name, last_message_time) VALUES (?, ?, ?)", (chat_jid, chat_name or chat_jid, latest))
            elif latest and (not existing_chat[1] or _timestamp_sort_key(latest) > _timestamp_sort_key(existing_chat[1])):
                conn.execute("UPDATE chats SET last_message_time = ? WHERE jid = ?", (latest, chat_jid))

        for entry in parsed:
            ts_iso = entry["timestamp"].isoformat()
            minute_prefix = ts_iso[:16]
            content = entry["content"]
            sender = entry["sender"]
            is_from_me = 1 if sender.lower() in self_set else 0
            stable_hash = hashlib.sha256(f"{chat_jid}|{ts_iso}|{sender}|{content}".encode("utf-8")).hexdigest()[:24]
            msg_id = f"EXPORT_{stable_hash}"

            already = conn.execute(
                """
                SELECT 1 FROM messages
                WHERE chat_jid = ? AND (id = ? OR (substr(timestamp, 1, 16) = ? AND content = ?))
                LIMIT 1
                """,
                (chat_jid, msg_id, minute_prefix, content),
            ).fetchone()
            if already is not None:
                skipped += 1
                continue
            inserted += 1
            if not dry_run:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO messages
                    (id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename, message_kind, structured_data)
                    VALUES (?, ?, ?, ?, ?, ?, '', '', 'text', '{}')
                    """,
                    (msg_id, chat_jid, sender, content, ts_iso, is_from_me),
                )
        if not dry_run:
            conn.commit()
    return {"parsed": len(parsed), "inserted": inserted, "skipped": skipped}
