#!/usr/bin/env python3
"""Isolated tests for owner policy and chained audit behavior."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bob_whatsapp_mcp.paths import connect_sqlite
from bob_whatsapp_mcp.runtime_control import DraftStore, OwnerProfile, RuntimeControl


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        profile = OwnerProfile(
            profile_id="test-owner",
            owner_name="Test Owner",
            messages_db=str(root / "nonexistent.db"),
            bridge_api_base_url="http://127.0.0.1:8080/api",
            capabilities={"read": True, "write": True, "destructive": False},
            blocked_recipients=("blocked-recipient",),
        )
        runtime = RuntimeControl(profile, root)
        profile_path = runtime.initialize()
        assert json.loads(profile_path.read_text(encoding="utf-8"))["owner_name"] == "Test Owner"

        allowed, _ = runtime.authorize(tool="list_chats", capability="read", confirmed=False)
        assert allowed
        allowed, _ = runtime.authorize(tool="send_message", capability="write", confirmed=False)
        assert not allowed
        allowed, _ = runtime.authorize(tool="send_message", capability="write", confirmed=True)
        assert allowed
        allowed, _ = runtime.authorize(tool="revoke_message", capability="destructive", confirmed=True)
        assert not allowed
        allowed, _ = runtime.authorize(
            tool="send_message",
            capability="write",
            confirmed=True,
            subject="blocked-recipient",
            external=True,
        )
        assert not allowed

        valid, count, _ = runtime.verify_audit()
        assert valid and count == 5

        drafts = DraftStore(root)
        draft = drafts.create("test-recipient-a", "Exact reviewed text")
        drafts.approve(draft["id"])
        try:
            drafts.prepare_delivery(draft["id"], "test-recipient-a", "Changed text")
            raise AssertionError("changed text must not enter the outbox")
        except ValueError:
            pass
        queued = drafts.prepare_delivery(draft["id"], "test-recipient-a", "Exact reviewed text")
        assert queued["status"] == "queued"
        assert drafts.prepare_delivery(draft["id"], "test-recipient-a", "Exact reviewed text")["status"] == "queued"
        sending = drafts.begin_delivery(draft["id"])
        assert sending["status"] == "sending" and sending["attempts"] == 1
        ambiguous = drafts.finish_delivery(draft["id"], "ambiguous", "timeout")
        assert ambiguous["status"] == "ambiguous"
        try:
            drafts.begin_delivery(draft["id"])
            raise AssertionError("ambiguous delivery must not retry automatically")
        except ValueError:
            pass
        reconciled = drafts.reconcile_sent(draft["id"], "observed-whatsapp-message")
        assert reconciled["status"] == "sent"
        assert reconciled["whatsapp_message_id"] == "observed-whatsapp-message"
        try:
            drafts.reconcile_sent(draft["id"], "second-message")
            raise AssertionError("terminal delivery must not reconcile twice")
        except ValueError:
            pass

        retry_draft = drafts.create("test-recipient-b", "Retry-safe text")
        drafts.approve(retry_draft["id"])
        drafts.prepare_delivery(retry_draft["id"], "test-recipient-b", "Retry-safe text")
        drafts.begin_delivery(retry_draft["id"])
        drafts.finish_delivery(retry_draft["id"], "failed", "known safe failure")
        assert drafts.begin_delivery(retry_draft["id"])["attempts"] == 2
        assert drafts.finish_delivery(retry_draft["id"], "sent")["status"] == "sent"

        second_state = root / "second-owner"
        second_drafts = DraftStore(second_state)
        assert second_drafts.list() == []

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda index: runtime.record("concurrent_read", "read", "authorized", "test", str(index)), range(20)))
        valid, count, _ = runtime.verify_audit()
        assert valid and count == 25

        with connect_sqlite(runtime.control_path) as connection:
            event_json = connection.execute(
                "SELECT event_json FROM audit_events WHERE sequence = 2"
            ).fetchone()[0]
            changed = json.loads(event_json)
            changed["decision"] = "authorized"
            connection.execute(
                "UPDATE audit_events SET event_json = ? WHERE sequence = 2",
                (json.dumps(changed, sort_keys=True),),
            )
        valid, _, detail = runtime.verify_audit()
        assert not valid and "invalid event_hmac" in detail

        # Anti-ban burst pacing guard blocks immediate back-to-back external sends
        paced_profile = OwnerProfile(
            profile_id="paced",
            owner_name="Owner",
            messages_db=str(root / "messages.db"),
            bridge_api_base_url="http://127.0.0.1:0/api",
            capabilities={"read": True, "write": True, "destructive": False},
            min_seconds_between_external_sends=60,
        )
        paced_runtime = RuntimeControl(paced_profile, root / "paced-state")
        paced_runtime.initialize()
        first_ok, _ = paced_runtime.authorize(tool="send_message", capability="write", confirmed=True, subject="alice", external=True)
        assert first_ok
        # Even after 25 interleaved read tool calls, the anti-ban rate guard still sees the prior send.
        for idx in range(25):
            assert paced_runtime.authorize(tool="list_chats", capability="read", confirmed=False, subject=str(idx))[0]
        burst_ok, burst_reason = paced_runtime.authorize(tool="send_message", capability="write", confirmed=True, subject="bob", external=True)
        assert not burst_ok and "Anti-ban rate guard" in burst_reason

    print("PASS: owner profile, outbox, concurrent HMAC audit, policy, and tamper detection")


if __name__ == "__main__":
    main()
