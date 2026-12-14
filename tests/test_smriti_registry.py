#!/usr/bin/env python3
"""Verify the model-neutral Smriti lifecycle and authorization registry."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bob_whatsapp_mcp import smriti_registry as smriti
from bob_whatsapp_mcp.paths import connect_sqlite


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        provider_root = root / "providers"
        registry = smriti.SmritiRegistry(
            root / "control.sqlite3", provider_root, b"synthetic-scope-key-for-tests-32+"
        )
        if sys.platform != "win32":
            assert (root / "control.sqlite3").stat().st_mode & 0o077 == 0
        registry.register(
            "local-semantic", kind="vector", provider_protocol="example/v1",
            model_identity="local-model@sha256:test", dimensions=768,
            index_path=provider_root / "local-semantic" / "index.sqlite3",
        )
        initial = registry.status("local-semantic")
        assert initial["state"] == "unavailable" and initial["available"] is False
        assert "index_path" not in initial

        registry.grant_chat("local-semantic", "synthetic-chat")
        assert registry.is_chat_authorized("local-semantic", "synthetic-chat") is False
        registry.transition("local-semantic", "building")
        registry.transition(
            "local-semantic", "ready", generation_id="generation-a", last_cursor=41
        )
        assert registry.is_chat_authorized("local-semantic", "synthetic-chat") is True
        assert registry.is_chat_authorized("local-semantic", "other-chat") is False
        try:
            registry.transition(
                "local-semantic", "ready", generation_id="forged", last_cursor=999
            )
            raise AssertionError("same-state metadata rewrite unexpectedly accepted")
        except ValueError:
            pass

        registry.transition("local-semantic", "needs_reconciliation", error_code="cursor.expired")
        assert registry.is_chat_authorized("local-semantic", "synthetic-chat") is False
        registry.transition("local-semantic", "building")
        registry.transition(
            "local-semantic", "ready", generation_id="generation-b", last_cursor=50
        )
        status = registry.status("local-semantic")
        assert status["generation_id"] == "generation-b" and status["last_cursor"] == 50

        registry.revoke_chat("local-semantic", "synthetic-chat")
        assert registry.is_chat_authorized("local-semantic", "synthetic-chat") is False

        try:
            registry.transition("local-semantic", "failed", error_code="free text leaks data")
            raise AssertionError("free-text error unexpectedly persisted")
        except ValueError:
            pass
        try:
            registry.register(
                "escape", kind="vector", provider_protocol="example/v1",
                index_path=root / "outside.sqlite3",
            )
            raise AssertionError("provider escaped private root")
        except ValueError:
            pass

        with connect_sqlite(root / "control.sqlite3") as connection:
            assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            stored = connection.execute(
                "SELECT chat_fingerprint FROM smriti_chat_scopes"
            ).fetchall()
            assert stored == [], "revoked scope remained stored"

        try:
            smriti.SmritiRegistry(root / "weak.sqlite3", provider_root, b"short")
            raise AssertionError("weak scope key unexpectedly accepted")
        except ValueError:
            pass

        missing = registry.status("missing")
        assert missing == {
            "protocol": smriti.PROTOCOL_VERSION, "available": False,
            "state": "unavailable", "error_code": "provider.not_registered",
        }
    print("PASS: model-neutral lifecycle, path confinement, exact chat scope, sanitized telemetry")


if __name__ == "__main__":
    main()
