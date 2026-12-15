#!/usr/bin/env python3
"""Verify cross-platform path URIs, audio passthrough, and MCP client adapters."""

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bob_whatsapp_mcp import audio, clients, paths, secrets_store


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        db_path = root / "store" / "messages.db"
        uri = paths.sqlite_ro_uri(db_path)
        assert uri.startswith("file:///") and uri.endswith("?mode=ro")

        # Verify audio passthrough for .ogg when ffmpeg is absent
        ogg = root / "voice.ogg"
        ogg.write_bytes(b"OggSsynthetic")
        with patch.object(shutil, "which", return_value=None):
            temp_out = audio.convert_to_opus_ogg_temp(str(ogg))
            assert Path(temp_out).read_bytes() == b"OggSsynthetic"
            Path(temp_out).unlink()

        mp3 = root / "voice.mp3"
        mp3.write_bytes(b"ID3")
        with patch.object(shutil, "which", return_value=None):
            try:
                audio.convert_to_opus_ogg_temp(str(mp3))
                raise AssertionError("mp3 transcoding succeeded without ffmpeg")
            except RuntimeError as err:
                assert "ffmpeg" in str(err).lower()

        # Verify client JSON registration preserves unrelated servers across platforms
        fake_home = root / "home"
        fake_home.mkdir()
        antigravity_cfg = fake_home / ".gemini" / "config" / "mcp_config.json"
        antigravity_cfg.parent.mkdir(parents=True)
        antigravity_cfg.write_text('{"mcpServers":{"existing-tool":{"command":"echo"}}}\n', encoding="utf-8")

        with (
            patch.object(Path, "home", return_value=fake_home),
            patch.dict(
                os.environ,
                {
                    "APPDATA": str(fake_home / "AppData" / "Roaming"),
                    "LOCALAPPDATA": str(fake_home / "AppData" / "Local"),
                    "CODEX_HOME": str(fake_home / ".codex"),
                },
            ),
        ):
            clients.setup_client("antigravity", toolset="core")
            clients.setup_client("antigravity", toolset="full")
            clients.setup_client("cursor", toolset="social")
            clients.setup_client("vscode", toolset="core", workspace_dir=root)

            ag_data = json.loads(antigravity_cfg.read_text(encoding="utf-8"))
            assert "existing-tool" in ag_data["mcpServers"]
            assert clients.SERVER_NAME in ag_data["mcpServers"]
            assert "full" in ag_data["mcpServers"][clients.SERVER_NAME]["args"]

            vs_data = json.loads((root / ".vscode" / "mcp.json").read_text(encoding="utf-8"))
            assert vs_data["servers"][clients.SERVER_NAME]["type"] == "stdio"

            clients.uninstall_client("antigravity")
            ag_after = json.loads(antigravity_cfg.read_text(encoding="utf-8"))
            assert "existing-tool" in ag_after["mcpServers"]
            assert clients.SERVER_NAME not in ag_after["mcpServers"]

            # Verify client detection picks up configured clients cleanly
            detected = clients.detect_installed_clients()
            assert "antigravity" in detected and "cursor" in detected

        # Verify Antigravity directory fallback uses ~/.gemini/antigravity/mcp_config.json
        ag_home = root / "ag-dir-home"
        (ag_home / ".gemini" / "antigravity").mkdir(parents=True)
        with patch.object(Path, "home", return_value=ag_home):
            ag_res = clients.setup_client("antigravity", toolset="core")
            assert Path(ag_res["path"]).resolve() == (ag_home / ".gemini" / "antigravity" / "mcp_config.json").resolve()

        # Verify packaged wheel layout installs Codex operator skill cleanly when repo_root/skills is absent
        fake_pkg_root = root / "site-packages" / "bob_whatsapp_mcp"
        fake_pkg_skill = fake_pkg_root / "skills" / "bob-whatsapp-operator"
        fake_pkg_skill.mkdir(parents=True)
        (fake_pkg_skill / "SKILL.md").write_text("# Packaged Skill\n", encoding="utf-8")
        codex_dest = root / "wheel-codex"
        with (
            patch.object(clients, "__file__", str(fake_pkg_root / "clients.py")),
            patch.dict(os.environ, {"CODEX_HOME": str(codex_dest)}),
        ):
            installed_skill = clients._install_codex_skill(dry_run=False)
            assert installed_skill == str(codex_dest / "skills" / "bob-whatsapp-operator")
            assert (codex_dest / "skills" / "bob-whatsapp-operator" / "SKILL.md").is_file()

        # Verify sibling binary resolution when PATH lacks bob-whatsapp-mcp
        fake_bin_dir = root / "bin-sibling"
        fake_bin_dir.mkdir()
        sibling_mcp = fake_bin_dir / ("bob-whatsapp-mcp.exe" if sys.platform == "win32" else "bob-whatsapp-mcp")
        sibling_mcp.write_text("#!/bin/sh\n", encoding="utf-8")
        if sys.platform != "win32":
            sibling_mcp.chmod(0o755)
        fake_py = fake_bin_dir / ("python.exe" if sys.platform == "win32" else "python")
        fake_py.write_text("#!/bin/sh\n", encoding="utf-8")
        with patch.object(shutil, "which", return_value=None), patch.object(sys, "executable", str(fake_py)):
            resolved_cmd, resolved_args = clients._mcp_server_command("progressive", auto_bridge=True)
            assert Path(resolved_cmd).resolve() == sibling_mcp.resolve()
            assert resolved_args == ["--toolset", "progressive", "--auto-bridge"]

        # Verify UTF-8 BOM JSON configs upsert cleanly and failing CLI falls back to JSON
        bom_home = root / "bom-home"
        bom_cursor = bom_home / ".cursor" / "mcp.json"
        bom_cursor.parent.mkdir(parents=True)
        bom_cursor.write_text("\ufeff" + '{"mcpServers":{"other":{"command":"echo"}}}\n', encoding="utf-8")
        with patch.object(Path, "home", return_value=bom_home):
            clients.setup_client("cursor", toolset="core")
            bom_after = json.loads(bom_cursor.read_text(encoding="utf-8"))
            assert "other" in bom_after["mcpServers"] and clients.SERVER_NAME in bom_after["mcpServers"]
            import subprocess as _sp
            with patch.object(clients, "_find_client_cli", return_value="claude"), patch.object(
                clients, "_run_cli_mcp", side_effect=_sp.CalledProcessError(1, ["claude"])
            ):
                claude_res = clients.setup_client("claude-code", toolset="core")
                assert claude_res["method"] == "json" and (bom_home / ".claude.json").is_file()
                claude_rm = clients.uninstall_client("claude-code")
                assert claude_rm["removed"] is True
                assert clients.SERVER_NAME not in json.loads((bom_home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]

        # Verify symlinked venv sys.executable resolves sibling entrypoint before .resolve()
        if sys.platform != "win32":
            real_py_dir = root / "real-python" / "bin"
            real_py_dir.mkdir(parents=True)
            real_py = real_py_dir / "python3"
            real_py.write_text("#!/bin/sh\n", encoding="utf-8")
            venv_bin = root / "uv-venv" / "bin"
            venv_bin.mkdir(parents=True)
            venv_mcp = venv_bin / "bob-whatsapp-mcp"
            venv_mcp.write_text("#!/bin/sh\n", encoding="utf-8")
            venv_mcp.chmod(0o755)
            venv_py = venv_bin / "python"
            venv_py.symlink_to(real_py)
            with patch.object(shutil, "which", return_value=None), patch.object(sys, "executable", str(venv_py)):
                resolved_venv_cmd, _ = clients._mcp_server_command("core")
                assert Path(resolved_venv_cmd) == venv_mcp

        # Verify read-only SQLite access never creates a spurious empty messages.db and stays quiet on Day 1
        missing_db = root / "missing-store" / "messages.db"
        missing_db.parent.mkdir(parents=True)
        from bob_whatsapp_mcp import whatsapp
        import io as _io

        prev_db = whatsapp.MESSAGES_DB_PATH
        whatsapp.MESSAGES_DB_PATH = str(missing_db)
        stderr_buf = _io.StringIO()
        try:
            with patch.object(sys, "stderr", stderr_buf):
                assert whatsapp.search_contacts("alice") == []
                assert whatsapp.list_chats(limit=1) == []
            assert not missing_db.exists()
            assert stderr_buf.getvalue() == ""
        finally:
            whatsapp.MESSAGES_DB_PATH = prev_db

    # Verify OS state directory helper honors override
    with patch.dict(os.environ, {"BOB_WHATSAPP_HOME": "/custom/bob-home"}):
        assert paths.default_state_dir() == Path("/custom/bob-home")

    # Verify Windows .ps1 npm shims resolve safely without WinError 193
    with tempfile.TemporaryDirectory() as shim_dir:
        ps_shim = Path(shim_dir) / "codex.ps1"
        ps_shim.write_text("# shim\n", encoding="utf-8")
        with patch.object(clients, "is_windows", return_value=True), patch.object(
            shutil, "which", return_value="powershell"
        ):
            wrapped = clients._cli_command_argv(str(ps_shim), "mcp", "get", "bob")
            assert wrapped[0] == "powershell" and "-File" in wrapped and str(ps_shim) in wrapped
            cmd_shim = Path(shim_dir) / "codex.cmd"
            cmd_shim.write_text("@echo off\n", encoding="utf-8")
            preferred = clients._cli_command_argv(str(ps_shim), "mcp", "get", "bob")
            assert preferred == [str(cmd_shim), "mcp", "get", "bob"]

    # Verify Linux D-Bus session bus auto-discovery when DBUS_SESSION_BUS_ADDRESS is unset
    if hasattr(secrets_store, "_linux_dbus_address") and sys.platform != "win32":
        import socket

        with tempfile.TemporaryDirectory() as bus_root:
            bus_sock = Path(bus_root) / "bus"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.bind(str(bus_sock))
                with (
                    patch.object(secrets_store, "is_windows", return_value=False),
                    patch.object(secrets_store, "is_macos", return_value=False),
                    patch.dict(os.environ, {"XDG_RUNTIME_DIR": bus_root}, clear=False),
                ):
                    os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
                    assert secrets_store._linux_dbus_address() == f"unix:path={bus_sock}"

    print("PASS: cross-platform URI paths, audio fallback, and multi-client MCP registration")


if __name__ == "__main__":
    main()
