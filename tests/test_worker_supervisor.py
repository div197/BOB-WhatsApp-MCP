#!/usr/bin/env python3
"""Deterministic proof for the persistent worker supervisor."""

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bob_whatsapp_mcp.orchestration import OrchestrationStore
from bob_whatsapp_mcp.paths import connect_sqlite
from bob_whatsapp_mcp.worker_supervisor import WorkerSupervisor


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        messages = root / "messages.db"
        with connect_sqlite(messages) as connection:
            connection.execute("CREATE TABLE agent_events(sequence INTEGER PRIMARY KEY, event_kind TEXT, message_id TEXT, chat_jid TEXT, actor_jid TEXT, occurred_at TEXT)")
            connection.execute(
                "INSERT INTO agent_events VALUES (1, 'message', 'm1', 'synthetic@s.whatsapp.net', 'actor@s.whatsapp.net', ?)",
                (datetime.now(timezone.utc).isoformat(),),
            )
        store = OrchestrationStore(root / "state", str(messages))
        registration = store.register_agent("Supervisor Test", "test-worker", ["whatsapp.read"], 1)
        store.configure_agent(registration["agent_id"], "active", 1, 10, 1000, 0, 0)
        adapter = [
            sys.executable,
            "-c",
            "import json,os,sys; json.load(sys.stdin); assert 'BOB_AGENT_TOKEN' not in os.environ; print(json.dumps({'outcome':'complete','checkpoint':{'safe':True},'usage':{}}))",
        ]
        worker = WorkerSupervisor(
            store, registration["agent_id"], registration["agent_token"], adapter, lease_seconds=30, adapter_timeout=10
        )
        result = worker.run_once()
        assert result["status"] == "complete"
        assert store.dashboard()["work"]["completed"] == 1
        assert worker.run_once()["status"] == "idle"

        with connect_sqlite(messages) as connection:
            connection.execute(
                "INSERT INTO agent_events VALUES (2, 'message', 'm2', 'failure@s.whatsapp.net', 'actor@s.whatsapp.net', ?)",
                (datetime.now(timezone.utc).isoformat(),),
            )
        failing = WorkerSupervisor(
            store,
            registration["agent_id"],
            registration["agent_token"],
            [sys.executable, "-c", "raise SystemExit(7)"],
            lease_seconds=30,
            adapter_timeout=10,
        )
        failed = failing.run_once()
        assert failed["adapter_failed"] is True and failed["status"] == "retry_wait", failed
        assert store.dashboard()["work"]["retry_wait"] == 1
        try:
            WorkerSupervisor(store, "id", "token", adapter, lease_seconds=10, adapter_timeout=10)
            raise AssertionError("unsafe lease/timeout relationship accepted")
        except ValueError:
            pass

        # Persistent run() survives transient SQLite contention and exits immediately on stop()
        calls = 0

        def transient_then_stop() -> dict[str, str]:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise sqlite3.OperationalError("database is locked")
            worker.stop()
            return {"status": "idle"}

        orig_run_once = worker.run_once
        worker.run_once = transient_then_stop  # type: ignore[method-assign]
        try:
            worker.run(poll_seconds=0.05)
        finally:
            worker.run_once = orig_run_once  # type: ignore[method-assign]
        store.maintenance()
        assert calls == 2 and worker.stopping is True
    print("PASS: persistent supervisor claim, secret isolation, checkpoint, completion, bounded retry, and idle contract")


if __name__ == "__main__":
    main()
