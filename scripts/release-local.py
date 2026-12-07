#!/usr/bin/env python3
"""Offline cross-platform release packager for BOB WhatsApp MCP (zero external CI dependency)."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify tests and build all 6 OS/arch binaries, wheels, and sdist locally.")
    parser.add_argument("--out", default=str(ROOT / "dist"), help="Output release directory")
    parser.add_argument("--target", action="append", help="Optional subset of targets for build-wheels.py")
    parser.add_argument("--skip-verify", action="store_true", help="Skip running verify-all.py first")
    args = parser.parse_args()

    out_dir = Path(args.out).resolve()
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if not args.skip_verify:
        subprocess.run([sys.executable, str(ROOT / "scripts" / "verify-all.py")], cwd=ROOT, check=True)

    cmd = [sys.executable, str(ROOT / "scripts" / "build-wheels.py"), "--out", str(out_dir), "--sdist", "--verify"]
    for target in args.target or ():
        cmd.extend(["--target", target])
    subprocess.run(cmd, cwd=ROOT, check=True)

    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    summary = {
        "version": version,
        "output_dir": str(out_dir),
        "artifacts": [
            {
                "path": path.relative_to(out_dir).as_posix(),
                "bytes": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            for path in sorted(out_dir.rglob("*"))
            if path.is_file() and path.name != "RELEASE_SUMMARY.json" and not path.name.startswith(".")
        ],
        "publish_commands": [
            f"uv publish {out_dir / '*.whl'} {out_dir / '*.tar.gz'}",
            "docker build -t ghcr.io/div197/bob-whatsapp-mcp:" + version + " .",
        ],
    }
    (out_dir / "RELEASE_SUMMARY.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"release_ready": True, "version": version, "artifact_count": len(summary["artifacts"]), "summary": str(out_dir / "RELEASE_SUMMARY.json")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
