#!/usr/bin/env python3
"""Verify bridge sidecar discovery/spawn lifecycle and Streamable HTTP bearer gate."""

import atexit
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

import anyio

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

_TEST_STATE_DIR = tempfile.TemporaryDirectory()
atexit.register(_TEST_STATE_DIR.cleanup)
os.environ.setdefault("BOB_WHATSAPP_HOME", _TEST_STATE_DIR.name)

from unittest.mock import patch

from bob_whatsapp_mcp.bridge_manager import (
    ensure_bridge_running,
    has_bridge_token_available,
    install_service,
    is_session_paired,
    probe_bridge_status,
    resolve_bridge_token_env,
    select_loopback_port,
    service_status,
)
from bob_whatsapp_mcp import bridge_manager
from bob_whatsapp_mcp import server as mcp_server
from bob_whatsapp_mcp.paths import connect_sqlite
from bob_whatsapp_mcp.server import _BearerAuthASGI, run_server


class _FakeStatusHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/api/status":
            body = json.dumps({"success": True, "connected": True, "logged_in": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/bridge-identity":
            if self.headers.get("X-BOB-Bridge-Token") != "synthetic-id-token":
                self.send_response(401)
                self.end_headers()
                return
            body = json.dumps({"success": True, "bridge": "bob-whatsapp-mcp", "store_id": "deadbeef"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


async def verify_bearer_asgi_gate() -> None:
    async def ok_app(scope, receive, send) -> None:  # type: ignore[no-untyped-def]
        del scope, receive
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    gated = _BearerAuthASGI(ok_app, "synthetic-http-secret", allowed_origins=("https://trusted.local",))

    async def call_with_headers(headers: list[tuple[bytes, bytes]]) -> tuple[int, bytes]:
        captured: dict[str, object] = {}

        async def receive() -> dict[str, object]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, object]) -> None:
            if message["type"] == "http.response.start":
                captured["status"] = message["status"]
                captured["headers"] = dict(message.get("headers") or ())
            elif message["type"] == "http.response.body":
                captured["body"] = message.get("body", b"")

        await gated({"type": "http", "headers": headers}, receive, send)
        return int(captured["status"]), bytes(captured["body"])

    status, body = await call_with_headers([(b"origin", b"https://evil.example"), (b"authorization", b"Bearer synthetic-http-secret")])
    assert status == 403 and body == b"Forbidden Origin"

    status, body = await call_with_headers([])
    assert status == 401 and body == b"Unauthorized"

    status, body = await call_with_headers([(b"authorization", b"Bearer wrong")])
    assert status == 401

    status, body = await call_with_headers([(b"origin", b"https://trusted.local"), (b"authorization", b"Bearer synthetic-http-secret")])
    assert status == 200 and body == b"ok"

    # Even with BOB_WHATSAPP_ALLOWED_ORIGINS unset, non-loopback browser origins must fail closed while loopback/no-origin succeed
    default_gated = _BearerAuthASGI(ok_app, "synthetic-http-secret")

    async def call_default(headers: list[tuple[bytes, bytes]]) -> int:
        captured: dict[str, object] = {}

        async def receive() -> dict[str, object]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, object]) -> None:
            if message["type"] == "http.response.start":
                captured["status"] = message["status"]

        await default_gated({"type": "http", "headers": headers}, receive, send)
        return int(captured["status"])

    assert await call_default([(b"origin", b"https://evil.example"), (b"authorization", b"Bearer synthetic-http-secret")]) == 403
    assert await call_default([(b"origin", b"http://localhost:3000"), (b"authorization", b"Bearer synthetic-http-secret")]) == 200
    assert await call_default([(b"origin", b"http://127.0.0.1:5173"), (b"authorization", b"Bearer synthetic-http-secret")]) == 200
    assert await call_default([(b"authorization", b"Bearer synthetic-http-secret")]) == 200


