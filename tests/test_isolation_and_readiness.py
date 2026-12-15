#!/usr/bin/env python3
"""Verify side-by-side port/store isolation, --state-dir CLI propagation, binary staging, sealed backups, and SSE reconnect."""

from __future__ import annotations

import atexit
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import anyio
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
sys.path.insert(0, str(SRC_DIR))

_TEST_STATE_DIR = tempfile.TemporaryDirectory()
atexit.register(_TEST_STATE_DIR.cleanup)
os.environ.setdefault("BOB_WHATSAPP_HOME", _TEST_STATE_DIR.name)

from bob_whatsapp_mcp import backup, bridge_manager, clients, paths, secrets_store, whatsapp  # noqa: E402
from bob_whatsapp_mcp.server import _onboarding_summary, _supervise_bridge_events_sse, mcp  # noqa: E402


@contextmanager
def _temp_http_server(handler_cls: type[BaseHTTPRequestHandler]):
    server = HTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, port
    finally:
        server.shutdown()
        server.server_close()


def test_foreign_port_non_hijack_and_multi_store_isolation() -> None:
    class _ForeignHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/api/status":
                body = json.dumps({"success": True, "connected": True, "logged_in": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(401)
                self.end_headers()

        def log_message(self, *args: object) -> None:
            return

    class _OtherBobStoreHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/api/status":
                body = json.dumps(
                    {
                        "success": True,
                        "bridge": "bob-whatsapp-mcp",
                        "store_id": "deadbeefcafefeed",
                        "connected": True,
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args: object) -> None:
            return

    with tempfile.TemporaryDirectory() as directory:
        state_dir = Path(directory) / "isolated-bob"
        store_dir = state_dir / "bridge" / "store"
        store_dir.mkdir(parents=True)
        (store_dir / "whatsapp.db").write_bytes(b"synthetic")
        (state_dir / "bridge.token").write_text("bob-only-secret\n", encoding="utf-8")

        mock_bin = state_dir / "mock-bridge.py"
        expected_store_id = bridge_manager.compute_store_id(store_dir)
        mock_bin.write_text(
            f"""import json, os, sys
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
args = sys.argv[1:]
rt = Path(args[args.index('--runtime-file') + 1])
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/api/status':
            b = json.dumps({{'success': True, 'bridge': 'bob-whatsapp-mcp', 'store_id': {expected_store_id!r}, 'connected': True}}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        else:
            self.send_response(404)
            self.end_headers()
    def log_message(self, *a): return
s = HTTPServer(('127.0.0.1', 0), H)
p = s.server_address[1]
rt.write_text(json.dumps({{'pid': os.getpid(), 'port': p, 'store_id': {expected_store_id!r}, 'bridge': 'bob-whatsapp-mcp', 'api_base_url': f'http://127.0.0.1:{{p}}/api'}}))
s.serve_forever()
""",
            encoding="utf-8",
        )
        wrapper = state_dir / ("mock-bridge.bat" if sys.platform == "win32" else "mock-bridge")
        if sys.platform == "win32":
            wrapper.write_text(f'@"{sys.executable}" "{mock_bin}" %*\r\n', encoding="utf-8")
        else:
            wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{mock_bin}" "$@"\n', encoding="utf-8")
            wrapper.chmod(0o755)

        with _temp_http_server(_ForeignHandler) as (_, foreign_port), _temp_http_server(_OtherBobStoreHandler) as (_, other_bob_port):
            foreign_url = f"http://127.0.0.1:{foreign_port}/api"
            other_url = f"http://127.0.0.1:{other_bob_port}/api"
            assert not bridge_manager.bridge_matches_state(
                foreign_url, state_dir, bridge_manager.probe_bridge_status(foreign_url), from_runtime_file=False
            )
            assert not bridge_manager.bridge_matches_state(
                other_url, state_dir, bridge_manager.probe_bridge_status(other_url), from_runtime_file=False
            )
            (state_dir / "profile.json").write_text(json.dumps({"bridge_api_base_url": foreign_url}), encoding="utf-8")
            assert backup.bridge_is_running(state_dir) is False

            # Preferred port busy with foreign service automatically yields next free fallback port
            chosen_port, auto_selected = bridge_manager.resolve_preferred_listen_port(
                state_dir, None, preferred_default=foreign_port, fallback_start=foreign_port + 50
            )
            assert auto_selected is True and chosen_port != foreign_port

            # Auto-bridge refuses foreign listener and spawns our own isolated bridge instead
            with patch.dict(os.environ, {"BOB_WHATSAPP_BRIDGE_BIN": str(wrapper)}):
                os.environ.pop("BOB_WHATSAPP_API_BASE_URL", None)
                os.environ.pop("WHATSAPP_API_BASE_URL", None)
                spawned = bridge_manager.ensure_bridge_running(state_dir, configured_url=foreign_url, auto_start=True)
                assert spawned is not None and spawned.started_by_us is True
                assert spawned.port != foreign_port
                try:
                    same_port, reuse_selected = bridge_manager.resolve_preferred_listen_port(
                        state_dir, None, preferred_default=spawned.port
                    )
                    assert same_port == spawned.port and reuse_selected is False
                finally:
                    spawned.stop()


def test_binary_staging_skips_redundant_copy_and_warns_when_locked() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        state_dir = root / "state"
        src_bin = root / ("bob-whatsapp-bridge.exe" if sys.platform == "win32" else "bob-whatsapp-bridge")
        src_bin.write_bytes(b"#!/bin/sh\necho synthetic-bridge\n")
        if sys.platform != "win32":
            src_bin.chmod(0o755)

        with patch.dict(os.environ, {"BOB_WHATSAPP_BRIDGE_BIN": str(src_bin)}):
            first = bridge_manager.ensure_installed_bridge_binary(state_dir)
            assert first.is_file()
            with patch.object(shutil, "copy2", side_effect=AssertionError("copy2 should be skipped when SHA-256 matches")):
                second = bridge_manager.ensure_installed_bridge_binary(state_dir)
                assert second == first

            # Different binary bytes hitting PermissionError (Windows exe lock simulation) raises actionable error
            src_bin.write_bytes(b"#!/bin/sh\necho upgraded-bridge-bytes\n")
            with patch.object(shutil, "copy2", side_effect=PermissionError("locked")):
                try:
                    bridge_manager.ensure_installed_bridge_binary(state_dir)
                    raise AssertionError("Expected RuntimeError when binary is locked")
                except RuntimeError as exc:
                    assert "stop the active bridge" in str(exc).lower()


def test_gui_minimal_path_binary_lookup() -> None:
    with tempfile.TemporaryDirectory() as directory:
        extra = Path(directory) / "brew-bin"
        extra.mkdir()
        exe_name = "synthetic-ffmpeg.exe" if sys.platform == "win32" else "synthetic-ffmpeg"
        tool = extra / exe_name
        tool.write_bytes(b"#!/bin/sh\necho ok\n")
        if sys.platform != "win32":
            tool.chmod(0o755)
        with patch.dict(os.environ, {"PATH": "/nonexistent"}):
            resolved = paths.resolve_system_binary("synthetic-ffmpeg", extra_dirs=(extra,))
            assert resolved is not None and Path(resolved).resolve() == tool.resolve()
            assert paths.resolve_system_binary("nonexistent-bob-tool", extra_dirs=(extra,)) is None


def test_sealed_secrets_backup_and_state_dir_bridge_headers() -> None:
    with tempfile.TemporaryDirectory() as directory:
        state_dir = Path(directory) / "custom-state"
        store_dir = state_dir / "bridge" / "store"
        store_dir.mkdir(parents=True)
        with paths.connect_sqlite(store_dir / "messages.db") as conn:
            conn.execute("CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT)")
        with paths.connect_sqlite(store_dir / "whatsapp.db") as conn:
            conn.execute("CREATE TABLE whatsmeow_device (jid TEXT)")
            conn.execute("INSERT INTO whatsmeow_device VALUES ('15550009999:1@s.whatsapp.net')")

        token_hex = "ab" * 32
        sealed_store = {
            (str(state_dir.resolve()), "bridge.token"): "sealed-bridge-tok",
            (str(state_dir.resolve()), "audit.key"): token_hex,
        }

        def fake_load_native(sdir: Path, name: str, *, backend: str | None = None) -> str:
            return sealed_store.get((str(sdir.resolve()), name), "")

        with patch.object(backup, "detect_secret_backend", return_value="macos_keychain"), patch.object(
            backup, "load_native_secret", side_effect=fake_load_native
        ):
            archive = backup.create_backup(state_dir=state_dir, passphrase="strong-test-passphrase")
            staged = Path(directory) / "restored"
            manifest = backup.decrypt_and_stage(archive, staged, passphrase="strong-test-passphrase")
            restored_names = {item["name"] for item in manifest["files"]}
            assert "audit.key" in restored_names and "bridge.token" in restored_names
            assert (staged / "runtime" / "bridge.token").read_text(encoding="utf-8").strip() == "sealed-bridge-tok"
            assert (staged / "runtime" / "audit.key").read_text(encoding="utf-8").strip() == token_hex

        with patch.object(whatsapp, "detect_secret_backend", return_value="macos_keychain"), patch.object(
            whatsapp, "load_native_secret", side_effect=fake_load_native
        ), patch.dict(
            os.environ,
            {
                "BOB_WHATSAPP_HOME": str(state_dir),
                "BOB_WHATSAPP_BRIDGE_TOKEN": "",
                "WHATSAPP_BRIDGE_TOKEN": "",
                "BOB_WHATSAPP_BRIDGE_TOKEN_FILE": "",
                "WHATSAPP_BRIDGE_TOKEN_FILE": "",
            },
        ):
            headers = whatsapp._bridge_headers()
            assert headers.get("X-BOB-Bridge-Token") == "sealed-bridge-tok"


async def test_cli_state_dir_propagation_and_sse_reconnect() -> None:
    existing_pp = os.environ.get("PYTHONPATH", "")
    py_path = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        fake_home = root / "home"
        fake_home.mkdir()
        custom_state = root / "isolated-profile"
        custom_state.mkdir()

        # setup_client preserves --state-dir when state_dir differs from OS default, and supports custom server_name
        with patch.object(Path, "home", return_value=fake_home):
            clients.setup_client(
                "cursor",
                toolset="progressive",
                state_dir=custom_state,
                server_name="bob-whatsapp-e2e",
            )
            cursor_cfg = json.loads((fake_home / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
            entry = cursor_cfg["mcpServers"]["bob-whatsapp-e2e"]
            assert "--state-dir" in entry["args"]
            idx = entry["args"].index("--state-dir")
            assert Path(entry["args"][idx + 1]).resolve() == custom_state.resolve()

            # Verify `bob-whatsapp serve --state-dir <custom_state>` and `bob-whatsapp-mcp --state-dir <custom_state>` both work!
            db = custom_state / "bridge" / "store" / "messages.db"
            db.parent.mkdir(parents=True)
            with paths.connect_sqlite(db) as conn:
                conn.execute("CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT)")
                conn.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TEXT, is_from_me INTEGER, media_type TEXT)")
                conn.execute("INSERT INTO chats VALUES ('15550004444@s.whatsapp.net', 'Isolated Profile Chat', '2026-10-01T10:00:00Z')")

            params = StdioServerParameters(
                command=sys.executable,
                args=[
                    "-c",
                    "import sys; from bob_whatsapp_mcp.cli import mcp_main; raise SystemExit(mcp_main(sys.argv[1:]))",
                    "--toolset",
                    "core",
                    "--state-dir",
                    str(custom_state),
                ],
                cwd=ROOT,
                env={
                    **os.environ,
                    "PYTHONPATH": py_path,
                    "BOB_WHATSAPP_HOME": "",
                    "BOB_WHATSAPP_STATE_DIR": "",
                    "BOB_WHATSAPP_MESSAGES_DB": "",
                    "BOB_WHATSAPP_API_BASE_URL": "http://127.0.0.1:0/api",
                },
            )
            async with stdio_client(params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    res = await session.read_resource("whatsapp://status")
                    payload = json.loads(" ".join(i.text for i in res.contents if hasattr(i, "text")))
                    assert payload["toolset"] == "core"
                    chats_res = await session.call_tool("list_chats", {"limit": 5})
                    chats_text = " ".join(i.text for i in chats_res.content if hasattr(i, "text"))
                    assert "Isolated Profile Chat" in chats_text

    # SSE supervisor reconnects automatically after transient stream closure and delivers subsequent frames
    attempt = 0

    class _ReconnectingSSE(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            nonlocal attempt
            if self.path != "/api/events/stream":
                self.send_response(404)
                self.end_headers()
                return
            attempt += 1
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            chat = "15550000001@s.whatsapp.net" if attempt == 1 else "15550000002@s.whatsapp.net"
            payload = json.dumps({"event_kind": "message", "message_id": f"M{attempt}", "chat_jid": chat})
            self.wfile.write(f"event: message\ndata: {payload}\n\n".encode("utf-8"))
            self.wfile.flush()
            time.sleep(0.05)

        def log_message(self, *args: object) -> None:
            return

    received: list[str] = []
    ready = anyio.Event()

    def _on_evt(evt: object) -> None:
        uri = getattr(evt, "uri", "")
        received.append(uri)
        if "whatsapp://chat/15550000002@s.whatsapp.net" in received:
            ready.set()

    unsub = mcp._subscriptions.subscribe(_on_evt)
    try:
        with _temp_http_server(_ReconnectingSSE) as (_, sse_port):
            async with anyio.create_task_group() as tg:
                tg.start_soon(_supervise_bridge_events_sse, f"http://127.0.0.1:{sse_port}/api", "")
                with anyio.fail_after(6):
                    await ready.wait()
                tg.cancel_scope.cancel()
        assert "whatsapp://chat/15550000001@s.whatsapp.net" in received
        assert "whatsapp://chat/15550000002@s.whatsapp.net" in received
        assert attempt >= 2
    finally:
        unsub()


def test_post_scan_syncing_state_and_safe_fts_fallback() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        db_path = root / "messages.db"
        with paths.connect_sqlite(db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT);
                CREATE TABLE messages (
                    id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TEXT,
                    is_from_me INTEGER, media_type TEXT, PRIMARY KEY (id, chat_jid)
                );
                CREATE VIRTUAL TABLE messages_fts USING fts5(id, chat_jid, sender, content, timestamp);
                INSERT INTO chats VALUES ('15550007777@s.whatsapp.net', 'Test User', '2026-10-01T10:00:00Z');
                INSERT INTO messages VALUES ('M1', '15550007777@s.whatsapp.net', '15550007777', 'Send follow-up to alice@example.com about C++', '2026-10-01T10:00:00Z', 0, '');
                INSERT INTO messages_fts(rowid, id, chat_jid, sender, content, timestamp)
                SELECT rowid, id, chat_jid, sender, content, timestamp FROM messages;
                """
            )
        prev_db = whatsapp.MESSAGES_DB_PATH
        prev_bridge_reads = os.environ.get("BOB_WHATSAPP_READ_VIA_BRIDGE")
        whatsapp.MESSAGES_DB_PATH = str(db_path)
        os.environ["BOB_WHATSAPP_READ_VIA_BRIDGE"] = "0"
        try:
            for query in ("follow-up", "alice@example.com", "C++"):
                ok, matches = whatsapp.search_historical_messages(query)
                assert ok is True and len(matches) == 1, f"Failed safe FTS search for {query!r}: {(ok, matches)}"
        finally:
            whatsapp.MESSAGES_DB_PATH = prev_db
            if prev_bridge_reads is None:
                os.environ.pop("BOB_WHATSAPP_READ_VIA_BRIDGE", None)
            else:
                os.environ["BOB_WHATSAPP_READ_VIA_BRIDGE"] = prev_bridge_reads

    # Verify onboarding summary distinguishes connected bridge awaiting initial bootstrap sync
    with patch("bob_whatsapp_mcp.bridge_manager.is_session_paired", return_value=True), patch(
        "bob_whatsapp_mcp.paths.find_bridge_binary", return_value=Path("/usr/local/bin/bob-whatsapp-bridge")
    ):
        syncing = _onboarding_summary(
            {
                "success": True,
                "connected": True,
                "logged_in": True,
                "operations": {"sync": {"chats": 0, "stage": "syncing_history", "offline_sync_completed": False}},
            }
        )
        assert syncing["action_required"] == "syncing_history"
        ready = _onboarding_summary(
            {
                "success": True,
                "connected": True,
                "logged_in": True,
                "operations": {"sync": {"chats": 12, "stage": "synced", "offline_sync_completed": True}},
            }
        )
        assert ready["action_required"] == "ready"


def test_python_ad_suffix_sender_resolution_and_multi_chat_smriti() -> None:
    from bob_whatsapp_mcp.smriti_engine import LocalHybridSmritiEngine

    with tempfile.TemporaryDirectory() as directory:
        state_dir = Path(directory) / "smriti-multi"
        store_dir = state_dir / "bridge" / "store"
        store_dir.mkdir(parents=True)
        db_path = store_dir / "messages.db"
        with paths.connect_sqlite(db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT);
                CREATE TABLE messages (
                    id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TEXT,
                    is_from_me INTEGER, media_type TEXT, deleted_at TIMESTAMP,
                    PRIMARY KEY (id, chat_jid)
                );
                CREATE TABLE contact_identities (
                    canonical_jid TEXT NOT NULL, alias_jid TEXT NOT NULL,
                    identity_kind TEXT NOT NULL, display_label TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (canonical_jid, alias_jid)
                );
                INSERT INTO chats VALUES
                    ('15550001001@s.whatsapp.net', 'Ananya Sharma', '2026-11-01T10:00:00Z'),
                    ('15550002002@s.whatsapp.net', 'Vikram Nair', '2026-11-02T11:00:00Z'),
                    ('status@broadcast', 'Status Broadcast', '2026-11-03T12:00:00Z');
                INSERT INTO contact_identities(canonical_jid, alias_jid, identity_kind, display_label)
                VALUES ('15550001001@s.whatsapp.net', '15550001001@s.whatsapp.net', 'pn', 'Ananya Sharma');
                INSERT INTO messages VALUES
                    ('M1', '15550001001@s.whatsapp.net', '15550001001:14@s.whatsapp.net', 'Please share the Panchang calendar update', '2026-11-01T10:00:00Z', 0, '', NULL),
                    ('M2', '15550002002@s.whatsapp.net', '15550002002', 'Approved Panchng budget sheet', '2026-11-02T11:00:00Z', 0, '', NULL),
                    ('M3', 'status@broadcast', '15550003003', 'Panchang broadcast status', '2026-11-03T12:00:00Z', 0, '', NULL);
                """
            )
            # Verify Python AD-suffixed sender resolves human name identically to Go
            msg_sample = whatsapp.Message(
                timestamp=whatsapp.datetime.now(whatsapp.timezone.utc),
                sender="15550001001:14@s.whatsapp.net",
                content="hi",
                is_from_me=False,
                chat_jid="15550001001@s.whatsapp.net",
                id="M1",
            )
            whatsapp._attach_sender_names(conn, [msg_sample])
            assert msg_sample.sender_name == "Ananya Sharma", f"got {msg_sample.sender_name!r}"

        # Searching authorized memory before any chat is granted must fail closed
        engine = LocalHybridSmritiEngine(state_dir, db_path)
        empty = engine.search_authorized_memory(query="Panchang")
        assert empty["available"] is False and empty["error_code"] == "scope.not_authorized" and empty["results"] == []

        # Batch index active chats (excluding status@broadcast) + fuzzy/trigram multi-chat recall
        res = engine.index_recent_chats(limit_chats=10)
        assert res["indexed_chats"] == 2
        hits = engine.search_authorized_memory(query="Panchang", limit=10)
        assert hits["available"] is True and hits["authorized_chats"] == 2
        hit_jids = {item["chat_jid"] for item in hits["results"]}
        assert hit_jids == {"15550001001@s.whatsapp.net", "15550002002@s.whatsapp.net"}

        # Revoking one chat scope immediately excludes it from multi-chat authorized search
        engine.registry.revoke_chat("local-hybrid", "15550002002@s.whatsapp.net")
        after_revoke = engine.search_authorized_memory(query="Panchang", limit=10)
        assert after_revoke["authorized_chats"] == 1
        assert {item["chat_jid"] for item in after_revoke["results"]} == {"15550001001@s.whatsapp.net"}

        # Verify CLI `smriti index-recent` + `smriti search-authorized` work cleanly
        existing_pp = os.environ.get("PYTHONPATH", "")
        py_path = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)
        cli_env = {**os.environ, "PYTHONPATH": py_path, "BOB_WHATSAPP_HOME": str(state_dir), "BOB_WHATSAPP_MESSAGES_DB": str(db_path)}
        cli_idx = subprocess.run(
            [sys.executable, "-m", "bob_whatsapp_mcp.cli", "smriti", "index-recent", "--state-dir", str(state_dir), "--limit", "5"],
            env=cli_env, capture_output=True, text=True, check=True,
        )
        assert json.loads(cli_idx.stdout)["indexed_chats"] == 2
        cli_search = subprocess.run(
            [sys.executable, "-m", "bob_whatsapp_mcp.cli", "smriti", "search-authorized", "--state-dir", str(state_dir), "--query", "Panchang"],
            env=cli_env, capture_output=True, text=True, check=True,
        )
        assert json.loads(cli_search.stdout)["authorized_chats"] == 2


def test_get_last_interaction_and_legacy_timestamps() -> None:
    utc = whatsapp.timezone.utc
    assert whatsapp._parse_iso_dt("2026-12-14 15:40:00.123456789 +0530 IST m=+1.5") == whatsapp.datetime(
        2026, 12, 14, 10, 10, 0, 123456, tzinfo=utc
    )
    assert whatsapp._parse_iso_dt("2026-12-14 10:00:00 +0000 UTC") == whatsapp.datetime(
        2026, 12, 14, 10, 0, 0, tzinfo=utc
    )
    assert whatsapp._parse_iso_dt("2026-12-14 10:15:00+00:00") == whatsapp.datetime(
        2026, 12, 14, 10, 15, 0, tzinfo=utc
    )
    assert whatsapp._parse_iso_dt("2026-12-14T09:00:00Z") == whatsapp.datetime(
        2026, 12, 14, 9, 0, 0, tzinfo=utc
    )

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        store_dir = root / "bridge" / "store"
        store_dir.mkdir(parents=True)
        db_path = store_dir / "messages.db"
        with paths.connect_sqlite(db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT);
                CREATE TABLE messages (
                    id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TEXT,
                    is_from_me INTEGER, media_type TEXT, deleted_at TIMESTAMP,
                    PRIMARY KEY (id, chat_jid)
                );
                CREATE TABLE contact_identities (
                    canonical_jid TEXT NOT NULL, alias_jid TEXT NOT NULL,
                    identity_kind TEXT NOT NULL, display_label TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (canonical_jid, alias_jid)
                );
                INSERT INTO chats VALUES
                    ('15551112222@s.whatsapp.net', 'Kavya Rao', '2026-12-14 08:00:00+00:00'),
                    ('15553334444@s.whatsapp.net', 'Arjun Sen', '2026-12-14T09:00:00Z'),
                    ('15555556666@s.whatsapp.net', 'Meera Joshi', '2026-12-14 08:30:00 +0000 UTC m=+0.5'),
                    ('120363000555666@g.us', 'Launch Group', '2026-12-14 10:15:00+00:00'),
                    ('15557778888@s.whatsapp.net', 'Legacy IST Contact', '2026-12-14 15:40:00.123456789 +0530 IST m=+1.5');
                INSERT INTO contact_identities(canonical_jid, alias_jid, identity_kind, display_label)
                VALUES ('15551112222@s.whatsapp.net', '15551112222@s.whatsapp.net', 'pn', 'Kavya Rao');
                INSERT INTO messages VALUES
                    ('M-OLD', '15551112222@s.whatsapp.net', '15551112222', 'Older direct ping', '2026-12-14T08:00:00Z', 0, '', NULL),
                    ('M-NEW', '120363000555666@g.us', '15551112222:7@s.whatsapp.net', 'Latest reply from Kavya', '2026-12-14 10:15:00+00:00', 0, '', NULL),
                    ('M-ISO', '15553334444@s.whatsapp.net', '15553334444', 'ISO nine AM note', '2026-12-14T09:00:00Z', 0, '', NULL),
                    ('M-UTC', '15555556666@s.whatsapp.net', '15555556666', 'Legacy UTC format', '2026-12-14 08:30:00 +0000 UTC m=+0.5', 0, '', NULL),
                    ('M-IST-BEFORE', '15557778888@s.whatsapp.net', '15557778888', 'Before legacy IST', '2026-12-14T09:30:00Z', 0, '', NULL),
                    ('M-IST', '15557778888@s.whatsapp.net', '15557778888', 'Legacy IST monotonic row', '2026-12-14 15:40:00.123456789 +0530 IST m=+1.5', 0, '', NULL),
                    ('M-IST-AFTER', '15557778888@s.whatsapp.net', '15557778888', 'After legacy IST', '2026-12-14 10:20:00+00:00', 0, '', NULL);
                """
            )

        prev_db = whatsapp.MESSAGES_DB_PATH
        prev_bridge_reads = os.environ.get("BOB_WHATSAPP_READ_VIA_BRIDGE")
        whatsapp.MESSAGES_DB_PATH = str(db_path)
        os.environ["BOB_WHATSAPP_READ_VIA_BRIDGE"] = "0"
        try:
            # Verify get_last_interaction works (previously dead code) and resolves AD-suffixed sender.
            last_msg = whatsapp.get_last_interaction("15551112222@s.whatsapp.net")
            assert last_msg is not None, "get_last_interaction returned None for active contact"
            assert last_msg.id == "M-NEW"
            assert last_msg.content == "Latest reply from Kavya"
            assert last_msg.sender_name == "Kavya Rao"
            assert whatsapp.get_last_interaction("15559990000@s.whatsapp.net") is None
            contact_chats = whatsapp.get_contact_chats("15551112222@s.whatsapp.net", limit=10)
            assert {c.jid for c in contact_chats} >= {"15551112222@s.whatsapp.net", "120363000555666@g.us"}

            # Verify chronological ordering across UTC sqlite ' ', ISO 'T', and legacy Go '+0000 UTC' formats.
            chats = whatsapp.list_chats(limit=10, sort_by="last_active")
            chat_jids = [c.jid for c in chats]
            idx_group = chat_jids.index("120363000555666@g.us")
            idx_iso = chat_jids.index("15553334444@s.whatsapp.net")
            idx_utc = chat_jids.index("15555556666@s.whatsapp.net")
            idx_old = chat_jids.index("15551112222@s.whatsapp.net")
            assert idx_group < idx_iso < idx_utc < idx_old, f"unexpected chat order: {chat_jids}"

            # Verify get_chat, get_direct_chat_by_contact, and list_messages decode legacy Go t.String().
            legacy_chat = whatsapp.get_chat("15557778888@s.whatsapp.net")
            assert legacy_chat is not None
            assert legacy_chat.last_message_time == whatsapp.datetime(2026, 12, 14, 10, 10, 0, 123456, tzinfo=utc)

            direct = whatsapp.get_direct_chat_by_contact("15557778888")
            assert direct is not None and direct.jid == "15557778888@s.whatsapp.net"
            direct_fmt = whatsapp.get_direct_chat_by_contact("+1 (555) 777-8888")
            assert direct_fmt is not None and direct_fmt.jid == "15557778888@s.whatsapp.net"

            msgs = whatsapp.list_messages(chat_jid="15557778888@s.whatsapp.net", limit=5, include_context=False)
            assert len(msgs) == 3
            ist_msg = next(m for m in msgs if m.id == "M-IST")
            assert ist_msg.timestamp == whatsapp.datetime(2026, 12, 14, 10, 10, 0, 123456, tzinfo=utc)

            ctx = whatsapp.get_message_context("M-IST", before=1, after=1)
            assert [m.id for m in ctx.before] == ["M-IST-BEFORE"]
            assert [m.id for m in ctx.after] == ["M-IST-AFTER"]

            sender_msgs = whatsapp.list_messages(sender_phone_number="15551112222@s.whatsapp.net", limit=10, include_context=False)
            assert [m.id for m in sender_msgs] == ["M-NEW", "M-OLD"]

            from bob_whatsapp_mcp import cli
            cli._configure_utf8_stdio()
            assert cli.main(["tools", "--toolset", "core"]) == 0
        finally:
            whatsapp.MESSAGES_DB_PATH = prev_db
            if prev_bridge_reads is None:
                os.environ.pop("BOB_WHATSAPP_READ_VIA_BRIDGE", None)
            else:
                os.environ["BOB_WHATSAPP_READ_VIA_BRIDGE"] = prev_bridge_reads


def test_onboard_dry_run_and_sidecar_port_fallback() -> None:
    from bob_whatsapp_mcp import cli

    class _OccupiedHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/api/status":
                body = json.dumps({"success": True, "connected": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(401)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            return

    with tempfile.TemporaryDirectory() as directory:
        dry_state = Path(directory) / "dry-run-state"
        fake_bin = Path(directory) / "bob-whatsapp-bridge"
        fake_bin.write_bytes(b"#!/bin/sh\n")
        fake_bin.chmod(0o755)
        with patch("bob_whatsapp_mcp.cli.find_bridge_binary", return_value=fake_bin):
            rc = cli.main(["--state-dir", str(dry_state), "onboard", "--client", "none", "--dry-run"])
            assert rc == 0
        assert not (dry_state / "profile.json").exists(), "--dry-run must not write profile.json"
        assert not (dry_state / "bridge.token").exists(), "--dry-run must not write bridge.token"

        sidecar_state = Path(directory) / "sidecar-state"
        store_dir = sidecar_state / "bridge" / "store"
        store_dir.mkdir(parents=True)
        (store_dir / "whatsapp.db").write_bytes(b"paired-synthetic")
        (sidecar_state / "bridge.token").write_text("sidecar-token\n", encoding="utf-8")
        bin_dir = Path(directory) / "pkg" / "bin"
        bin_dir.mkdir(parents=True)
        pkg_bin = bin_dir / ("bob-whatsapp-bridge.exe" if sys.platform == "win32" else "bob-whatsapp-bridge")
        pkg_bin.write_bytes(b"synthetic-bridge-bin")
        pkg_bin.chmod(0o755)

        captured_cmds: list[list[str]] = []
        with _temp_http_server(_OccupiedHandler) as (_, foreign_port):
            class _FakeProc:
                pid = 424242

                def poll(self) -> None:
                    return None

            orig_popen = bridge_manager.subprocess.Popen

            def _fake_popen(cmd: list[str], **kwargs: object) -> object:
                if cmd and cmd[0] == "codesign":
                    return orig_popen(cmd, **kwargs)
                captured_cmds.append(list(cmd))
                port_idx = cmd.index("--port") + 1
                chosen_port = int(cmd[port_idx])
                assert chosen_port != foreign_port, f"sidecar reused occupied port {foreign_port}"
                runtime_file = Path(cmd[cmd.index("--runtime-file") + 1])
                runtime_file.write_text(
                    json.dumps(
                        {
                            "api_base_url": f"http://127.0.0.1:{foreign_port}/api",
                            "port": chosen_port,
                            "pid": 424242,
                            "store_id": bridge_manager.compute_store_id(store_dir),
                        }
                    ),
                    encoding="utf-8",
                )
                return _FakeProc()

            clean_env = dict(os.environ)
            clean_env.pop("BOB_WHATSAPP_API_BASE_URL", None)
            clean_env.pop("WHATSAPP_API_BASE_URL", None)
            with (
                patch.dict(os.environ, clean_env, clear=True),
                patch("bob_whatsapp_mcp.bridge_manager.find_bridge_binary", return_value=pkg_bin),
                patch("bob_whatsapp_mcp.bridge_manager.subprocess.Popen", side_effect=_fake_popen),
            ):
                managed = bridge_manager.ensure_bridge_running(
                    sidecar_state,
                    configured_url=f"http://127.0.0.1:{foreign_port}/api",
                    preferred_port=foreign_port,
                    auto_start=True,
                    wait_seconds=2.0,
                )
            assert managed is not None and managed.started_by_us is True
            assert len(captured_cmds) == 1
            assert captured_cmds[0][0] == str(sidecar_state / "bridge" / pkg_bin.name)


def test_real_bridge_binary_cli_and_identity() -> None:
    """Invoke a real compiled Go bridge binary offline across --version, --help, and --print-config."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        state_dir = root / "isolated-real"
        store_dir = state_dir / "bridge" / "store"
        store_dir.mkdir(parents=True)
        binary = None
        if (ROOT / "bridge" / "go.mod").is_file() and shutil.which("go"):
            bin_name = "bob-whatsapp-bridge.exe" if sys.platform == "win32" else "bob-whatsapp-bridge"
            built = root / bin_name
            env = {**os.environ, "CGO_ENABLED": "0"}
            subprocess.run(["go", "build", "-o", str(built), "."], cwd=ROOT / "bridge", env=env, check=True)
            binary = built
        else:
            binary = paths.find_bridge_binary(state_dir)
        if binary is None:
            return

        ver = subprocess.run([str(binary), "--version"], capture_output=True, text=True, check=True)
        assert ver.stdout.strip().startswith("bob-whatsapp-bridge "), ver.stdout

        help_res = subprocess.run([str(binary), "--help"], capture_output=True, text=True, check=True)
        assert "--log-file" in help_res.stdout and "--pair-sync-wait" in help_res.stdout

        log_path = state_dir / "logs" / "bridge.stdout.log"
        uds_path = "" if sys.platform == "win32" else str(state_dir / "bridge.sock")
        cfg_cmd = [
            str(binary),
            "--store-dir",
            str(store_dir),
            "--port",
            "0",
            "--log-file",
            str(log_path),
            "--pair-sync-wait",
            "5s",
            "--print-config",
        ]
        if uds_path:
            cfg_cmd.extend(["--uds", uds_path])
        cfg_res = subprocess.run(cfg_cmd, capture_output=True, text=True, check=True)
        cfg = json.loads(cfg_res.stdout)
        assert Path(cfg["store_dir"]).resolve() == store_dir.resolve(), cfg
        assert cfg["store_id"] == bridge_manager.compute_store_id(store_dir), cfg
        assert Path(cfg["log_file"]).resolve() == log_path.resolve(), cfg
        assert cfg["pair_sync_wait"] == "5s", cfg
        if uds_path:
            assert Path(cfg["uds_path"]).resolve() == Path(uds_path).resolve(), cfg


def main() -> None:
    test_foreign_port_non_hijack_and_multi_store_isolation()
    test_binary_staging_skips_redundant_copy_and_warns_when_locked()
    test_gui_minimal_path_binary_lookup()
    test_sealed_secrets_backup_and_state_dir_bridge_headers()
    test_post_scan_syncing_state_and_safe_fts_fallback()
    test_python_ad_suffix_sender_resolution_and_multi_chat_smriti()
    test_get_last_interaction_and_legacy_timestamps()
    test_onboard_dry_run_and_sidecar_port_fallback()
    test_real_bridge_binary_cli_and_identity()
    anyio.run(test_cli_state_dir_propagation_and_sse_reconnect)
    print("PASS: side-by-side port/store isolation, binary staging, sealed backup continuity, and SSE reconnect")


if __name__ == "__main__":
    main()
