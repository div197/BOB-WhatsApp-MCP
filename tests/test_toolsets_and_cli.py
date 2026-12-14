#!/usr/bin/env python3
"""Verify modular MCP toolsets (core/social/orchestrator/full) and CLI entrypoint."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

import anyio
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
sys.path.insert(0, str(SRC_DIR))

from bob_whatsapp_mcp.paths import connect_sqlite
from bob_whatsapp_mcp.toolsets import (
    CORE_TOOLS,
    FULL_TOOLS,
    ORCHESTRATOR_TOOLS,
    PROGRESSIVE_TOOLS,
    SOCIAL_TOOLS,
    normalize_toolset,
    tools_for_toolset,
)


async def verify_core_stdio_toolset() -> None:
    with tempfile.TemporaryDirectory() as directory:
        db = Path(directory) / "messages.db"
        with connect_sqlite(db) as conn:
            conn.execute("CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT)")
            conn.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TEXT, is_from_me INTEGER, media_type TEXT)")

        existing_pp = os.environ.get("PYTHONPATH", "")
        py_path = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "bob_whatsapp_mcp.cli", "serve", "--toolset", "core"],
            cwd=ROOT,
            env={
                **os.environ,
                "PYTHONPATH": py_path,
                "BOB_WHATSAPP_HOME": directory,
                "BOB_WHATSAPP_MESSAGES_DB": str(db),
                "BOB_WHATSAPP_API_BASE_URL": "http://127.0.0.1:0/api",
            },
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                listed = await session.list_tools()
                names = {tool.name for tool in listed.tools}
                assert names == set(CORE_TOOLS), f"Unexpected core tools: {names ^ CORE_TOOLS}"
                res = await session.read_resource("whatsapp://status")
                payload = json.loads(" ".join(i.text for i in res.contents if hasattr(i, "text")))
                assert payload["toolset"] == "core"
                assert payload["tool_count"] == len(CORE_TOOLS)


async def verify_progressive_stdio_toolset() -> None:
    with tempfile.TemporaryDirectory() as directory:
        db = Path(directory) / "messages.db"
        with connect_sqlite(db) as conn:
            conn.executescript(
                """
                CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT);
                CREATE TABLE messages (
                    id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TEXT,
                    is_from_me INTEGER, media_type TEXT, PRIMARY KEY (id, chat_jid)
                );
                CREATE TABLE contact_identities (
                    canonical_jid TEXT NOT NULL, alias_jid TEXT NOT NULL,
                    identity_kind TEXT NOT NULL, display_label TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (canonical_jid, alias_jid)
                );
                INSERT INTO chats VALUES ('15550002222@s.whatsapp.net', 'Priya Progressive', '2026-09-01T10:00:00Z');
                INSERT INTO contact_identities(canonical_jid, alias_jid, identity_kind, display_label)
                VALUES
                    ('15550002222@s.whatsapp.net', '15550002222@s.whatsapp.net', 'pn', 'Priya Progressive'),
                    ('15550002222@s.whatsapp.net', '@priya.dev', 'username', 'Priya Progressive');
                """
            )

        existing_pp = os.environ.get("PYTHONPATH", "")
        py_path = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "bob_whatsapp_mcp.cli", "serve", "--toolset", "progressive"],
            cwd=ROOT,
            env={
                **os.environ,
                "PYTHONPATH": py_path,
                "BOB_WHATSAPP_HOME": directory,
                "BOB_WHATSAPP_MESSAGES_DB": str(db),
                "BOB_WHATSAPP_API_BASE_URL": "http://127.0.0.1:0/api",
            },
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                listed = await session.list_tools()
                names = {tool.name for tool in listed.tools}
                assert names == set(PROGRESSIVE_TOOLS), f"Unexpected progressive tools: {names ^ PROGRESSIVE_TOOLS}"

                disc = await session.call_tool(
                    "discover_whatsapp_tools",
                    {"query": "poll", "include_parameters": True},
                )
                disc_payload = json.loads(" ".join(i.text for i in disc.content if hasattr(i, "text")))
                assert disc_payload["active_toolset"] == "progressive"
                assert any(t["name"] == "get_poll_results" and "parameters" in t for t in disc_payload["tools"])

                ident = await session.call_tool("resolve_contact_identity", {"identifier": "@priya.dev"})
                ident_payload = json.loads(" ".join(i.text for i in ident.content if hasattr(i, "text")))
                assert ident_payload["resolved"] is True
                assert ident_payload["canonical_jid"] == "15550002222@s.whatsapp.net"

                # Hidden read tool still runs through invoke_governed_tool
                inv_read = await session.call_tool(
                    "invoke_governed_tool",
                    {"tool_name": "get_chat", "arguments": {"chat_jid": "15550002222@s.whatsapp.net"}},
                )
                inv_read_payload = json.loads(" ".join(i.text for i in inv_read.content if hasattr(i, "text")))
                assert inv_read_payload["success"] is True and inv_read_payload["invoked_tool"] == "get_chat"

                # Governance check: confirm=False must still be blocked cleanly via invoke_governed_tool
                inv_blocked = await session.call_tool(
                    "invoke_governed_tool",
                    {
                        "tool_name": "send_poll",
                        "arguments": {"recipient": "15550002222@s.whatsapp.net", "question": "Go?", "options": ["Yes", "No"], "confirm": False},
                    },
                )
                inv_blocked_payload = json.loads(" ".join(i.text for i in inv_blocked.content if hasattr(i, "text")))
                assert inv_blocked_payload["success"] is False
                assert inv_blocked_payload["confirmation_required"] is True


def main() -> None:
    assert normalize_toolset("whatsapp") == "social"
    assert normalize_toolset("minimal") == "core"
    assert normalize_toolset("compact") == "progressive"
    assert normalize_toolset("meta") == "progressive"
    assert len(CORE_TOOLS) == 30
    assert len(PROGRESSIVE_TOOLS) == 14
    assert len(SOCIAL_TOOLS) == 92
    assert len(ORCHESTRATOR_TOOLS) == 63
    assert len(FULL_TOOLS) == 127
    assert CORE_TOOLS < SOCIAL_TOOLS < FULL_TOOLS
    assert PROGRESSIVE_TOOLS < FULL_TOOLS
    assert tools_for_toolset("full") == FULL_TOOLS
    assert tools_for_toolset("progressive") == PROGRESSIVE_TOOLS

    existing_pp = os.environ.get("PYTHONPATH", "")
    py_path = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)
    env = {**os.environ, "PYTHONPATH": py_path}

    with tempfile.TemporaryDirectory() as directory:
        isolated_home = Path(directory) / "isolated-home"
        isolated_env = {
            **env,
            "HOME": str(isolated_home),
            "USERPROFILE": str(isolated_home),
            "APPDATA": str(isolated_home / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(isolated_home / "AppData" / "Local"),
            "CODEX_HOME": str(isolated_home / ".codex"),
        }
        init_res = subprocess.run(
            [sys.executable, "-m", "bob_whatsapp_mcp.cli", "--state-dir", directory, "init", "--toolset", "core"],
            env=isolated_env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(init_res.stdout)["initialized"] is True

        doctor_res = subprocess.run(
            [sys.executable, "-m", "bob_whatsapp_mcp.cli", "--state-dir", directory, "doctor"],
            env=isolated_env,
            capture_output=True,
            text=True,
            check=True,
        )
        doc = json.loads(doctor_res.stdout)
        assert doc["initialized"] is True and doc["paired"] is False
        assert isinstance(doc["next_steps"], list) and any("pair" in step for step in doc["next_steps"])

        # Guided onboard --non-interactive --client auto detects clients in fake HOME
        fake_home = Path(directory) / "fake-home"
        (fake_home / ".cursor").mkdir(parents=True)
        (fake_home / ".gemini" / "config").mkdir(parents=True)
        (fake_home / ".gemini" / "config" / "mcp_config.json").write_text('{"mcpServers":{}}\n', encoding="utf-8")
        fake_bin = Path(directory) / "fake-bridge-bin"
        fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
        fake_bin.chmod(0o755)
        onboard_res = subprocess.run(
            [
                sys.executable,
                "-m",
                "bob_whatsapp_mcp.cli",
                "--state-dir",
                directory,
                "onboard",
                "--non-interactive",
                "--client",
                "auto",
                "--toolset",
                "progressive",
            ],
            env={
                **isolated_env,
                "PATH": os.defpath,
                "HOME": str(fake_home),
                "USERPROFILE": str(fake_home),
                "APPDATA": str(fake_home / "AppData" / "Roaming"),
                "LOCALAPPDATA": str(fake_home / "AppData" / "Local"),
                "CODEX_HOME": str(fake_home / ".codex"),
                "BOB_WHATSAPP_BRIDGE_BIN": str(fake_bin),
            },
            capture_output=True,
            text=True,
            check=True,
        )
        onboard_payload = json.loads(onboard_res.stdout)
        assert onboard_payload["onboarded"] is True
        assert onboard_payload["toolset"] == "progressive"
        configured_names = {item["client"] for item in onboard_payload["configured_clients"]}
        assert {"antigravity", "cursor"} <= configured_names

        tools_res = subprocess.run(
            [sys.executable, "-m", "bob_whatsapp_mcp.cli", "tools", "--toolset", "core"],
            env=isolated_env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(tools_res.stdout)["count"] == len(CORE_TOOLS)

        sec_res = subprocess.run(
            [sys.executable, "-m", "bob_whatsapp_mcp.cli", "--state-dir", directory, "secrets", "status"],
            env={**isolated_env, "BOB_WHATSAPP_SECRET_BACKEND": "private_file"},
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(sec_res.stdout)["backend"] == "private_file"

        audit_res = subprocess.run(
            [sys.executable, "-m", "bob_whatsapp_mcp.cli", "--state-dir", directory, "audit", "verify"],
            env=isolated_env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(audit_res.stdout)["audit_valid"] is True

    anyio.run(verify_core_stdio_toolset)
    anyio.run(verify_progressive_stdio_toolset)
    print("PASS: modular toolsets (core/progressive/social/orchestrator/full) and CLI lifecycle")


if __name__ == "__main__":
    main()
