#!/usr/bin/env python3
"""Build cross-platform CGO-free Go bridge binaries and PEP 425 platform Python wheels."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parent.parent
BRIDGE_DIR = ROOT / "bridge"
BIN_DIR = ROOT / "src" / "bob_whatsapp_mcp" / "bin"

TARGETS = {
    "linux-amd64": ("linux", "amd64", "manylinux_2_17_x86_64.manylinux2014_x86_64"),
    "linux-arm64": ("linux", "arm64", "manylinux_2_17_aarch64.manylinux2014_aarch64"),
    "darwin-amd64": ("darwin", "amd64", "macosx_10_15_x86_64"),
    "darwin-arm64": ("darwin", "arm64", "macosx_11_0_arm64"),
    "windows-amd64": ("windows", "amd64", "win_amd64"),
    "windows-arm64": ("windows", "arm64", "win_arm64"),
}


def clean_bin_dir() -> None:
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    for item in BIN_DIR.iterdir():
        if item.name != ".gitkeep":
            item.unlink()


def build_target(name: str, dist_dir: Path) -> tuple[Path, Path]:
    goos, goarch, wheel_tag = TARGETS[name]
    bin_name = "bob-whatsapp-bridge.exe" if goos == "windows" else "bob-whatsapp-bridge"
    clean_bin_dir()
    out_bin = BIN_DIR / bin_name
    env = {
        **os.environ,
        "CGO_ENABLED": "0",
        "GOOS": goos,
        "GOARCH": goarch,
    }
    subprocess.run(
        ["go", "build", "-trimpath", "-ldflags=-s -w", "-o", str(out_bin), "."],
        cwd=BRIDGE_DIR,
        env=env,
        check=True,
    )
    if goos != "windows":
        out_bin.chmod(0o755)

    standalone_dir = dist_dir / "binaries"
    standalone_dir.mkdir(parents=True, exist_ok=True)
    standalone_bin = standalone_dir / f"bob-whatsapp-bridge-{name}{'.exe' if goos == 'windows' else ''}"
    shutil.copy2(out_bin, standalone_bin)

    wheel_tmp = dist_dir / f"_tmp_{name}"
    shutil.rmtree(wheel_tmp, ignore_errors=True)
    wheel_tmp.mkdir(parents=True)
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(wheel_tmp), str(ROOT)],
        check=True,
    )
    built = list(wheel_tmp.glob("*.whl"))
    if len(built) != 1:
        raise RuntimeError(f"Expected 1 built wheel, got {built}")
    subprocess.run(
        ["uvx", "wheel", "tags", "--platform-tag", wheel_tag, "--remove", str(built[0])],
        check=True,
    )
    retagged = list(wheel_tmp.glob("*.whl"))
    final_wheel = dist_dir / retagged[0].name
    shutil.move(str(retagged[0]), str(final_wheel))
    shutil.rmtree(wheel_tmp, ignore_errors=True)
    return standalone_bin, final_wheel


def main() -> int:
    parser = argparse.ArgumentParser(description="Build platform Go binaries and wheels for BOB WhatsApp MCP.")
    parser.add_argument("--target", action="append", choices=sorted(TARGETS), help="Specific target(s) to build (default: all)")
    parser.add_argument("--out", default=str(ROOT / "dist"), help="Output directory for binaries and wheels")
    parser.add_argument("--sdist", action="store_true", help="Also build source distribution")
    args = parser.parse_args()

    selected = args.target or sorted(TARGETS)
    dist_dir = Path(args.out).resolve()
    dist_dir.mkdir(parents=True, exist_ok=True)

    artifacts: list[Path] = []
    try:
        for name in selected:
            binary, wheel = build_target(name, dist_dir)
            artifacts.extend([binary, wheel])
        if args.sdist:
            subprocess.run(["uv", "build", "--sdist", "--out-dir", str(dist_dir)], cwd=ROOT, check=True)
    finally:
        clean_bin_dir()

    checksums = []
    for path in sorted(dist_dir.rglob("*")):
        if path.is_file() and path.name != "CHECKSUMS.txt" and not path.name.startswith("."):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            checksums.append(f"{digest}  {path.relative_to(dist_dir).as_posix()}")
    (dist_dir / "CHECKSUMS.txt").write_text("\n".join(checksums) + "\n", encoding="utf-8")
    print(json.dumps({"built": [str(p) for p in artifacts], "checksums": str(dist_dir / "CHECKSUMS.txt")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
