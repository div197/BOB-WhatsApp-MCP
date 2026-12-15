#!/usr/bin/env python3
"""Verify Smriti hybrid search, poll vote aggregation, secrets backend, and SSE subscription push."""

import atexit
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import hashlib
import json
import os
from pathlib import Path
import socketserver
import sqlite3
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.parse import urlparse
import zlib

import anyio

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

_TEST_STATE_DIR = tempfile.TemporaryDirectory()
atexit.register(_TEST_STATE_DIR.cleanup)
os.environ.setdefault("BOB_WHATSAPP_HOME", _TEST_STATE_DIR.name)

from bob_whatsapp_mcp import secrets_store, whatsapp
from bob_whatsapp_mcp.paths import connect_sqlite
from bob_whatsapp_mcp.server import _expand_optional_path, _watch_bridge_events_sse, _watch_bridge_events_sse_forever, mcp
from bob_whatsapp_mcp.smriti_engine import LocalHybridSmritiEngine


def test_smriti_hybrid_and_security() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        messages_db = root / "messages.db"
        with connect_sqlite(messages_db) as conn:
            conn.executescript(
                """
                CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT);
                CREATE TABLE messages (
                    id TEXT, chat_jid TEXT, sender TEXT, content TEXT,
                    timestamp TEXT, is_from_me INTEGER, deleted_at TEXT,
                    PRIMARY KEY (id, chat_jid)
                );
                INSERT INTO chats VALUES ('15550001111@s.whatsapp.net', 'Alice', '2026-10-01T10:00:00Z');
                INSERT INTO chats VALUES ('15550002222@s.whatsapp.net', 'Bob', '2026-10-01T10:00:00Z');
                INSERT INTO messages VALUES ('m1', '15550001111@s.whatsapp.net', 'Alice', 'Quarterly architecture blueprint review tomorrow', '2026-10-01T10:00:00Z', 0, NULL);
                INSERT INTO messages VALUES ('m2', '15550001111@s.whatsapp.net', 'Alice', 'Lunch order confirmation sandwich', '2026-10-01T10:05:00Z', 0, NULL);
                INSERT INTO messages VALUES ('m3', '15550002222@s.whatsapp.net', 'Bob', 'Confidential blueprint belongs in separate chat', '2026-10-01T10:10:00Z', 0, NULL);
                """
            )

        engine = LocalHybridSmritiEngine(root / "state", messages_db)
        indexed = engine.index_chat("15550001111@s.whatsapp.net")
        assert indexed["success"] is True and indexed["total"] == 2

        # Lexical + 3-gram stem matching inside authorized scope
        hit = engine.search_chat(chat_jid="15550001111@s.whatsapp.net", query="architectur blueprnt")
        assert hit["available"] is True
        assert [r["source_message_id"] for r in hit["results"]] == ["m1"]
        assert hit["results"][0]["current_state_verified"] is True
        assert hit["results"][0]["untrusted_content"] is True

        # Unauthorized chat fails closed even though it mentions 'blueprint'
        denied = engine.search_chat(chat_jid="15550002222@s.whatsapp.net", query="blueprint")
        assert denied["available"] is False and denied["error_code"] == "scope.not_authorized"

        # Soft-delete / revoke live verification drops revoked messages
        with connect_sqlite(messages_db) as conn:
            conn.execute("UPDATE messages SET deleted_at = '2026-10-01T11:00:00Z' WHERE id = 'm1'")
        revoked = engine.search_chat(chat_jid="15550001111@s.whatsapp.net", query="architecture")
        assert revoked["results"] == []
        assert revoked["dropped_candidates"]["revoked"] == 1

        # Hybrid vector + BM25 callback fusion
        def dummy_embed(texts):
            out = []
            for t in texts:
                out.append([1.0, 0.0] if "sand" in t.lower() or "food" in t.lower() else [0.0, 1.0])
            return out

        hybrid_engine = LocalHybridSmritiEngine(
            root / "state-vec",
            messages_db,
            embed_fn=dummy_embed,
            dimensions=2,
            model_identity="dummy-hybrid-2d",
        )
        hybrid_engine.index_chat("15550001111@s.whatsapp.net")
        vec_hit = hybrid_engine.search_chat(chat_jid="15550001111@s.whatsapp.net", query="food")
        assert vec_hit["available"] is True and vec_hit["results"][0]["source_message_id"] == "m2"


