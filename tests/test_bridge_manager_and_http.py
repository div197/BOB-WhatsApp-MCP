#!/usr/bin/env python3
"""Verify bridge sidecar discovery/spawn lifecycle and Streamable HTTP bearer gate."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading

import anyio

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bob_whatsapp_mcp.bridge_manager import (
    ensure_bridge_running,
    is_session_paired,
    probe_bridge_status,
    service_status,
)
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

    # Default allowlist still rejects untrusted external browser origins while permitting loopback browsers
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
                json.dumps({"pid": os.getpid(), "port": port, "api_base_url": f"http://127.0.0.1:{port}/api"}),
                encoding="utf-8",
            )
            managed = ensure_bridge_running(state_dir, configured_url="http://127.0.0.1:0/api", auto_start=True)
            assert managed is not None
            assert managed.started_by_us is False
            assert managed.port == port
            assert probe_bridge_status(managed.api_base_url)["logged_in"] is True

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
            try:
                spawned = ensure_bridge_running(mock_state, configured_url="http://127.0.0.1:0/api", auto_start=True)
                assert spawned is not None and spawned.started_by_us is True
                assert (mock_state / "bridge.runtime.json").is_file()
                assert probe_bridge_status(spawned.api_base_url)["connected"] is True
                spawned.stop()
                assert not (mock_state / "bridge.runtime.json").exists()
            finally:
                if prev_bin is None:
                    os.environ.pop("BOB_WHATSAPP_BRIDGE_BIN", None)
                else:
                    os.environ["BOB_WHATSAPP_BRIDGE_BIN"] = prev_bin
    finally:
        server.shutdown()
        server.server_close()

    # Remote Streamable HTTP without bearer token must fail closed
    try:
        run_server(transport="streamable-http", host="0.0.0.0", port=8765)
        raise AssertionError("Non-loopback streamable-http allowed without bearer token")
    except ValueError:
        pass

    anyio.run(verify_bearer_asgi_gate)
    print("PASS: bridge sidecar attach/spawn/stop lifecycle and Streamable HTTP bearer gate")


if __name__ == "__main__":
    main()
