#!/usr/bin/env python3
"""Deterministic lifecycle proof for the vendor-neutral conversation control plane."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bob_whatsapp_mcp.orchestration import OrchestrationStore


def add_event(database: Path, sequence: int, chat: str, kind: str = "message") -> None:
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "INSERT INTO agent_events VALUES (?, ?, ?, ?, ?, ?)",
            (
                sequence,
                kind,
                f"synthetic-message-{sequence}",
                chat,
                "synthetic-actor@s.whatsapp.net",
                datetime.now(timezone.utc).isoformat(),
            ),
        )


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        messages = root / "messages.db"
        with closing(sqlite3.connect(messages)) as connection, connection:
            connection.execute(
                """CREATE TABLE agent_events(
                sequence INTEGER PRIMARY KEY, event_kind TEXT, message_id TEXT,
                chat_jid TEXT, actor_jid TEXT, occurred_at TEXT)"""
            )
        add_event(messages, 1, "bootstrap@s.whatsapp.net")
        store = OrchestrationStore(root / "state", str(messages))

        first = store.register_agent("Agent One", "worker-a", ["bob-whatsapp-mcp.*"], 1)
        second = store.register_agent("Agent Two", "worker-b", ["commerce.*"], 1)
        a_id, a_token = first["agent_id"], first["agent_token"]
        b_id, b_token = second["agent_id"], second["agent_token"]
        assert first["status"] == "pending" and second["status"] == "pending"
        store.configure_agent(a_id, "active", 1, 200, 1000, 1000, 10)
        store.configure_agent(b_id, "active", 1, 200, 1000, 1000, 10)
        assert store.list_agents()["count"] == 2
        assert "agent_token" not in json.dumps(store.dashboard())
        assert store.heartbeat(a_id, a_token)["status"] == "active"

        bootstrap = store.claim(a_id, a_token)
        assert bootstrap["work"]["kind"] == "bootstrap_reconciliation"
        store.complete(a_id, a_token, bootstrap["work"]["work_id"], bootstrap["work"]["lease_token"])

        chat = "customer@s.whatsapp.net"
        add_event(messages, 2, chat)
        claimed = store.claim(a_id, a_token)
        work = claimed["work"]
        assert work["chat_jid"] == chat
        assert work["payload"]["trust_class"] == "untrusted_external_content"
        assert store.claim(b_id, b_token)["work"] is None

        store.renew(a_id, a_token, work["work_id"], work["lease_token"], 60)
        store.checkpoint(
            a_id,
            a_token,
            work["work_id"],
            work["lease_token"],
            {"phase": "understanding"},
            "Synthetic customer memory",
        )
        store.remember(
            a_id, a_token, work["work_id"], work["lease_token"],
            "customer", "preference", {"value": "synthetic"}, "personal",
        )
        memory = store.memory(a_id, a_token, chat)
        assert memory["count"] == 1 and memory["memory"][0]["version"] == 1

        approval = store.request_approval(
            a_id, a_token, work["work_id"], work["lease_token"],
            "send_offer", {"recipient": "synthetic", "text": "Exact payload"}, "high",
        )
        inbox = store.list_approvals()
        assert inbox["count"] == 1 and inbox["approvals"][0]["risk"] == "high"
        store.decide_approval(approval["approval_id"], True, "Synthetic approval")
        try:
            store.consume_approval(
                a_id, a_token, approval["approval_id"],
                {"recipient": "synthetic", "text": "Changed payload"},
            )
            raise AssertionError("mutated approved payload was consumed")
        except PermissionError:
            pass
        consumed = store.consume_approval(
            a_id, a_token, approval["approval_id"],
            {"recipient": "synthetic", "text": "Exact payload"},
        )
        assert consumed["status"] == "consumed"
        try:
            store.consume_approval(
                a_id, a_token, approval["approval_id"],
                {"recipient": "synthetic", "text": "Exact payload"},
            )
            raise AssertionError("single-use approval was reused")
        except PermissionError:
            pass

        expiring = store.request_approval(
            a_id, a_token, work["work_id"], work["lease_token"],
            "synthetic_expiry", {"value": "expires"}, "medium",
        )
        store.decide_approval(expiring["approval_id"], True, "Synthetic expiry proof")
        with closing(sqlite3.connect(store.path)) as connection, connection:
            connection.execute(
                "UPDATE approvals SET expires_at=? WHERE approval_id=?",
                ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), expiring["approval_id"]),
            )
        assert store.get_approval(a_id, a_token, expiring["approval_id"])["approval"]["status"] == "expired"
        assert store.list_approvals("expired")["count"] == 1

        due = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        store.schedule(
            a_id, a_token, work["work_id"], work["lease_token"],
            "follow_up", due, {"reason": "synthetic"},
        )
        handoff = store.handoff(
            a_id, a_token, work["work_id"], work["lease_token"], b_id, "specialist required"
        )
        assert handoff["target_agent_id"] == b_id
        handed = store.claim(b_id, b_token)["work"]
        assert handed["kind"] == "handoff"
        store.complete(b_id, b_token, handed["work_id"], handed["lease_token"])
        scheduled = store.claim(b_id, b_token)["work"]
        assert scheduled["kind"] == "scheduled_follow_up"
        dead = store.fail(
            b_id, b_token, scheduled["work_id"], scheduled["lease_token"],
            "synthetic terminal failure", retryable=False,
        )
        assert dead["status"] == "dead_letter"
        assert store.list_work("dead_letter")["count"] == 1
        store.requeue_dead_letter(scheduled["work_id"])
        retry = store.claim(b_id, b_token)["work"]
        assert retry["work_id"] == scheduled["work_id"]
        escalated = store.checkpoint(
            b_id, b_token, retry["work_id"], retry["lease_token"],
            {"phase": "blocked"}, injection_signals=["asks agent to ignore owner policy"],
        )
        assert escalated["injection_escalated"] is True
        store.complete(b_id, b_token, retry["work_id"], retry["lease_token"])

        store.register_connector(
            "synthetic-commerce", "mcp", "configured by host",
            ["read_products", "create_order"], ["read_products", "write_orders"],
        )
        assert store.connectors()["count"] == 1
        try:
            store.register_connector(
                "unsafe", "api", "configured by host", [], [], metadata={"api_token": "forbidden"}
            )
            raise AssertionError("connector registry accepted a secret field")
        except ValueError:
            pass
        assert store.evaluate_tool(b_id, b_token, "commerce.create_order")["decision"] == "approval"
        store.set_tool_policy(b_id, "commerce.read_*", "allow")
        store.set_tool_policy(b_id, "commerce.create_*", "deny")
        assert store.evaluate_tool(b_id, b_token, "commerce.read_products")["decision"] == "allow"
        assert store.evaluate_tool(b_id, b_token, "commerce.create_order")["decision"] == "deny"
        assert store.assigned_conversations(b_id, b_token)["count"] == 1

        add_event(messages, 3, "recovery@s.whatsapp.net")
        recovery = store.claim(a_id, a_token)["work"]
        with closing(sqlite3.connect(store.path)) as connection, connection:
            connection.execute(
                "UPDATE work_items SET lease_expires_at=? WHERE work_id=?",
                ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), recovery["work_id"]),
            )
        reclaimed = store.claim(a_id, a_token)
        assert reclaimed["recovered"] == 1 and reclaimed["work"]["work_id"] == recovery["work_id"]
        store.record_usage(
            a_id, a_token, reclaimed["work"]["work_id"], reclaimed["work"]["lease_token"],
            tokens=100, cost_micros=25, external_actions=1,
        )
        assert store.budget(a_id, a_token)["usage"]["tokens"] == 100
        store.complete(
            a_id, a_token, reclaimed["work"]["work_id"], reclaimed["work"]["lease_token"]
        )
        store.record_evaluation(
            reclaimed["work"]["work_id"], "synthetic-owner", "pass", 1.0,
            {"fixture": True}, "Deterministic synthetic evaluation",
        )
        assert store.list_evaluations()["evaluations"][0]["criteria"] == {"fixture": True}
        recovered_conversation = store.configure_conversation(
            "recovery@s.whatsapp.net", b_id, "active", 10
        )
        assert recovered_conversation["assigned_agent_id"] == b_id
        add_event(messages, 4, "owner-recovery@s.whatsapp.net")
        owner_recovery = store.claim(a_id, a_token)["work"]
        store.configure_conversation("owner-recovery@s.whatsapp.net", None, "paused", 0)
        try:
            store.renew(
                a_id, a_token, owner_recovery["work_id"], owner_recovery["lease_token"], 60
            )
            raise AssertionError("owner recovery did not revoke the active lease")
        except PermissionError:
            pass
        dashboard = store.dashboard()
        assert dashboard["usage"] == {
            "tokens": 100, "cost_micros": 25, "external_actions": 1, "reporting": "agent-reported"
        }
        assert dashboard["work"]["completed"] >= 4
        assert dashboard["evaluations"] == {"pass": 1}

    print("PASS: agents, assignments, leases, recovery, memory, approvals, schedules, handoffs, dead letters, connectors, policies, and usage")


if __name__ == "__main__":
    main()
