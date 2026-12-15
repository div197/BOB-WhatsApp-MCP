"""Cross-platform secret storage (DPAPI / Keychain / Secret Service / private files)."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from typing import Any

from bob_whatsapp_mcp.paths import (
    create_private_secret_file,
    ensure_private_dir,
    ensure_private_file,
    is_macos,
    is_windows,
)


SERVICE_NAME = "bob-whatsapp-mcp"
SUPPORTED_SECRET_NAMES = ("bridge.token", "audit.key", "http.bearer")


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _dpapi_protect(plaintext: bytes) -> bytes:
    if not is_windows():
        raise RuntimeError("Windows DPAPI is only available on win32 hosts")
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    buf = (ctypes.c_ubyte * len(plaintext)).from_buffer_copy(plaintext)
    in_blob = _DATA_BLOB(len(plaintext), buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(in_blob), "BOB WhatsApp MCP Secret", None, None, None, 0x01, ctypes.byref(out_blob)):
        raise OSError("Win32 CryptProtectData failed")
    try:
        return bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(ciphertext: bytes) -> bytes:
    if not is_windows():
        raise RuntimeError("Windows DPAPI is only available on win32 hosts")
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    buf = (ctypes.c_ubyte * len(ciphertext)).from_buffer_copy(ciphertext)
    in_blob = _DATA_BLOB(len(ciphertext), buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)):
        raise OSError("Win32 CryptUnprotectData failed")
    try:
        return bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _linux_dbus_address() -> str:
    explicit = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "").strip()
    if explicit:
        return explicit
    if is_windows() or is_macos():
        return ""
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if not runtime_dir and hasattr(os, "getuid"):
        runtime_dir = f"/run/user/{os.getuid()}"
    if not runtime_dir:
        return ""
    bus_path = Path(runtime_dir) / "bus"
    try:
        if stat.S_ISSOCK(bus_path.stat().st_mode):
            return f"unix:path={bus_path}"
    except OSError:
        return ""
    return ""


def _secret_tool_env() -> dict[str, str]:
    env = dict(os.environ)
    dbus_addr = _linux_dbus_address()
    if dbus_addr:
        env["DBUS_SESSION_BUS_ADDRESS"] = dbus_addr
    return env


def detect_secret_backend() -> str:
    """Return the active native OS secret backend, or private_file for headless hosts."""
    forced = os.environ.get("BOB_WHATSAPP_SECRET_BACKEND", "").strip().lower()
    if forced:
        return forced
    if is_windows():
        return "windows_dpapi"
    if is_macos() and shutil.which("security"):
        return "macos_keychain"
    if shutil.which("secret-tool") and _linux_dbus_address():
        return "linux_secret_service"
    return "private_file"


def _account_key(state_dir: Path, name: str) -> str:
    return f"{state_dir.resolve()}::{name}"


def _dpapi_path(state_dir: Path, name: str) -> Path:
    return state_dir / ".sealed" / f"{name}.dpapi"


def store_native_secret(state_dir: Path, name: str, value: str, *, backend: str | None = None) -> str:
    """Persist one named secret into the native OS store when available."""
    selected = backend or detect_secret_backend()
    if not value:
        raise ValueError("secret value must be non-empty")

    if selected == "windows_dpapi" and is_windows():
        target = _dpapi_path(state_dir, name)
        ensure_private_dir(target.parent)
        target.write_bytes(_dpapi_protect(value.encode("utf-8")))
        return selected

    if selected == "macos_keychain" and is_macos() and shutil.which("security"):
        encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
        subprocess.run(
            [
                "security",
                "add-generic-password",
                "-U",
                "-s",
                SERVICE_NAME,
                "-a",
                _account_key(state_dir, name),
                "-w",
                encoded,
            ],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        return selected

    if selected == "linux_secret_service" and shutil.which("secret-tool"):
        subprocess.run(
            [
                "secret-tool",
                "store",
                "--label",
                f"BOB WhatsApp MCP ({name})",
                "service",
                SERVICE_NAME,
                "account",
                _account_key(state_dir, name),
            ],
            input=value,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            env=_secret_tool_env(),
        )
        return selected

    target = state_dir / name
    ensure_private_dir(state_dir)
    if target.exists():
        target.write_text(value + "\n", encoding="utf-8")
        ensure_private_file(target)
    else:
        create_private_secret_file(target, value + "\n")
    return "private_file"


def load_native_secret(state_dir: Path, name: str, *, backend: str | None = None) -> str:
    """Attempt to read a secret from a native OS store or fallback private file."""
    selected = backend or detect_secret_backend()

    if selected == "windows_dpapi" and is_windows():
        dpapi_file = _dpapi_path(state_dir, name)
        if dpapi_file.is_file():
            try:
                return _dpapi_unprotect(dpapi_file.read_bytes()).decode("utf-8").strip()
            except (OSError, UnicodeDecodeError):
                pass

    if selected == "macos_keychain" and is_macos() and shutil.which("security"):
        probe = subprocess.run(
            [
                "security",
                "find-generic-password",
                "-s",
                SERVICE_NAME,
                "-a",
                _account_key(state_dir, name),
                "-w",
            ],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if probe.returncode == 0 and probe.stdout.strip():
            raw = probe.stdout.strip()
            try:
                return base64.b64decode(raw.encode("ascii"), validate=True).decode("utf-8").strip()
            except Exception:
                return raw

    if selected == "linux_secret_service" and shutil.which("secret-tool"):
        probe = subprocess.run(
            [
                "secret-tool",
                "lookup",
                "service",
                SERVICE_NAME,
                "account",
                _account_key(state_dir, name),
            ],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            env=_secret_tool_env(),
        )
        if probe.returncode == 0 and probe.stdout.strip():
            return probe.stdout.strip()

    plaintext_file = state_dir / name
    if plaintext_file.is_file():
        return plaintext_file.read_text(encoding="utf-8").strip()
    return ""


def seal_state_secrets(state_dir: Path, *, purge_plaintext: bool = False) -> dict[str, Any]:
    """Seal existing plaintext secret files into the active OS secret store."""
    backend = detect_secret_backend()
    sealed: dict[str, str] = {}
    purged: list[str] = []
    for name in ("bridge.token", "audit.key"):
        path = state_dir / name
        if not path.is_file():
            continue
        value = path.read_text(encoding="utf-8").strip()
        if not value:
            continue
        used = store_native_secret(state_dir, name, value, backend=backend)
        sealed[name] = used
        if purge_plaintext and used != "private_file":
            path.unlink()
            purged.append(name)
    return {
        "backend": backend,
        "sealed": sealed,
        "purged_plaintext": purged,
    }


def _native_secret_exists(state_dir: Path, name: str, backend: str) -> bool:
    if backend == "windows_dpapi" and is_windows():
        return _dpapi_path(state_dir, name).is_file()
    if backend == "macos_keychain" and is_macos() and shutil.which("security"):
        probe = subprocess.run(
            ["security", "find-generic-password", "-s", SERVICE_NAME, "-a", _account_key(state_dir, name)],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return probe.returncode == 0
    if backend == "linux_secret_service" and shutil.which("secret-tool") and _linux_dbus_address():
        probe = subprocess.run(
            ["secret-tool", "lookup", "service", SERVICE_NAME, "account", _account_key(state_dir, name)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            env=_secret_tool_env(),
        )
        return probe.returncode == 0 and bool(probe.stdout.strip())
    return False


def secrets_status(state_dir: Path) -> dict[str, Any]:
    """Summarize non-sensitive secret storage posture without revealing any key material."""
    backend = detect_secret_backend()
    files: dict[str, dict[str, bool]] = {}
    for name in ("bridge.token", "audit.key"):
        plaintext_exists = (state_dir / name).is_file()
        sealed_exists = _native_secret_exists(state_dir, name, backend)
        files[name] = {
            "plaintext_present": plaintext_exists,
            "native_sealed": sealed_exists,
            "dpapi_blob_present": _dpapi_path(state_dir, name).is_file() if is_windows() else False,
        }
    return {
        "state_dir": str(state_dir),
        "backend": backend,
        "secrets": files,
    }