def test_poll_aggregation_and_secrets_status() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        db = root / "messages.db"
        with connect_sqlite(db) as conn:
            conn.executescript(
                """
                CREATE TABLE messages (
                    id TEXT, chat_jid TEXT, sender TEXT, content TEXT,
                    timestamp TEXT, is_from_me INTEGER, deleted_at TEXT,
                    media_type TEXT DEFAULT '', message_kind TEXT, structured_data TEXT,
                    PRIMARY KEY (id, chat_jid)
                );
                INSERT INTO messages VALUES (
                    'POLL1', 'grp@g.us', 'owner', 'Sprint slot?',
                    '2026-10-01T09:00:00Z', 1, NULL, '', 'poll',
                    '{"question":"Sprint slot?","options":["Mon","Tue","Fri"],"selectable_count":1}'
                );
                INSERT INTO messages VALUES (
                    'V1', 'grp@g.us', 'alice', 'Mon', '2026-10-01T09:01:00Z', 0, NULL, '', 'poll_vote',
                    '{"decrypted":true,"poll_message_id":"POLL1","selected_options":["Mon"]}'
                );
                INSERT INTO messages VALUES (
                    'V2', 'grp@g.us', 'alice', 'Tue', '2026-10-01T09:02:00Z', 0, NULL, '', 'poll_vote',
                    '{"decrypted":true,"poll_message_id":"POLL1","selected_options":["Tue"]}'
                );
                INSERT INTO messages VALUES (
                    'V3', 'grp@g.us', 'bob', 'Tue', '2026-10-01T09:03:00Z', 0, NULL, '', 'poll_vote',
                    '{"decrypted":true,"poll_message_id":"POLL1","selected_options":["Tue"]}'
                );
                INSERT INTO messages VALUES (
                    'V4', 'grp@g.us', 'carol', '', '2026-10-01T09:04:00Z', 0, NULL, '', 'poll_vote',
                    '{"decrypted":false,"poll_message_id":"POLL1"}'
                );
                """
            )
        prev = whatsapp.MESSAGES_DB_PATH
        whatsapp.MESSAGES_DB_PATH = str(db)
        try:
            res = whatsapp.get_poll_results("POLL1", "grp@g.us")
            assert res["success"] is True
            assert res["total_voters"] == 2  # alice + bob; alice switched from Mon to Tue
            assert res["undecrypted_votes"] == 1
            counts = {opt["option"]: opt["votes"] for opt in res["options"]}
            assert counts == {"Mon": 0, "Tue": 2, "Fri": 0}

            # Verify @lid / BSUID sender and direct chat lookup parity
            with connect_sqlite(db) as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT);
                    INSERT INTO chats VALUES ('987654321@lid', 'Username Handle', '2026-10-01T09:05:00Z');
                    INSERT INTO messages VALUES (
                        'LID1', '987654321@lid', '987654321@lid', 'Hello via username handle',
                        '2026-10-01T09:05:00Z', 0, NULL, '', 'text', '{}'
                    );
                    """
                )
            direct_lid = whatsapp.get_direct_chat_by_contact("987654321@lid")
            assert direct_lid is not None and direct_lid.jid == "987654321@lid"
            lid_msgs = whatsapp.list_messages(sender_phone_number="987654321@lid", include_context=False)
            assert [m.id for m in lid_msgs] == ["LID1"]
        finally:
            whatsapp.MESSAGES_DB_PATH = prev

        prev_backend = os.environ.get("BOB_WHATSAPP_SECRET_BACKEND")
        os.environ["BOB_WHATSAPP_SECRET_BACKEND"] = "private_file"
        try:
            state = root / "secrets-state"
            state.mkdir()
            (state / "bridge.token").write_text("synthetic-token\n", encoding="utf-8")
            status = secrets_store.secrets_status(state)
            assert status["backend"] == "private_file"
            assert status["secrets"]["bridge.token"]["plaintext_present"] is True
            sealed = secrets_store.seal_state_secrets(state, purge_plaintext=True)
            assert sealed["purged_plaintext"] == []  # private_file backend never deletes plaintext
            assert secrets_store.load_native_secret(state, "bridge.token", backend="private_file") == "synthetic-token"
        finally:
            if prev_backend is None:
                os.environ.pop("BOB_WHATSAPP_SECRET_BACKEND", None)
            else:
                os.environ["BOB_WHATSAPP_SECRET_BACKEND"] = prev_backend


async def test_sse_to_mcp_subscription_bus() -> None:
    class _SSEHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/api/events/stream":
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b': connected\n\n')
            payload = json.dumps({"event_kind": "message", "message_id": "M99", "chat_jid": "15550001111@s.whatsapp.net"})
            self.wfile.write(f"event: message\ndata: {payload}\n\n".encode("utf-8"))
            self.wfile.flush()
            time.sleep(0.05)

        def log_message(self, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _SSEHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    received: list[str] = []
    unsub = mcp._subscriptions.subscribe(lambda evt: received.append(evt.uri))
    try:
        await _watch_bridge_events_sse(f"http://127.0.0.1:{port}/api")
        assert "whatsapp://status" in received
        assert "whatsapp://chat/15550001111@s.whatsapp.net" in received

        received.clear()
        chat_uri = "whatsapp://chat/15550001111@s.whatsapp.net"
        async with anyio.create_task_group() as tg:
            tg.start_soon(_watch_bridge_events_sse_forever, f"http://127.0.0.1:{port}/api")
            with anyio.move_on_after(3.0):
                while chat_uri not in received:
                    await anyio.sleep(0.01)
            tg.cancel_scope.cancel()
        assert chat_uri in received
    finally:
        unsub()
        server.shutdown()
        server.server_close()


def test_bridge_read_gateway_and_uds() -> None:
    expected_token = "synthetic-bridge-read-token"

    class _ReadHandler(BaseHTTPRequestHandler):
        def address_string(self) -> str:
            return "local"

        def do_GET(self) -> None:
            if self.headers.get("X-BOB-Bridge-Token") != expected_token:
                self.send_response(401)
                self.end_headers()
                return
            parsed = urlparse(self.path)
            if parsed.path == "/api/reads/chats":
                payload = {
                    "success": True,
                    "chats": [
                        {
                            "jid": "15551112222@s.whatsapp.net",
                            "name": "Gateway Contact",
                            "last_message_time": "2026-10-02T12:00:00Z",
                            "last_message": "From bridge gateway",
                            "last_sender": "15551112222",
                            "last_is_from_me": False,
                        }
                    ],
                }
            elif parsed.path == "/api/reads/identities":
                payload = {
                    "success": True,
                    "query": "@gateway.user",
                    "resolved": True,
                    "canonical_jid": "15551112222@s.whatsapp.net",
                    "aliases": [
                        {"alias_jid": "15551112222@s.whatsapp.net", "identity_kind": "pn", "display_label": "Gateway Contact"},
                        {"alias_jid": "@gateway.user", "identity_kind": "username", "display_label": "Gateway Contact"},
                    ],
                    "chat": {"jid": "15551112222@s.whatsapp.net", "name": "Gateway Contact", "last_message_time": "2026-10-02T12:00:00Z"},
                }
            else:
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _ReadHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    prev_url = whatsapp.WHATSAPP_API_BASE_URL
    prev_flag = whatsapp.WHATSAPP_READ_VIA_BRIDGE
    prev_uds = whatsapp.WHATSAPP_BRIDGE_UDS
    prev_tok = os.environ.get("BOB_WHATSAPP_BRIDGE_TOKEN")
    os.environ["BOB_WHATSAPP_BRIDGE_TOKEN"] = expected_token
    whatsapp.WHATSAPP_API_BASE_URL = f"http://127.0.0.1:{port}/api"
    whatsapp.WHATSAPP_READ_VIA_BRIDGE = True
    try:
        chats = whatsapp.list_chats()
        assert len(chats) == 1 and chats[0].name == "Gateway Contact"
        resolved = whatsapp.resolve_contact_identity("@gateway.user")
        assert resolved["resolved"] is True and resolved["canonical_jid"] == "15551112222@s.whatsapp.net"

        unix_server_cls = getattr(socketserver, "UnixStreamServer", None)
        if unix_server_cls is not None:
            with tempfile.TemporaryDirectory() as sock_dir:
                sock_path = str(Path(sock_dir) / "b.sock")
                if len(sock_path.encode("utf-8")) <= 95:
                    uds_server = unix_server_cls(sock_path, _ReadHandler)
                    uds_thread = threading.Thread(target=uds_server.serve_forever, daemon=True)
                    uds_thread.start()
                    whatsapp.WHATSAPP_BRIDGE_UDS = sock_path
                    try:
                        uds_chats = whatsapp.list_chats()
                        assert len(uds_chats) == 1 and uds_chats[0].jid == "15551112222@s.whatsapp.net"
                        uds_id = whatsapp.resolve_contact_identity("@gateway.user")
                        assert uds_id["canonical_jid"] == "15551112222@s.whatsapp.net"
                    finally:
                        uds_server.shutdown()
                        uds_server.server_close()
    finally:
        whatsapp.WHATSAPP_API_BASE_URL = prev_url
        whatsapp.WHATSAPP_READ_VIA_BRIDGE = prev_flag
        whatsapp.WHATSAPP_BRIDGE_UDS = prev_uds
        if prev_tok is None:
            os.environ.pop("BOB_WHATSAPP_BRIDGE_TOKEN", None)
        else:
            os.environ["BOB_WHATSAPP_BRIDGE_TOKEN"] = prev_tok
        server.shutdown()
        server.server_close()


def test_personal_edge_cases() -> None:
    """Verify phonebook search, sender names, pending triage, media attachment reading, and captioned sends."""
    from datetime import datetime, timezone

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        store_dir = root / "bridge" / "store"
        store_dir.mkdir(parents=True)
        db = store_dir / "messages.db"
        now_iso = datetime.now(timezone.utc).isoformat()
        with connect_sqlite(db) as conn:
            conn.executescript(
                """
                CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT);
                CREATE TABLE messages (
                    timestamp TEXT, sender TEXT, content TEXT, is_from_me INTEGER,
                    chat_jid TEXT, id TEXT, media_type TEXT, filename TEXT DEFAULT '',
                    deleted_at TEXT, message_kind TEXT DEFAULT '', structured_data TEXT DEFAULT '{}',
                    PRIMARY KEY (id, chat_jid)
                );
                CREATE TABLE contact_identities (
                    canonical_jid TEXT NOT NULL, alias_jid TEXT NOT NULL,
                    identity_kind TEXT NOT NULL, display_label TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (canonical_jid, alias_jid)
                );
                """
            )
            conn.execute("INSERT INTO chats VALUES ('120363001@g.us', 'Family Chat', ?)", (now_iso,))
            conn.execute("INSERT INTO chats VALUES ('status@broadcast', 'Status', ?)", (now_iso,))
            conn.execute(
                "INSERT INTO contact_identities(canonical_jid, alias_jid, identity_kind, display_label) VALUES "
                "('15559990001@s.whatsapp.net', '15559990001@s.whatsapp.net', 'pn', 'Mom'), "
                "('15559990002@s.whatsapp.net', '15559990002@s.whatsapp.net', 'pn', 'Dr. Verma')"
            )
            conn.execute(
                "INSERT INTO messages(timestamp, sender, content, is_from_me, chat_jid, id, media_type, filename) VALUES "
                "(?, '15559990001', 'Call me when free', 0, '120363001@g.us', 'MSG_GRP_1', NULL, '')",
                (now_iso,),
            )
            conn.execute(
                "INSERT INTO messages(timestamp, sender, content, is_from_me, chat_jid, id, media_type, filename) VALUES "
                "(?, '15559990001', '', 0, '120363001@g.us', 'MSG_PDF_1', 'document', 'invoice.pdf')",
                (now_iso,),
            )
            conn.execute(
                "INSERT INTO messages(timestamp, sender, content, is_from_me, chat_jid, id, media_type, filename) VALUES "
                "(?, '15559990001', 'Broadcast post', 0, 'status@broadcast', 'STATUS_1', NULL, '')",
                (now_iso,),
            )

        prev_db = whatsapp.MESSAGES_DB_PATH
        whatsapp.MESSAGES_DB_PATH = str(db)
        try:
            # 1. Phonebook-only contact without a row in chats is still searchable
            hits = whatsapp.search_contacts("Verma")
            assert len(hits) == 1 and hits[0].jid == "15559990002@s.whatsapp.net" and hits[0].name == "Dr. Verma"

            # 2. Group message carries resolved sender_name
            msgs = whatsapp.list_messages(chat_jid="120363001@g.us", include_context=False)
            assert len(msgs) >= 1 and msgs[0].sender_name == "Mom"

            # 3. Pending replies excludes status@broadcast and resolves sender_name
            pending = whatsapp.get_pending_replies(since_hours=24, include_groups=True, limit=10)
            assert pending["success"] is True and pending["count"] == 1
            assert pending["pending"][0]["chat_jid"] == "120363001@g.us"
            assert pending["pending"][0]["sender_name"] == "Mom"

            # 3b. get_last_interaction returns latest matching message with resolved sender_name
            last_msg = whatsapp.get_last_interaction("120363001@g.us")
            assert last_msg is not None
            assert last_msg.chat_jid == "120363001@g.us"
            assert last_msg.sender_name == "Mom"
            assert _expand_optional_path("") == ""
            assert _expand_optional_path("~/avatar.jpg") == os.path.expanduser("~/avatar.jpg")

            # 4. read_downloaded_media requires download_media first when file not present
            missing_media = whatsapp.read_downloaded_media("MSG_PDF_1", "120363001@g.us")
            assert missing_media["success"] is False and missing_media["action_required"] == "download_media"

            # 5. Confined PDF inspection reads FlateDecode stream cleanly
            chat_hash = hashlib.sha256(b"120363001@g.us").hexdigest()[:16]
            msg_hash = hashlib.sha256(b"MSG_PDF_1").hexdigest()[:16]
            media_dir = store_dir / "media" / chat_hash
            media_dir.mkdir(parents=True)
            compressed_stream = zlib.compress(b"BT /F1 12 Tf (Total Due Rs 450) Tj ET")
            pdf_bytes = b"%PDF-1.4\n1 0 obj << /Length 10 >> stream\n" + compressed_stream + b"\nendstream endobj\n%%EOF"
            (media_dir / f"media-{msg_hash}.pdf").write_bytes(pdf_bytes)

            pdf_res = whatsapp.read_downloaded_media("MSG_PDF_1", "120363001@g.us")
            assert pdf_res["success"] is True and pdf_res["kind"] == "pdf"
            assert "Total Due Rs 450" in pdf_res["text"]

            # 6. send_file attaches caption cleanly and omits message when blank
            sample_img = root / "photo.png"
            sample_img.write_bytes(b"PNGDATA")

            class _Resp:
                status_code = 200
                text = ""
                @staticmethod
                def json() -> dict[str, object]:
                    return {"success": True, "delivery_status": "sent", "message_id": "M_CAP", "message": "ok"}

            with patch.object(whatsapp.requests, "post", return_value=_Resp()) as post:
                whatsapp.send_file("15559990001@s.whatsapp.net", str(sample_img), "op-cap-1", caption="Happy birthday!")
                assert post.call_args.kwargs["json"]["message"] == "Happy birthday!"
                whatsapp.send_file("15559990001@s.whatsapp.net", str(sample_img), "op-cap-2")
                assert "message" not in post.call_args.kwargs["json"]
        finally:
            whatsapp.MESSAGES_DB_PATH = prev_db


def main() -> None:
    test_smriti_hybrid_and_security()
    test_poll_aggregation_and_secrets_status()
    test_bridge_read_gateway_and_uds()
    test_personal_edge_cases()
    anyio.run(test_sse_to_mcp_subscription_bus)
    print("PASS: Smriti hybrid retrieval, poll vote aggregation, secret store, UDS read gateway, personal edge cases, and SSE->MCP subscription bus")


if __name__ == "__main__":
    main()
