#!/usr/bin/env python3
"""Focused contracts for Python-to-bridge calls that do not contact WhatsApp."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bob_whatsapp_mcp import whatsapp
from bob_whatsapp_mcp.paths import connect_sqlite


class SuccessfulResponse:
    status_code = 200
    text = ""

    @staticmethod
    def json() -> dict[str, object]:
        return {
            "success": True,
            "message": "accepted",
            "delivery_status": "sent",
            "message_id": "synthetic-message-id",
        }


class SuccessfulRevokeResponse(SuccessfulResponse):
    @staticmethod
    def json() -> dict[str, object]:
        return {
            "success": True,
            "message": "Message revoked",
            "delivery_status": "revoked",
            "message_id": "synthetic-message-id",
        }


class AmbiguousCommittedSendResponse(SuccessfulResponse):
    status_code = 500

    @staticmethod
    def json() -> dict[str, object]:
        return {
            "success": False,
            "message": "Delivery outcome is ambiguous; automatic retry blocked",
            "delivery_status": "ambiguous",
            "message_id": "preallocated-message-id",
        }


class SuccessfulDownloadResponse(SuccessfulResponse):
    @staticmethod
    def json() -> dict[str, object]:
        return {
            "success": True,
            "message": "Successfully downloaded image media",
            "filename": "synthetic-image.jpg",
            "path": "/private/media/synthetic-image.jpg",
        }


class ExpiredDownloadResponse(SuccessfulResponse):
    status_code = 500

    @staticmethod
    def json() -> dict[str, object]:
        return {
            "success": False,
            "message": "WhatsApp media is no longer available at its stored path",
            "error_code": "media_expired_or_unavailable",
            "retryable": False,
        }


class BadGatewayTextResponse:
    status_code = 502
    text = "Bad Gateway"

    @staticmethod
    def json() -> dict[str, object]:
        raise json.JSONDecodeError("Expecting value", "Bad Gateway", 0)


class PlainTextRejectedReadResponse:
    status_code = 400
    text = "phone must contain between 1 and 100 values\n"

    @staticmethod
    def json() -> dict[str, object]:
        raise json.JSONDecodeError("not JSON", "", 0)


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "source.wav"
        converted = Path(directory) / "converted.ogg"
        source.write_bytes(b"synthetic audio")

        def convert(_path: str) -> str:
            converted.write_bytes(b"synthetic opus")
            return str(converted)

        with (
            patch.object(whatsapp.audio, "convert_to_opus_ogg_temp", side_effect=convert),
            patch.object(whatsapp.requests, "post", return_value=SuccessfulResponse()) as post,
        ):
            success, message, delivery_status, message_id = whatsapp.send_audio_message(
                "15555550123", str(source), "synthetic-operation"
            )
        assert success and message == "accepted"
        assert delivery_status == "sent" and message_id == "synthetic-message-id"
        assert not converted.exists(), "converted temporary audio was not deleted"
        assert post.call_args.kwargs["json"]["media_path"].endswith("converted.ogg")

        with patch.object(whatsapp.requests, "post", return_value=AmbiguousCommittedSendResponse()):
            success, message, delivery_status, message_id = whatsapp.send_message(
                "15555550123", "synthetic text", "synthetic-ambiguous-operation"
            )
        assert not success and "ambiguous" in message.lower()
        assert delivery_status == "ambiguous"
        assert message_id == "preallocated-message-id"

        with patch.object(whatsapp.requests, "get", return_value=SuccessfulResponse()) as get:
            success, info = whatsapp.get_group_info("synthetic-group@g.us")
        assert success and info == {}
        assert get.call_args.kwargs["params"] == {"group_jid": "synthetic-group@g.us"}
        assert "?" not in get.call_args.args[0]

        with patch.object(whatsapp.requests, "post", return_value=SuccessfulRevokeResponse()) as post:
            success, message, revocation_status = whatsapp.revoke_message(
                "synthetic-chat@s.whatsapp.net", "synthetic-message-id", "synthetic-revoke-operation"
            )
        assert success and message == "Message revoked" and revocation_status == "revoked"
        assert post.call_args.kwargs["json"]["idempotency_key"] == "synthetic-revoke-operation"

        with patch.object(whatsapp.requests, "post", return_value=SuccessfulResponse()) as post:
            reply = whatsapp.reply_to_message(
                "synthetic-chat@s.whatsapp.net", "reply", "quoted-id",
                "sender@s.whatsapp.net", "quoted", "reply-operation",
            )
        assert reply["success"] and reply["message_id"] == "synthetic-message-id"
        assert post.call_args.args[0].endswith("/message/reply")
        assert post.call_args.kwargs["json"]["quoted_message_id"] == "quoted-id"

        with patch.object(whatsapp.requests, "post", return_value=SuccessfulResponse()) as post:
            edited = whatsapp.edit_message(
                "synthetic-chat@s.whatsapp.net", "message-id", "corrected", "edit-operation"
            )
        assert edited["success"]
        assert post.call_args.args[0].endswith("/message/edit")

        for state_name in ("archive", "pin", "mute"):
            with patch.object(whatsapp.requests, "post", return_value=SuccessfulResponse()) as post:
                state = whatsapp.set_chat_state(
                    state_name, "synthetic-chat@s.whatsapp.net", True, f"{state_name}-operation", 3600
                )
            assert state["success"]
            assert post.call_args.args[0].endswith(f"/chat/{state_name}")
            assert post.call_args.kwargs["json"]["duration_seconds"] == 3600

        with patch.object(whatsapp.requests, "post", return_value=SuccessfulResponse()) as post:
            starred = whatsapp.star_message(
                "synthetic-chat@s.whatsapp.net", "message-id", "sender@s.whatsapp.net",
                False, True, "star-operation",
            )
        assert starred["success"]
        assert post.call_args.kwargs["json"]["starred"] is True

        with patch.object(whatsapp.requests, "get", return_value=SuccessfulResponse()) as get:
            groups = whatsapp.list_joined_groups()
        assert groups["success"]
        assert get.call_args.args[0].endswith("/groups")

        with patch.object(whatsapp.requests, "get", return_value=SuccessfulResponse()) as get:
            whatsapp.get_group_invite(invite_code="exact-code")
        assert get.call_args.kwargs["params"] == {"code": "exact-code"}

        with patch.object(whatsapp.requests, "get", return_value=SuccessfulResponse()) as get:
            whatsapp.list_group_join_requests("synthetic-group@g.us")
        assert get.call_args.kwargs["params"] == {"group_jid": "synthetic-group@g.us"}

        with patch.object(whatsapp.requests, "post", return_value=SuccessfulResponse()) as post:
            group_action = whatsapp.perform_group_action(
                "participants", "group-operation", group_jid="synthetic-group@g.us",
                participants=["sender@s.whatsapp.net"], participant_action="promote",
            )
        assert group_action["success"]
        assert post.call_args.args[0].endswith("/group/action")
        assert post.call_args.kwargs["json"]["idempotency_key"] == "group-operation"
        assert post.call_args.kwargs["json"]["participant_action"] == "promote"

        with patch.object(whatsapp.requests, "get", return_value=SuccessfulResponse()) as get:
            account = whatsapp.read_account("registration", phone=["+15550001111", "+15550002222"])
        assert account["success"]
        assert get.call_args.args[0].endswith("/account")
        assert get.call_args.kwargs["params"]["phone"] == ["+15550001111", "+15550002222"]

        with patch.object(whatsapp.requests, "get", return_value=PlainTextRejectedReadResponse()):
            rejected = whatsapp.read_account("registration", phone=["+15550001111"] * 101)
        assert rejected == {
            "success": False,
            "message": "Bridge read rejected request (HTTP 400): phone must contain between 1 and 100 values",
        }

        with patch.object(whatsapp.requests, "post", return_value=SuccessfulResponse()) as post:
            privacy = whatsapp.perform_account_action(
                "set_privacy", "privacy-operation", privacy_type="online", privacy_value="match_last_seen"
            )
        assert privacy["success"]
        assert post.call_args.args[0].endswith("/account/action")
        assert post.call_args.kwargs["json"]["privacy_type"] == "online"

        with patch.object(whatsapp.requests, "post", return_value=SuccessfulResponse()) as post:
            rich = whatsapp.perform_rich_message(
                "poll", "rich-operation", recipient="synthetic-chat@s.whatsapp.net",
                question="Synthetic?", options=["A", "B"], selectable_count=1,
            )
        assert rich["success"]
        assert post.call_args.args[0].endswith("/rich/action")
        assert post.call_args.kwargs["json"]["idempotency_key"] == "rich-operation"
        assert post.call_args.kwargs["json"]["options"] == ["A", "B"]

        with patch.object(whatsapp.requests, "get", return_value=SuccessfulResponse()) as get:
            channels = whatsapp.read_channel("messages", channel_jid="123@newsletter", count=25)
        assert channels["success"]
        assert get.call_args.args[0].endswith("/channel")
        assert get.call_args.kwargs["params"]["action"] == "messages"

        with patch.object(whatsapp.requests, "post", return_value=SuccessfulResponse()) as post:
            channel_action = whatsapp.perform_channel_action(
                "mute", "channel-operation", channel_jid="123@newsletter", muted=True
            )
        assert channel_action["success"]
        assert post.call_args.args[0].endswith("/channel/action")
        assert post.call_args.kwargs["json"]["idempotency_key"] == "channel-operation"

        with patch.object(whatsapp.requests, "get", return_value=SuccessfulResponse()) as get:
            status_privacy = whatsapp.get_status_privacy()
        assert status_privacy["success"]
        assert get.call_args.args[0].endswith("/status/privacy")

        with patch.object(whatsapp.requests, "post", return_value=SuccessfulResponse()) as post:
            status_action = whatsapp.perform_status_action(
                "view", "status-operation", message_id="status-id",
                sender_jid="sender@s.whatsapp.net",
            )
        assert status_action["success"]
        assert post.call_args.args[0].endswith("/status/action")
        assert post.call_args.kwargs["json"]["idempotency_key"] == "status-operation"

        previous_database = whatsapp.MESSAGES_DB_PATH
        call_database = Path(directory) / "call-events.db"
        with connect_sqlite(call_database) as connection:
            connection.executescript(
                """
                CREATE TABLE call_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_id TEXT NOT NULL, event_type TEXT NOT NULL,
                    from_jid TEXT NOT NULL DEFAULT '', creator_jid TEXT NOT NULL DEFAULT '',
                    creator_alt_jid TEXT NOT NULL DEFAULT '', group_jid TEXT NOT NULL DEFAULT '',
                    media TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
                    occurred_at TIMESTAMP NOT NULL
                );
                INSERT INTO call_events
                (call_id, event_type, creator_jid, media, occurred_at)
                VALUES ('synthetic-call', 'offer', '15555550123@s.whatsapp.net', 'audio', CURRENT_TIMESTAMP);
                """
            )
        whatsapp.MESSAGES_DB_PATH = str(call_database)
        try:
            calls = whatsapp.list_call_events(limit=10)
        finally:
            whatsapp.MESSAGES_DB_PATH = previous_database
        assert calls["success"] and calls["available"] and len(calls["events"]) == 1
        assert calls["events"][0]["call_id"] == "synthetic-call"
        assert "audio" in calls["scope"] and "video" in calls["scope"]

        with patch.object(whatsapp.requests, "post", return_value=SuccessfulResponse()) as post:
            rejected = whatsapp.reject_incoming_call(
                "synthetic-call", "15555550123@s.whatsapp.net", "reject-operation"
            )
        assert rejected["success"]
        assert post.call_args.args[0].endswith("/call/reject")
        assert post.call_args.kwargs["json"]["idempotency_key"] == "reject-operation"

        with patch.object(whatsapp.requests, "post", return_value=SuccessfulDownloadResponse()):
            downloaded = whatsapp.download_media("synthetic-message-id", "synthetic-chat")
        assert downloaded == {
            "success": True,
            "message": "Media downloaded successfully",
            "file_path": "/private/media/synthetic-image.jpg",
            "filename": "synthetic-image.jpg",
        }

        with patch.object(whatsapp.requests, "post", return_value=ExpiredDownloadResponse()):
            expired = whatsapp.download_media("synthetic-message-id", "synthetic-chat")
        assert expired["error_code"] == "media_expired_or_unavailable"
        assert expired["retryable"] is False
        assert "private" not in expired["message"].lower()

        with patch.object(whatsapp.requests, "post", return_value=BadGatewayTextResponse()):
            ambiguous_mutation = whatsapp._post_governed_mutation(
                "/chat/mute",
                {"chat_jid": "15555550123@s.whatsapp.net", "idempotency_key": "mute-502"},
            )
            assert ambiguous_mutation["success"] is False
            assert ambiguous_mutation["delivery_status"] == "ambiguous"
            assert ambiguous_mutation["reconciliation_required"] is True

            revoked_ok, _, revoked_status = whatsapp.revoke_message(
                "15555550123@s.whatsapp.net",
                "synthetic-message-id",
                "revoke-502",
            )
            assert revoked_ok is False and revoked_status == "ambiguous"

        # Verify dynamic BOB_WHATSAPP_BRIDGE_TOKEN_FILE resolution in _bridge_headers
        dyn_token = Path(directory) / "dynamic.token"
        dyn_token.write_text("dyn-secret-123\n", encoding="utf-8")
        prev_tok_file = os.environ.get("BOB_WHATSAPP_BRIDGE_TOKEN_FILE")
        prev_tok_env = os.environ.pop("BOB_WHATSAPP_BRIDGE_TOKEN", None)
        os.environ["BOB_WHATSAPP_BRIDGE_TOKEN_FILE"] = str(dyn_token)
        try:
            hdrs = whatsapp._bridge_headers()
            assert hdrs["X-BOB-Bridge-Token"] == "dyn-secret-123"
        finally:
            if prev_tok_file is None:
                os.environ.pop("BOB_WHATSAPP_BRIDGE_TOKEN_FILE", None)
            else:
                os.environ["BOB_WHATSAPP_BRIDGE_TOKEN_FILE"] = prev_tok_file
            if prev_tok_env is not None:
                os.environ["BOB_WHATSAPP_BRIDGE_TOKEN"] = prev_tok_env

        # Verify read_downloaded_media handles audio voice notes with Ogg duration & optional base64
        audio_store = Path(directory) / "audio-store"
        audio_db = audio_store / "messages.db"
        audio_store.mkdir(parents=True)
        chat_jid = "15555550123@s.whatsapp.net"
        msg_id = "voice-msg-1"
        import hashlib, struct

        chat_hash = hashlib.sha256(chat_jid.encode()).hexdigest()[:16]
        msg_hash = hashlib.sha256(msg_id.encode()).hexdigest()[:16]
        media_dir = audio_store / "media" / chat_hash
        media_dir.mkdir(parents=True)
        opus_head = b"OpusHead" + bytes([1, 1, 0, 0]) + struct.pack("<I", 48000) + bytes(3)
        page1 = (
            b"OggS\x00\x02"
            + struct.pack("<Q", 0)
            + struct.pack("<III", 1, 0, 0)
            + bytes([1, len(opus_head)])
            + opus_head
        )
        page2 = (
            b"OggS\x00\x04"
            + struct.pack("<Q", 96000)
            + struct.pack("<III", 1, 1, 0)
            + bytes([1, 4])
            + b"\x00\x01\x02\x03"
        )
        (media_dir / f"media-{msg_hash}.ogg").write_bytes(page1 + page2)
        with closing(sqlite3.connect(audio_db)) as conn, conn:
            conn.execute("CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TIMESTAMP)")
            conn.execute(
                "CREATE TABLE messages (id TEXT, chat_jid TEXT, media_type TEXT, filename TEXT, PRIMARY KEY(id, chat_jid))"
            )
            conn.execute("INSERT INTO messages VALUES (?, ?, 'audio', 'voice.ogg')", (msg_id, chat_jid))
        prev_audio_db = whatsapp.MESSAGES_DB_PATH
        whatsapp.MESSAGES_DB_PATH = str(audio_db)
        try:
            with patch.object(whatsapp.shutil, "which", return_value=None):
                audio_res = whatsapp.read_downloaded_media(msg_id, chat_jid, include_audio_base64=True)
            assert audio_res["success"] is True and audio_res["kind"] == "audio"
            assert audio_res["duration_seconds"] == 2.0 and "audio_base64" in audio_res

            # Binary attachments (e.g., large video) must not trigger full read_bytes()
            vid_id = "video-msg-1"
            vid_hash = hashlib.sha256(vid_id.encode()).hexdigest()[:16]
            (media_dir / f"media-{vid_hash}.mp4").write_bytes(b"MP4DATA")
            with closing(sqlite3.connect(audio_db)) as conn, conn:
                conn.execute("INSERT INTO messages VALUES (?, ?, 'video', 'clip.mp4')", (vid_id, chat_jid))
            with patch.object(Path, "read_bytes", side_effect=AssertionError("must not read binary payload")):
                vid_res = whatsapp.read_downloaded_media(vid_id, chat_jid)
            assert vid_res["success"] is True and vid_res["kind"] == "binary" and vid_res["size_bytes"] == 7

            # Punctuation-heavy FTS5 fallback queries recover cleanly instead of raising syntax errors
            with closing(sqlite3.connect(audio_db)) as conn, conn:
                conn.execute("CREATE VIRTUAL TABLE messages_fts USING fts5(id, chat_jid, sender, content, timestamp)")
                conn.execute(
                    "INSERT INTO messages_fts VALUES (?, ?, 'alice', 'Invoice 100 due tomorrow', '2026-12-01T10:00:00Z')",
                    (msg_id, chat_jid),
                )
            with patch.object(whatsapp, "_should_read_via_bridge", return_value=False):
                fts_ok, fts_rows = whatsapp.search_historical_messages('invoice:100-due"', chat_jid)
            assert fts_ok is True and len(fts_rows) == 1

            # Ambient proxy env vars must be bypassed automatically on loopback calls
            with (
                patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9"}),
                patch.object(whatsapp.requests, "get", return_value=SuccessfulResponse()) as proxy_get,
            ):
                whatsapp.WHATSAPP_API_BASE_URL = "http://127.0.0.1:59999/api"
                resp = whatsapp._bridge_http_request("GET", "reads/chats", headers={"X-BOB-Bridge-Token": "tok"})
                assert resp.status_code == 200
                assert proxy_get.call_args.kwargs["proxies"] == {"http": None, "https": None}
        finally:
            whatsapp.MESSAGES_DB_PATH = prev_audio_db

        # Verify read-only GET recovers when bridge.runtime.json rotates port, while POST never retries
        rt_home = Path(directory) / "rt-home"
        rt_home.mkdir(parents=True)
        (rt_home / "bridge.runtime.json").write_text(
            json.dumps(
                {
                    "api_base_url": "http://127.0.0.1:59999/api",
                    "store_dir": str(audio_store),
                }
            ),
            encoding="utf-8",
        )
        prev_home = os.environ.get("BOB_WHATSAPP_HOME")
        prev_url = whatsapp.WHATSAPP_API_BASE_URL
        prev_uds = whatsapp.WHATSAPP_BRIDGE_UDS
        os.environ["BOB_WHATSAPP_HOME"] = str(rt_home)
        whatsapp.WHATSAPP_API_BASE_URL = "http://127.0.0.1:50001/api"
        whatsapp.WHATSAPP_BRIDGE_UDS = ""
        try:
            seen_urls: list[str] = []

            def fake_get(url: str, **kwargs: object) -> object:
                seen_urls.append(url)
                if url.startswith("http://127.0.0.1:50001/"):
                    raise whatsapp.requests.ConnectionError("stale port")
                return SuccessfulDownloadResponse()

            post_urls: list[str] = []

            def fake_post(url: str, **kwargs: object) -> object:
                post_urls.append(url)
                raise whatsapp.requests.ConnectionError("ambiguous")

            with patch.object(whatsapp.requests, "get", side_effect=fake_get):
                resp = whatsapp._bridge_http_request("GET", "reads/chats", headers={"X-BOB-Bridge-Token": "tok"})
                assert resp.status_code == 200
            assert seen_urls == [
                "http://127.0.0.1:50001/api/reads/chats",
                "http://127.0.0.1:59999/api/reads/chats",
            ]

            # Full bridge GET URLs (e.g. list_joined_groups / _get_bridge_data) must also recover when port shifts
            seen_urls.clear()
            whatsapp.WHATSAPP_API_BASE_URL = "http://127.0.0.1:50001/api"
            whatsapp.WHATSAPP_BRIDGE_UDS = ""
            with patch.object(whatsapp.requests, "get", side_effect=fake_get):
                groups_res = whatsapp.list_joined_groups()
                assert groups_res["success"] is True
            assert seen_urls == [
                "http://127.0.0.1:50001/api/groups",
                "http://127.0.0.1:59999/api/groups",
            ]

            with patch.object(whatsapp.requests, "post", side_effect=fake_post):
                try:
                    whatsapp._bridge_http_request("POST", "send", json_payload={}, headers={"X-BOB-Bridge-Token": "tok"})
                    raise AssertionError("POST must not retry on ConnectionError")
                except whatsapp.requests.ConnectionError:
                    pass
            assert post_urls == ["http://127.0.0.1:59999/api/send"]

            # search_historical_messages must honor dynamic BOB_WHATSAPP_MESSAGES_DB even when MESSAGES_DB_PATH is absent
            dyn_fts_db = Path(directory) / "dyn-fts.db"
            with connect_sqlite(dyn_fts_db) as conn:
                conn.executescript(
                    """
                    CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT);
                    CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TEXT, is_from_me INTEGER);
                    CREATE VIRTUAL TABLE messages_fts USING fts5(id, chat_jid, sender, content, timestamp);
                    INSERT INTO chats VALUES ('15550009999@s.whatsapp.net', 'Dyn Test', '2026-12-15 10:00:00');
                    INSERT INTO messages VALUES ('dyn1', '15550009999@s.whatsapp.net', '15550009999@s.whatsapp.net', 'nishkaam clarity token', '2026-12-15 10:00:00', 0);
                    INSERT INTO messages_fts VALUES ('dyn1', '15550009999@s.whatsapp.net', '15550009999@s.whatsapp.net', 'nishkaam clarity token', '2026-12-15 10:00:00');
                    """
                )
            prev_db_global = whatsapp.MESSAGES_DB_PATH
            prev_db_initial = whatsapp._INITIAL_MESSAGES_DB_PATH
            prev_db_env = os.environ.get("BOB_WHATSAPP_MESSAGES_DB")
            sentinel_missing = str(Path(directory) / "nonexistent-import-time.db")
            whatsapp._INITIAL_MESSAGES_DB_PATH = sentinel_missing
            whatsapp.MESSAGES_DB_PATH = sentinel_missing
            os.environ["BOB_WHATSAPP_MESSAGES_DB"] = str(dyn_fts_db)
            try:
                ok_fts, hits = whatsapp.search_historical_messages("nishkaam")
                assert ok_fts is True and len(hits) == 1 and hits[0]["id"] == "dyn1"
            finally:
                whatsapp._INITIAL_MESSAGES_DB_PATH = prev_db_initial
                whatsapp.MESSAGES_DB_PATH = prev_db_global
                if prev_db_env is None:
                    os.environ.pop("BOB_WHATSAPP_MESSAGES_DB", None)
                else:
                    os.environ["BOB_WHATSAPP_MESSAGES_DB"] = prev_db_env

            # download_media recovers cleanly from stale port via bridge.runtime.json, while mutations do not
            fresh_state = Path(directory) / "fresh-download-state"
            fresh_state.mkdir(parents=True)
            (fresh_state / "bridge.runtime.json").write_text(
                json.dumps({"api_base_url": "http://127.0.0.1:49999/api"}),
                encoding="utf-8",
            )
            os.environ["BOB_WHATSAPP_HOME"] = str(fresh_state)
            whatsapp.WHATSAPP_API_BASE_URL = "http://127.0.0.1:48888/api"
            seen_download_urls = []

            def fake_post(url, **kwargs):
                seen_download_urls.append(url)
                if "48888" in url:
                    raise whatsapp.requests.ConnectionError("stale port")
                return SuccessfulDownloadResponse()

            with patch.object(whatsapp.requests, "post", side_effect=fake_post):
                recovered_dl = whatsapp.download_media("m-stale", "c-stale")
            assert recovered_dl["success"] is True and len(seen_download_urls) == 2 and "49999" in seen_download_urls[1]
        finally:
            whatsapp.WHATSAPP_API_BASE_URL = prev_url
            whatsapp.WHATSAPP_BRIDGE_UDS = prev_uds
            os.environ["BOB_WHATSAPP_API_BASE_URL"] = prev_url
            if prev_home is None:
                os.environ.pop("BOB_WHATSAPP_HOME", None)
            else:
                os.environ["BOB_WHATSAPP_HOME"] = prev_home

    print("PASS: bridge query encoding, governed message/chat/rich/channel/Status/call contracts, media outcomes, and temporary audio cleanup")


if __name__ == "__main__":
    main()
