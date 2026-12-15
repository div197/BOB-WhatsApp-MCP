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
import tarfile
import tempfile
import zipfile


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


def verify_wheel(wheel_path: Path, expected_bin_name: str, expected_tag: str) -> None:
    """Validate that a built wheel bundles its platform bridge binary and PEP 425 tag."""
    with zipfile.ZipFile(wheel_path) as zf:
        names = zf.namelist()
        expected_member = f"bob_whatsapp_mcp/bin/{expected_bin_name}"
        if expected_member not in names:
            raise RuntimeError(f"{wheel_path.name} missing bridge binary {expected_member}")
        if zf.getinfo(expected_member).file_size < 1_000_000:
            raise RuntimeError(f"{wheel_path.name} binary {expected_member} looks unexpectedly small")
        wheel_meta_names = [n for n in names if n.endswith(".dist-info/WHEEL")]
        if not wheel_meta_names:
            raise RuntimeError(f"{wheel_path.name} missing dist-info/WHEEL metadata")
        wheel_meta = zf.read(wheel_meta_names[0]).decode("utf-8", errors="replace")
        for sub_tag in expected_tag.split("."):
            if f"Tag: py3-none-{sub_tag}" not in wheel_meta:
                raise RuntimeError(f"{wheel_path.name} missing expected PEP 425 tag {sub_tag}")


def verify_sdist(sdist_path: Path) -> None:
    """Validate that source distributions do not accidentally embed compiled bridge binaries."""
    with tarfile.open(sdist_path, "r:gz") as tf:
        for member in tf.getmembers():
            name = member.name.replace("\\", "/")
            if "/src/bob_whatsapp_mcp/bin/" in name and not name.endswith("/.gitkeep"):
                raise RuntimeError(f"{sdist_path.name} unexpectedly contains binary asset {member.name}")


def verify_checksums(dist_dir: Path) -> None:
    """Verify every SHA-256 entry in CHECKSUMS.txt matches its artifact on disk."""
    checksum_file = dist_dir / "CHECKSUMS.txt"
    if not checksum_file.is_file():
        raise RuntimeError(f"Missing {checksum_file}")
    for line in checksum_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        expected_hash, rel_path = line.split("  ", 1)
        artifact = dist_dir / rel_path
        if not artifact.is_file():
            raise RuntimeError(f"Checksum artifact missing: {artifact}")
        actual_hash = hashlib.sha256(artifact.read_bytes()).hexdigest()
        if actual_hash != expected_hash:
            raise RuntimeError(f"Checksum mismatch for {rel_path}")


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
        ["go", "build", "-trimpath", "-buildvcs=false", "-ldflags=-s -w", "-o", str(out_bin), "."],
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
    parser.add_argument("--verify", action="store_true", help="Verify bundled binary, PEP 425 tags, and SHA-256 checksums")
    args = parser.parse_args()

    selected = args.target or sorted(TARGETS)
    dist_dir = Path(args.out).resolve()
    dist_dir.mkdir(parents=True, exist_ok=True)

    artifacts: list[Path] = []
    built_wheels: list[tuple[str, Path]] = []
    built_sdists: list[Path] = []
    preserved_dir = tempfile.TemporaryDirectory()
    preserved_bins: list[tuple[str, Path]] = []
    if BIN_DIR.is_dir():
        for item in BIN_DIR.iterdir():
            if item.is_file() and item.name != ".gitkeep":
                backup = Path(preserved_dir.name) / item.name
                shutil.copy2(item, backup)
                preserved_bins.append((item.name, backup))
    try:
        for name in selected:
            binary, wheel = build_target(name, dist_dir)
            artifacts.extend([binary, wheel])
            built_wheels.append((name, wheel))
        clean_bin_dir()
        if args.sdist:
            subprocess.run(["uv", "build", "--sdist", "--out-dir", str(dist_dir)], cwd=ROOT, check=True)
            built_sdists = sorted(dist_dir.glob("*.tar.gz"))
            artifacts.extend(built_sdists)
    finally:
        clean_bin_dir()
        for orig_name, backup in preserved_bins:
            dest = BIN_DIR / orig_name
            shutil.copy2(backup, dest)
            if not orig_name.endswith(".exe"):
                dest.chmod(0o755)
        preserved_dir.cleanup()

    checksums = []
    for path in sorted(dist_dir.rglob("*")):
        if path.is_file() and path.name != "CHECKSUMS.txt" and not path.name.startswith("."):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            checksums.append(f"{digest}  {path.relative_to(dist_dir).as_posix()}")
    (dist_dir / "CHECKSUMS.txt").write_text("\n".join(checksums) + "\n", encoding="utf-8")

    if args.verify:
        for name, wheel in built_wheels:
            goos, _, wheel_tag = TARGETS[name]
            expected_bin = "bob-whatsapp-bridge.exe" if goos == "windows" else "bob-whatsapp-bridge"
            verify_wheel(wheel, expected_bin, wheel_tag)
        for sdist_path in built_sdists:
            verify_sdist(sdist_path)
        verify_checksums(dist_dir)

    print(json.dumps({"built": [str(p) for p in artifacts], "verified": args.verify, "checksums": str(dist_dir / "CHECKSUMS.txt")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
