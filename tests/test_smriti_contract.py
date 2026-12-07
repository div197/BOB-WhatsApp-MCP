#!/usr/bin/env python3
"""Prove Smriti adapters cannot bypass source-state and chat authorization."""

import hashlib
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bob_whatsapp_mcp import smriti_contract as contract
from bob_whatsapp_mcp import smriti_registry as registry_module


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class FakeAdapter:
    descriptor = contract.ProviderDescriptor("semantic", "fake/v1", "fake@sha256:test", 3)

    def search(self, *, query: str, chat_jid: str, limit: int):
        del query, chat_jid, limit
        return [
            contract.Candidate("current", 0.9, digest("current body")),
            contract.Candidate("stale", 0.8, digest("old body")),
            contract.Candidate("revoked", 0.7, digest("revoked body")),
            contract.Candidate("missing", 0.6, digest("missing body")),
            contract.Candidate("current", 0.5, digest("current body")),
            contract.Candidate("invalid", float("nan"), "bad"),
        ]


class FailingAdapter(FakeAdapter):
    def search(self, *, query: str, chat_jid: str, limit: int):
        del query, chat_jid, limit
        raise RuntimeError("private provider detail must not escape")


class FloodAdapter(FakeAdapter):
    def search(self, *, query: str, chat_jid: str, limit: int):
        del query, chat_jid, limit
        while True:
            yield contract.Candidate("current", 0.9, digest("current body"))


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        registry = registry_module.SmritiRegistry(
            root / "registry.sqlite3", root / "providers", b"synthetic-scope-key-for-tests-32+"
        )
        registry.register(
            "semantic", kind="vector", provider_protocol="fake/v1",
            model_identity="fake@sha256:test", dimensions=3,
            index_path=root / "providers" / "semantic" / "index.sqlite3",
        )
        registry.transition("semantic", "building")
        registry.transition("semantic", "ready", generation_id="g1", last_cursor=9)

        messages = {
            "current": {"chat_jid": "chat-a", "content": "current body", "timestamp": "t1", "is_from_me": 0, "deleted_at": None},
            "stale": {"chat_jid": "chat-a", "content": "new body", "timestamp": "t2", "is_from_me": 1, "deleted_at": None},
            "revoked": {"chat_jid": "chat-a", "content": "revoked body", "timestamp": "t3", "is_from_me": 0, "deleted_at": "t4"},
        }

        def read_current(message_id: str, chat_jid: str):
            value = messages.get(message_id)
            return value if value and value["chat_jid"] == chat_jid else None

        gateway = contract.SmritiGateway(registry, {"semantic": FakeAdapter()}, read_current)
        denied = gateway.retrieve(provider_id="semantic", chat_jid="chat-a", query="memory")
        assert denied["available"] is False and denied["error_code"] == "scope.not_authorized"

        registry.grant_chat("semantic", "chat-a")
        result = gateway.retrieve(provider_id="semantic", chat_jid="chat-a", query="memory", limit=6)
        assert result["available"] is True and result["untrusted_content"] is True
        assert [item["source_message_id"] for item in result["results"]] == ["current"]
        assert result["results"][0]["current_state_verified"] is True
        assert result["dropped_candidates"] == {
            "invalid": 1, "duplicate": 1, "missing": 1, "revoked": 1, "stale": 1,
        }

        FakeAdapter.descriptor = contract.ProviderDescriptor("semantic", "fake/v1", "wrong", 3)
        mismatch = gateway.retrieve(provider_id="semantic", chat_jid="chat-a", query="memory")
        assert mismatch["available"] is False and mismatch["error_code"] == "adapter.identity_mismatch"
        FakeAdapter.descriptor = contract.ProviderDescriptor("semantic", "fake/v1", "fake@sha256:test", 3)

        failing = contract.SmritiGateway(registry, {"semantic": FailingAdapter()}, read_current)
        failed = failing.retrieve(provider_id="semantic", chat_jid="chat-a", query="memory")
        assert failed["error_code"] == "adapter.execution_failed"
        assert "private provider detail" not in str(failed)

        flooded = contract.SmritiGateway(registry, {"semantic": FloodAdapter()}, read_current)
        excess = flooded.retrieve(provider_id="semantic", chat_jid="chat-a", query="memory", limit=2)
        assert excess["error_code"] == "adapter.result_limit_exceeded"

        for invalid_query, invalid_limit in (("", 1), ("x", 0), ("x", 51)):
            try:
                gateway.retrieve(
                    provider_id="semantic", chat_jid="chat-a",
                    query=invalid_query, limit=invalid_limit,
                )
                raise AssertionError("invalid retrieval request unexpectedly accepted")
            except ValueError:
                pass

    print("PASS: adapter identity, exact scope, current-state verification, stale/revoked filtering")


if __name__ == "__main__":
    main()