def main() -> None:
    server = HTTPServer(("127.0.0.1", 0), _FakeStatusHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            # Unpaired dir returns None cleanly when no metadata matches
            assert ensure_bridge_running(state_dir, configured_url="http://127.0.0.1:0/api", auto_start=True) is None

            # Interrupted pairing leaves empty whatsmeow_device table -> must report unpaired
            incomplete_state = Path(directory) / "incomplete-pair"
            incomplete_store = incomplete_state / "bridge" / "store"
            incomplete_store.mkdir(parents=True)
            with connect_sqlite(incomplete_store / "whatsapp.db") as wa_conn:
                wa_conn.execute("CREATE TABLE whatsmeow_device (jid TEXT)")
            assert is_session_paired(incomplete_state) is False
            with connect_sqlite(incomplete_store / "whatsapp.db") as wa_conn:
                wa_conn.execute("INSERT INTO whatsmeow_device VALUES ('15550001111:1@s.whatsapp.net')")
            assert is_session_paired(incomplete_state) is True

            # Runtime metadata pointing to healthy loopback bridge attaches without spawning
            runtime_file = state_dir / "bridge.runtime.json"
            runtime_file.write_text(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "port": port,
                        "api_base_url": f"http://127.0.0.1:{port}/api",
                        "store_dir": str(state_dir / "bridge" / "store"),
                    }
                ),
                encoding="utf-8",
            )
            managed = ensure_bridge_running(state_dir, configured_url="http://127.0.0.1:0/api", auto_start=True)
            assert managed is not None
            assert managed.started_by_us is False
            assert managed.port == port
            assert managed.store_dir == str(state_dir / "bridge" / "store")
            assert probe_bridge_status(managed.api_base_url)["logged_in"] is True
            # probe_bridge_identity must bypass ambient HTTP_PROXY/HTTPS_PROXY on loopback hosts
            (state_dir / "bridge.token").write_text("synthetic-id-token\n", encoding="utf-8")
            with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9"}):
                identity = bridge_manager.probe_bridge_identity(managed.api_base_url, state_dir)
                assert identity is not None and identity["store_id"] == "deadbeef"
            (state_dir / "bridge.token").unlink()

            # Keychain/DPAPI-sealed token parity when plaintext bridge.token was purged
            sealed_state = Path(directory) / "sealed-state"
            (sealed_state / "bridge" / "store").mkdir(parents=True)
            with patch.object(bridge_manager, "detect_secret_backend", return_value="macos_keychain"), patch.object(
                bridge_manager, "load_native_secret", return_value="sealed-bridge-secret"
            ):
                assert has_bridge_token_available(sealed_state) is True
                sealed_env = resolve_bridge_token_env(sealed_state, {"BOB_WHATSAPP_HOME": str(sealed_state)})
                assert sealed_env["BOB_WHATSAPP_BRIDGE_TOKEN"] == "sealed-bridge-secret"

                # Missing bridge.token on disk still builds sealed CLI wrapper service invocation
                fake_home = sealed_state / "home"
                fake_home.mkdir(parents=True)
                with patch.object(bridge_manager, "is_session_paired", return_value=True), patch.object(
                    bridge_manager, "_ensure_installed_bridge_binary", return_value=sealed_state / "bridge" / "bin"
                ), patch.object(bridge_manager, "is_macos", return_value=True), patch.object(
                    bridge_manager.Path, "home", return_value=fake_home
                ), patch.object(
                    bridge_manager.subprocess, "run"
                ) as run_mock:
                    (sealed_state / "bridge" / "bin").write_text("", encoding="utf-8")
                    res = install_service(sealed_state, port=8123)
                    plist_file = Path(res["path"])
                    assert res["installed"] is True and run_mock.called and plist_file.is_file()
                    plist_text = plist_file.read_text(encoding="utf-8", errors="ignore")
                    assert "sealed-bridge-secret" not in plist_text and "up" in plist_text
                # Occupied custom port fails fast; ephemeral port 0 picks free loopback port
                assert select_loopback_port(0) > 0
                try:
                    select_loopback_port(port)
                    raise AssertionError("Expected busy custom port to fail")
                except RuntimeError:
                    pass

                # Transient disconnect must report bridge_connecting, NOT relink_required
                with patch("bob_whatsapp_mcp.paths.find_bridge_binary", return_value=sealed_state / "bridge" / "bin"), patch.object(
                    bridge_manager, "is_session_paired", return_value=True
                ):
                    summary_reconnecting = mcp_server._onboarding_summary(
                        {"success": True, "connected": False, "logged_in": False, "logged_out": False}
                    )
                    assert summary_reconnecting["action_required"] == "bridge_connecting"
                    summary_logged_out = mcp_server._onboarding_summary(
                        {"success": True, "connected": False, "logged_in": False, "logged_out": True}
                    )
                    assert summary_logged_out["action_required"] == "relink_required"

                # Overwriting an installed bridge binary produces a fresh inode (macOS CS cache safety)
                src_bin = sealed_state / "src-bridge"
                src_bin.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
                src_bin.chmod(0o755)
                install_target_dir = sealed_state / "inode-check"
                with patch.object(bridge_manager, "find_bridge_binary", return_value=src_bin):
                    first_bin = bridge_manager.ensure_installed_bridge_binary(install_target_dir)
                    first_ino = first_bin.stat().st_ino
                    src_bin.write_text("#!/bin/sh\necho ok2\n", encoding="utf-8")
                    second_bin = bridge_manager.ensure_installed_bridge_binary(install_target_dir)
                    assert second_bin.stat().st_ino != first_ino

                # Log rotation keeps multi-year logs bounded
                rot_log = sealed_state / "logs" / "bridge.stdout.log"
                rot_log.parent.mkdir(parents=True, exist_ok=True)
                rot_log.write_bytes(b"x" * 128)
                bridge_manager._rotate_log_if_oversized(rot_log, max_bytes=64)
                assert not rot_log.exists() and (rot_log.parent / "bridge.stdout.log.1").read_bytes() == b"x" * 128

                # Windows & Linux install_service parity (explicit env, stale runtime cleanup, bridge_live, running probe)
                cross_home = sealed_state / "cross-home"
                cross_home.mkdir(parents=True, exist_ok=True)
                (sealed_state / "bridge.runtime.json").write_text("{}", encoding="utf-8")
                with patch.object(bridge_manager, "is_session_paired", return_value=True), patch.object(
                    bridge_manager, "_ensure_installed_bridge_binary", return_value=sealed_state / "bridge" / "bin"
                ), patch.object(bridge_manager, "is_macos", return_value=False), patch.object(
                    bridge_manager, "is_windows", return_value=True
                ), patch.object(bridge_manager.shutil, "which", side_effect=lambda n: "powershell" if n == "powershell" else None), patch.object(
                    bridge_manager.Path, "home", return_value=cross_home
                ), patch.object(bridge_manager.subprocess, "run") as win_run:
                    win_res = install_service(sealed_state, port=0)
                    cmd_file = Path(win_res["path"])
                    assert win_res["platform"] == "windows" and "bridge_live" in win_res
                    assert not (sealed_state / "bridge.runtime.json").exists()
                    cmd_text = cmd_file.read_text(encoding="utf-8")
                    assert "BOB_WHATSAPP_HOME=" in cmd_text and "BOB_WHATSAPP_BRIDGE_TOKEN_FILE=" in cmd_text
                    assert win_run.called
                    ps_calls = [str(call.args[0]) for call in win_run.call_args_list if call.args]
                    assert any("-WindowStyle Hidden" in item and "-EncodedCommand" in item for item in ps_calls)
                    with patch.object(bridge_manager.shutil, "which", return_value="schtasks"), patch.object(
                        bridge_manager.subprocess,
                        "run",
                        return_value=SimpleNamespace(returncode=0, stdout="TaskName: BOB\nStatus: Running\n"),
                    ):
                        assert bridge_manager._installed_service_starting(sealed_state) is True

                (sealed_state / "bridge.runtime.json").write_text("{}", encoding="utf-8")
                with patch.object(bridge_manager, "is_session_paired", return_value=True), patch.object(
                    bridge_manager, "_ensure_installed_bridge_binary", return_value=sealed_state / "bridge" / "bin"
                ), patch.object(bridge_manager, "is_macos", return_value=False), patch.object(
                    bridge_manager, "is_windows", return_value=False
                ), patch.object(bridge_manager, "_linux_linger_enabled", return_value=True), patch.object(
                    bridge_manager.Path, "home", return_value=cross_home
                ), patch.object(bridge_manager.subprocess, "run") as lin_run:
                    lin_res = install_service(sealed_state, port=0)
                    unit_file = Path(lin_res["path"])
                    assert lin_res["platform"] == "linux" and "bridge_live" in lin_res
                    assert not (sealed_state / "bridge.runtime.json").exists()
                    assert "BOB_WHATSAPP_HOME=" in unit_file.read_text(encoding="utf-8") and lin_run.called

                # Linux environments without systemd (Docker, Alpine, WSL2 without systemd) must fail cleanly
                for err in (FileNotFoundError("systemctl"), subprocess.CalledProcessError(1, ["systemctl"])):
                    with patch.object(bridge_manager, "is_session_paired", return_value=True), patch.object(
                        bridge_manager, "_ensure_installed_bridge_binary", return_value=sealed_state / "bridge" / "bin"
                    ), patch.object(bridge_manager, "is_macos", return_value=False), patch.object(
                        bridge_manager, "is_windows", return_value=False
                    ), patch.object(bridge_manager.Path, "home", return_value=cross_home), patch.object(
                        bridge_manager.subprocess, "run", side_effect=err
                    ):
                        no_sys_res = install_service(sealed_state, port=0)
                        assert no_sys_res["installed"] is False and no_sys_res["fallback"] == "auto-bridge"

            status = service_status(state_dir)
            assert status["bridge_live"] is True and status["paired"] is False

            # Paired dir with mock bridge executable spawns and stops cleanly
            mock_state = Path(directory) / "spawn-test"
            store = mock_state / "bridge" / "store"
            store.mkdir(parents=True)
            (store / "whatsapp.db").write_bytes(b"synthetic")
            (mock_state / "bridge.token").write_text("synthetic-token\n", encoding="utf-8")

            mock_bin = mock_state / "mock-bridge.py"
            mock_bin.write_text(
                f"""import json, sys, time
from pathlib import Path
import atexit
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
args = sys.argv[1:]
rt = Path(args[args.index('--runtime-file') + 1])
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        b = json.dumps({{'success': True, 'connected': True, 'logged_in': True}}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(b)))
        self.end_headers()
        self.wfile.write(b)
    def log_message(self, *a): return
s = HTTPServer(('127.0.0.1', 0), H)
p = s.server_address[1]
import os
rt.write_text(json.dumps({{'pid': os.getpid(), 'port': p, 'api_base_url': f'http://127.0.0.1:{{p}}/api'}}))
s.serve_forever()
""",
                encoding="utf-8",
            )
            wrapper = mock_state / ("mock-bridge.bat" if sys.platform == "win32" else "mock-bridge")
            if sys.platform == "win32":
                wrapper.write_text(f'@"{sys.executable}" "{mock_bin}" %*\r\n', encoding="utf-8")
            else:
                wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{mock_bin}" "$@"\n', encoding="utf-8")
                wrapper.chmod(0o755)

            prev_bin = os.environ.get("BOB_WHATSAPP_BRIDGE_BIN")
            os.environ["BOB_WHATSAPP_BRIDGE_BIN"] = str(wrapper)
            spawned = None
            try:
                spawned = ensure_bridge_running(mock_state, configured_url="http://127.0.0.1:0/api", auto_start=True)
                assert spawned is not None and spawned.started_by_us is True
                assert (mock_state / "bridge.runtime.json").is_file()
                assert probe_bridge_status(spawned.api_base_url)["connected"] is True
                spawned.stop()
                spawned = None
                assert not (mock_state / "bridge.runtime.json").exists()
            finally:
                if spawned is not None:
                    spawned.stop()
                if prev_bin is None:
                    os.environ.pop("BOB_WHATSAPP_BRIDGE_BIN", None)
                else:
                    os.environ["BOB_WHATSAPP_BRIDGE_BIN"] = prev_bin
    finally:
        server.shutdown()
        server.server_close()

    # Owned live bridge port on a fallback port (e.g. 18080) must be reused across service upgrades (no port drift).
    with tempfile.TemporaryDirectory() as drift_dir:
        drift_state = Path(drift_dir)
        drift_store = drift_state / "bridge" / "store"
        drift_store.mkdir(parents=True)
        store_id = bridge_manager.compute_store_id(drift_store)
        (drift_state / "bridge.runtime.json").write_text(
            json.dumps(
                {
                    "api_base_url": "http://127.0.0.1:18080/api",
                    "port": 18080,
                    "store_id": store_id,
                    "store_dir": str(drift_store),
                }
            ),
            encoding="utf-8",
        )
        with patch.object(bridge_manager, "is_local_port_in_use", return_value=True), patch.object(
            bridge_manager,
            "probe_bridge_status",
            side_effect=lambda url, **kw: {"success": True, "bridge": "bob-whatsapp-mcp", "store_id": store_id}
            if "18080" in url
            else {"success": True, "bridge": "other-app"},
        ):
            reused_port, auto_sel = bridge_manager.resolve_preferred_listen_port(drift_state, None)
            assert reused_port == 18080 and auto_sel is True, (reused_port, auto_sel)

    # Remote Streamable HTTP without bearer token or with weak/placeholder token must fail closed
    for bad_token in ("", "change-me-in-env", "replace-with-strong-secret", "short"):
        try:
            run_server(transport="streamable-http", host="0.0.0.0", port=8765, bearer_token=bad_token)
            raise AssertionError(f"Non-loopback streamable-http allowed weak bearer token: {bad_token!r}")
        except ValueError:
            pass

    anyio.run(verify_bearer_asgi_gate)
    print("PASS: bridge sidecar attach/spawn/stop lifecycle and Streamable HTTP bearer gate")


if __name__ == "__main__":
    main()
