#!/usr/bin/env python3
"""Verify modular MCP toolsets (core/social/orchestrator/full) and CLI entrypoint."""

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

from bob_whatsapp_mcp.toolsets import (
    CORE_TOOLS,
    FULL_TOOLS,
    ORCHESTRATOR_TOOLS,
    SOCIAL_TOOLS,
    normalize_toolset,
    tools_for_toolset,
)


async def verify_core_stdio_toolset() -> None:
    with tempfile.TemporaryDirectory() as directory:
        db = Path(directory) / "messages.db"
        with sqlite3.connect(db) as conn:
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


def main() -> None:
    assert normalize_toolset("whatsapp") == "social"
    assert normalize_toolset("minimal") == "core"
    assert len(CORE_TOOLS) == 27
    assert len(SOCIAL_TOOLS) == 89
    assert len(ORCHESTRATOR_TOOLS) == 60
    assert len(FULL_TOOLS) == 122
    assert CORE_TOOLS < SOCIAL_TOOLS < FULL_TOOLS
    assert tools_for_toolset("full") == FULL_TOOLS

    existing_pp = os.environ.get("PYTHONPATH", "")
    py_path = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)
    env = {**os.environ, "PYTHONPATH": py_path}

    with tempfile.TemporaryDirectory() as directory:
        init_res = subprocess.run(
            [sys.executable, "-m", "bob_whatsapp_mcp.cli", "--state-dir", directory, "init", "--toolset", "core"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(init_res.stdout)["initialized"] is True

        doctor_res = subprocess.run(
            [sys.executable, "-m", "bob_whatsapp_mcp.cli", "--state-dir", directory, "doctor"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        doc = json.loads(doctor_res.stdout)
        assert doc["initialized"] is True and doc["paired"] is False

        tools_res = subprocess.run(
            [sys.executable, "-m", "bob_whatsapp_mcp.cli", "tools", "--toolset", "core"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(tools_res.stdout)["count"] == len(CORE_TOOLS)

        sec_res = subprocess.run(
            [sys.executable, "-m", "bob_whatsapp_mcp.cli", "--state-dir", directory, "secrets", "status"],
            env={**env, "BOB_WHATSAPP_SECRET_BACKEND": "private_file"},
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(sec_res.stdout)["backend"] == "private_file"

        audit_res = subprocess.run(
            [sys.executable, "-m", "bob_whatsapp_mcp.cli", "--state-dir", directory, "audit", "verify"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(audit_res.stdout)["audit_valid"] is True

    anyio.run(verify_core_stdio_toolset)
    print("PASS: modular toolsets (core/social/orchestrator/full) and CLI lifecycle")


if __name__ == "__main__":
    main()
