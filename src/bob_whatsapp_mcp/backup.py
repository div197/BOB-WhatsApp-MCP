"""Cross-platform encrypted backup and verified restore for BOB WhatsApp MCP."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import secrets
import shutil
import sqlite3
import struct
import subprocess
import tarfile
import tempfile
import time
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from bob_whatsapp_mcp.bridge_manager import bridge_matches_state, probe_bridge_status, read_runtime_metadata
from bob_whatsapp_mcp.paths import (
    connect_sqlite,
    default_recovery_dir,
    default_state_dir,
    ensure_private_dir,
    ensure_private_file,
    resolve_system_binary,
    sqlite_connection,
    sqlite_ro_uri,
)
from bob_whatsapp_mcp.secrets_store import detect_secret_backend, load_native_secret


CONFIRMATION = "RESTORE_VERIFIED_RUNTIME_BACKUP"
MAGIC = b"BOBWA1\x00\x01"
SALT_LEN = 16
NONCE_LEN = 12
PBKDF2_ITERATIONS = 310_000


def sqlite_snapshot(source: Path, target: Path) -> None:
    with (
        sqlite_connection(
            sqlite_ro_uri(source),
            uri=True,
            timeout=10,
            pragmas=("PRAGMA busy_timeout = 10000",),
        ) as src,
        sqlite_connection(target) as dst,
    ):
        src.backup(dst)


def _derive_key(passphrase: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=PBKDF2_ITERATIONS,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def encrypt_archive_aes(tar_path: Path, output_path: Path, passphrase: str) -> None:
    if len(passphrase) < 8:
        raise ValueError("Backup passphrase must be at least 8 characters long.")
    salt = secrets.token_bytes(SALT_LEN)
    nonce = secrets.token_bytes(NONCE_LEN)
    key = _derive_key(passphrase, salt)
    plaintext = tar_path.read_bytes()
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, MAGIC)
    header = MAGIC + struct.pack(">I", PBKDF2_ITERATIONS) + salt + nonce
    output_path.write_bytes(header + ciphertext)
    ensure_private_file(output_path)


def decrypt_archive_aes(encrypted_path: Path, tar_path: Path, passphrase: str) -> None:
    raw = encrypted_path.read_bytes()
    header_len = len(MAGIC) + 4 + SALT_LEN + NONCE_LEN
    if len(raw) <= header_len or raw[: len(MAGIC)] != MAGIC:
        raise ValueError("Invalid BOB backup archive header")
    pos = len(MAGIC)
    (iterations,) = struct.unpack(">I", raw[pos : pos + 4])
    pos += 4
    salt = raw[pos : pos + SALT_LEN]
    pos += SALT_LEN
    nonce = raw[pos : pos + NONCE_LEN]
    ciphertext = raw[header_len:]
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    key = kdf.derive(passphrase.encode("utf-8"))
    plaintext = AESGCM(key).decrypt(nonce, ciphertext, MAGIC)
    tar_path.write_bytes(plaintext)


def create_backup(
    *,
    state_dir: Path | None = None,
    output: Path | None = None,
    passphrase: str | None = None,
    gpg_recipient: str | None = None,
) -> Path:
    resolved_state = (state_dir or default_state_dir()).expanduser().resolve()
    profile_path = resolved_state / "profile.json"
    profile = json.loads(profile_path.read_text(encoding="utf-8")) if profile_path.exists() else {}

    messages_db = Path(
        os.environ.get("BOB_WHATSAPP_MESSAGES_DB")
        or os.environ.get("WHATSAPP_MESSAGES_DB")
        or profile.get("messages_db", resolved_state / "bridge" / "store" / "messages.db")
    ).expanduser()
    session_db = Path(
        os.environ.get("BOB_WHATSAPP_SESSION_DB")
        or os.environ.get("WHATSAPP_SESSION_DB")
        or (resolved_state / "bridge" / "store" / "whatsapp.db")
    ).expanduser()

    use_gpg = bool(gpg_recipient)
    if not use_gpg and not passphrase:
        raise ValueError("Provide either passphrase (AES-256-GCM) or gpg_recipient.")
    gpg_bin = resolve_system_binary("gpg") if use_gpg else None
    if use_gpg and not gpg_bin:
        raise RuntimeError("gpg binary is not installed; omit --gpg-recipient to use built-in AES-256-GCM encryption.")

    ext = ".tar.gpg" if use_gpg else ".tar.bobenc"
    dest = output or (resolved_state / "backups" / f"runtime-{datetime.now():%Y%m%d-%H%M%S}{ext}")
    dest = dest.expanduser().resolve()
    ensure_private_dir(dest.parent)

    with tempfile.TemporaryDirectory() as directory:
        staging = Path(directory) / "runtime"
        staging.mkdir()
        manifest: dict[str, Any] = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "format": 2,
            "files": [],
        }
        sources = [
            (messages_db, "messages.db", True),
            (session_db, "whatsapp.db", True),
            (resolved_state / "control.db", "control.db", True),
            (resolved_state / "orchestrator.db", "orchestrator.db", True),
            (resolved_state / "profile.json", "profile.json", False),
            (resolved_state / "audit.key", "audit.key", False),
            (resolved_state / "bridge.token", "bridge.token", False),
        ]
        for source, name, is_database in sources:
            target = staging / name
            if source.exists():
                if is_database:
                    sqlite_snapshot(source, target)
                else:
                    shutil.copy2(source, target)
            elif name in {"audit.key", "bridge.token"} and detect_secret_backend() != "private_file":
                try:
                    sealed_val = load_native_secret(resolved_state, name)
                except Exception:
                    sealed_val = ""
                if not sealed_val:
                    continue
                target.write_text(sealed_val + "\n", encoding="utf-8")
            else:
                continue
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            manifest["files"].append({"name": name, "bytes": target.stat().st_size, "sha256": digest})
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        archive = Path(directory) / "runtime.tar"
        with tarfile.open(archive, "w") as bundle:
            bundle.add(staging, arcname="runtime", recursive=True)

        if use_gpg:
            assert gpg_recipient is not None and gpg_bin is not None
            subprocess.run(
                [
                    gpg_bin, "--batch", "--yes", "--trust-model", "always",
                    "--output", str(dest), "--encrypt", "--recipient", gpg_recipient, str(archive),
                ],
                check=True,
            )
        else:
            assert passphrase is not None
            encrypt_archive_aes(archive, dest, passphrase)

    ensure_private_file(dest)
    return dest


def safe_members(bundle: tarfile.TarFile) -> list[tarfile.TarInfo]:
    members = bundle.getmembers()
    for member in members:
        raw_name = member.name
        if not raw_name or "\\" in raw_name or member.issym() or member.islnk():
            raise ValueError(f"unsafe archive member: {raw_name}")
        if not (member.isfile() or member.isdir()):
            raise ValueError(f"unsupported archive entry type: {raw_name}")
        posix_path = PurePosixPath(raw_name)
        win_path = PureWindowsPath(raw_name)
        if (
            posix_path.is_absolute()
            or win_path.is_absolute()
            or bool(win_path.drive)
            or ".." in posix_path.parts
            or ".." in win_path.parts
        ):
            raise ValueError(f"unsafe archive member: {raw_name}")
    return members


def verify_staging(staging: Path) -> dict[str, Any]:
    staging_root = staging.resolve()
    manifest = json.loads((staging_root / "manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        raise ValueError("invalid backup manifest structure")
    for item in manifest["files"]:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ValueError("invalid backup manifest file entry")
        path = (staging_root / item["name"]).resolve()
        if not path.is_relative_to(staging_root):
            raise ValueError(f"manifest path escapes staging directory: {item['name']}")
        if not path.is_file():
            raise ValueError(f"backup file missing: {item['name']}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != item["sha256"] or path.stat().st_size != item["bytes"]:
            raise ValueError(f"backup integrity failure: {item['name']}")
        if path.suffix == ".db":
            with sqlite_connection(sqlite_ro_uri(path), uri=True) as connection:
                result = connection.execute("PRAGMA integrity_check").fetchone()[0]
                if result != "ok":
                    raise ValueError(f"SQLite integrity failure for {item['name']}: {result}")
    return manifest


def decrypt_and_stage(
    archive: Path,
    destination: Path,
    *,
    passphrase: str | None = None,
) -> dict[str, Any]:
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("restore destination must be absent or empty")
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        decrypted = Path(directory) / "runtime.tar"
        with archive.open("rb") as stream:
            raw_head = stream.read(len(MAGIC))
        if raw_head == MAGIC:
            if not passphrase:
                raise ValueError("Passphrase is required to decrypt a .bobenc backup archive.")
            decrypt_archive_aes(archive, decrypted, passphrase)
        else:
            gpg_bin = resolve_system_binary("gpg")
            if not gpg_bin:
                raise RuntimeError("gpg is required to decrypt a GPG backup archive.")
            subprocess.run(
                [gpg_bin, "--batch", "--yes", "--output", str(decrypted), "--decrypt", str(archive)],
                check=True,
                capture_output=True,
            )
        with tarfile.open(decrypted) as bundle:
            members = safe_members(bundle)
            for member in members:
                bundle.extract(member, destination, filter="data")
    staging = destination / "runtime"
    return verify_staging(staging)


def bridge_is_running(state_dir: Path) -> bool:
    meta = read_runtime_metadata(state_dir)
    if meta and meta.get("api_base_url"):
        live_url = str(meta["api_base_url"])
        status = probe_bridge_status(live_url)
        if bridge_matches_state(live_url, state_dir, status, from_runtime_file=True):
            return True
    explicit_status_url = (
        os.environ.get("BOB_WHATSAPP_BRIDGE_STATUS_URL", "").strip()
        or os.environ.get("WHATSAPP_BRIDGE_STATUS_URL", "").strip()
    )
    if explicit_status_url:
        base = explicit_status_url[: -len("/status")] if explicit_status_url.endswith("/status") else explicit_status_url
        return probe_bridge_status(base, timeout=1.0) is not None
    profile_path = state_dir / "profile.json"
    if profile_path.is_file():
        try:
            configured_url = ""
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
            if isinstance(profile, dict):
                configured_url = str(profile.get("bridge_api_base_url", "")).strip()
            if configured_url:
                status = probe_bridge_status(configured_url, timeout=1.0)
                if bridge_matches_state(configured_url, state_dir, status, from_runtime_file=False):
                    return True
        except (OSError, ValueError, TypeError):
            pass
    return False


def _safe_replace(src: Path, dst: Path, retries: int = 6, delay: float = 0.05) -> None:
    """Replace destination with short Windows file-lock/AV sharing backoff."""
    for attempt in range(retries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt + 1 >= retries:
                raise
            time.sleep(delay)


def activate_restore(staging: Path, state_dir: Path, messages_db: Path, session_db: Path) -> Path:
    if bridge_is_running(state_dir):
        raise RuntimeError("bridge is running; stop supervision before activation")
    recovery_root = default_recovery_dir(state_dir)
    recovery = recovery_root / f"pre-restore-{datetime.now():%Y%m%d-%H%M%S}"
    ensure_private_dir(recovery)
    mappings = {
        "messages.db": messages_db,
        "whatsapp.db": session_db,
        "control.db": state_dir / "control.db",
        "orchestrator.db": state_dir / "orchestrator.db",
        "profile.json": state_dir / "profile.json",
        "audit.key": state_dir / "audit.key",
        "bridge.token": state_dir / "bridge.token",
    }
    for name, target in mappings.items():
        source = staging / name
        if not source.exists():
            continue
        ensure_private_dir(target.parent)
        if target.exists():
            saved = recovery / name
            ensure_private_dir(saved.parent)
            shutil.copy2(target, saved)
        if target.suffix == ".db":
            for sidecar_suffix in ("-wal", "-shm"):
                sidecar = Path(f"{target}{sidecar_suffix}")
                if sidecar.exists():
                    shutil.copy2(sidecar, recovery / sidecar.name)
                    sidecar.unlink()
        temporary = target.with_name(f".{target.name}.restore-{os.getpid()}")
        shutil.copy2(source, temporary)
        ensure_private_file(temporary)
        _safe_replace(temporary, target)
    return recovery
