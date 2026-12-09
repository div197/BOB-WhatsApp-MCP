#!/usr/bin/env python3
"""Focused contracts for Python-to-bridge calls that do not contact WhatsApp."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bob_whatsapp_mcp import whatsapp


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
        with closing(sqlite3.connect(call_database)) as connection, connection:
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

    print("PASS: bridge query encoding, governed message/chat/rich/channel/Status/call contracts, media outcomes, and temporary audio cleanup")


if __name__ == "__main__":
    main()
