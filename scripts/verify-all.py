#!/usr/bin/env python3
"""Cross-platform verification gate for Go bridge, Python tests, MCP contracts, and packaging."""

from __future__ import annotations

import compileall
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parent.parent
BRIDGE_DIR = ROOT / "bridge"
TESTS_DIR = ROOT / "tests"
SRC_DIR = ROOT / "src"

SENSITIVE_ENV_VARS = (
    "BOB_WHATSAPP_HOME",
    "BOB_WHATSAPP_STATE_DIR",
    "BOB_WHATSAPP_PROFILE",
    "BOB_WHATSAPP_MESSAGES_DB",
    "BOB_WHATSAPP_API_BASE_URL",
    "BOB_WHATSAPP_BRIDGE_TOKEN",
    "BOB_WHATSAPP_BRIDGE_TOKEN_FILE",
    "BOB_WHATSAPP_BRIDGE_UDS",
    "BOB_WHATSAPP_READ_VIA_BRIDGE",
    "BOB_WHATSAPP_USE_UDS",
    "WHATSAPP_MESSAGES_DB",
    "WHATSAPP_SESSION_DB",
    "WHATSAPP_API_BASE_URL",
    "WHATSAPP_BRIDGE_TOKEN",
    "WHATSAPP_BRIDGE_TOKEN_FILE",
)


def main() -> int:
    env = dict(os.environ)
    for key in SENSITIVE_ENV_VARS:
        env.pop(key, None)
    env["CGO_ENABLED"] = "0"
    env["PYTHONPATH"] = str(SRC_DIR)

    print("==> 1. Checking Go formatting, tests, and vet (CGO_ENABLED=0)...")
    fmt = subprocess.run(["gofmt", "-l", "."], cwd=BRIDGE_DIR, env=env, capture_output=True, text=True, check=True)
    if fmt.stdout.strip():
        print(f"Go files need gofmt:\n{fmt.stdout}", file=sys.stderr)
        return 1
    subprocess.run(["go", "test", "./..."], cwd=BRIDGE_DIR, env=env, check=True)
    subprocess.run(["go", "vet", "./..."], cwd=BRIDGE_DIR, env=env, check=True)

    print("==> 2. Running cross-platform Python & MCP verification suites...")
    test_files = sorted(TESTS_DIR.glob("test_*.py"))
    if not test_files:
        print("No test files found under tests/", file=sys.stderr)
        return 1
    for test_file in test_files:
        print(f"  -> {test_file.name}")
        subprocess.run([sys.executable, str(test_file)], cwd=ROOT, env=env, check=True)

    print("==> 3. Compiling Python sources...")
    if not compileall.compile_dir(str(SRC_DIR), quiet=1):
        return 1

    print("PASS: BOB WhatsApp MCP full cross-platform verification gate")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
