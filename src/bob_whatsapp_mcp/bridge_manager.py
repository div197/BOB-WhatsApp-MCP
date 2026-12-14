"""Cross-platform bridge sidecar lifecycle and native OS background service management."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import getpass
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from typing import Any, Iterator
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from bob_whatsapp_mcp.paths import (
    connect_sqlite,
    create_private_secret_file,
    ensure_private_dir,
    ensure_private_file,
    find_bridge_binary,
    is_macos,
    is_windows,
    sqlite_ro_uri,
)
from bob_whatsapp_mcp.secrets_store import detect_secret_backend, load_native_secret


MACOS_LABEL = "com.bob.whatsapp-mcp.bridge"
LINUX_UNIT = "bob-whatsapp-mcp-bridge.service"
WINDOWS_TASK_NAME = "BOB-WhatsApp-MCP-Bridge"


@dataclass
class ManagedBridge:
    api_base_url: str
    port: int
    pid: int | None
    started_by_us: bool
    process: subprocess.Popen[bytes] | None = None
    runtime_file: Path | None = None
    uds_path: str = ""

    def stop(self) -> None:
        if not self.started_by_us or self.process is None:
            return
        if self.process.poll() is None:
            try:
                if is_windows():
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(self.process.pid)],
                        check=False,
                        capture_output=True,
                    )
                else:
                    self.process.terminate()
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
            except OSError:
                try:
                    self.process.terminate()
                    self.process.wait(timeout=3)
                except OSError:
                    pass
        if self.runtime_file is not None and self.runtime_file.is_file():
            try:
                meta = json.loads(self.runtime_file.read_text(encoding="utf-8"))
                if isinstance(meta, dict) and meta.get("pid") in {self.pid, self.process.pid}:
                    self.runtime_file.unlink(missing_ok=True)
            except (OSError, ValueError, TypeError):
                pass


def resolve_uds_socket_path(state_dir: Path) -> str:
    explicit = os.environ.get("BOB_WHATSAPP_BRIDGE_UDS", "").strip()
    if explicit:
        return explicit
    if not is_windows() and os.environ.get("BOB_WHATSAPP_USE_UDS", "0") == "1":
        candidate = str((state_dir / "bridge.sock").expanduser().resolve())
        if len(candidate.encode("utf-8")) <= 95:
            return candidate
    return ""


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def read_runtime_metadata(state_dir: Path) -> dict[str, Any] | None:
    runtime_file = state_dir / "bridge.runtime.json"
    if not runtime_file.is_file():
        return None
    try:
        data = json.loads(runtime_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("api_base_url"):
            return data
    except (OSError, ValueError, TypeError):
        pass
    return None


def compute_store_id(store_dir: Path) -> str:
    """Compute the canonical 16-hex-char fingerprint shared with Go bridge store_id."""
    normalized = store_dir.expanduser().resolve().as_posix()
    if is_windows():
        normalized = normalized.lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def load_bridge_secret_token(state_dir: Path) -> str:
    """Resolve the active bridge bearer token for state_dir from env, file, or OS secret store."""
    for env_key in ("BOB_WHATSAPP_BRIDGE_TOKEN", "WHATSAPP_BRIDGE_TOKEN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    token_file = state_dir / "bridge.token"
    if token_file.is_file():
        try:
            val = token_file.read_text(encoding="utf-8").strip()
            if val:
                return val
        except OSError:
            pass
    if detect_secret_backend() != "private_file":
        try:
            val = load_native_secret(state_dir, "bridge.token")
            if val:
                return val
        except Exception:
            pass
    return ""


def probe_bridge_status(api_base_url: str, timeout: float = 1.5) -> dict[str, Any] | None:
    url = f"{api_base_url.rstrip('/')}/status"
    try:
        with urlopen(url, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
            if isinstance(payload, dict) and payload.get("success") is not None:
                return payload
    except (OSError, URLError, ValueError, json.JSONDecodeError):
        return None
    return None


def probe_bridge_identity(api_base_url: str, state_dir: Path, timeout: float = 1.5) -> dict[str, Any] | None:
    """Verify via bearer-protected /api/bridge-identity that a bridge belongs to this state_dir."""
    token = load_bridge_secret_token(state_dir)
    if not token:
        return None
    url = f"{api_base_url.rstrip('/')}/bridge-identity"
    req = Request(url, headers={"X-BOB-Bridge-Token": token}, method="GET")
    try:
        with urlopen(req, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
            if isinstance(payload, dict) and payload.get("success") is True:
                return payload
    except (HTTPError, OSError, URLError, ValueError, json.JSONDecodeError):
        return None
    return None


def bridge_matches_state(
    api_base_url: str,
    state_dir: Path,
    status_payload: dict[str, Any] | None = None,
    *,
    from_runtime_file: bool = False,
    explicit_override: bool = False,
) -> bool:
    """Confirm a candidate loopback bridge actually serves this state_dir rather than another daemon."""
    if not isinstance(status_payload, dict) or status_payload.get("success") is None:
        return False

    expected_store = compute_store_id(state_dir / "bridge" / "store")
    reported_bridge = str(status_payload.get("bridge", "")).strip()
    reported_store = str(status_payload.get("store_id", "")).strip()

    if reported_bridge and reported_bridge != "bob-whatsapp-mcp":
        return False
    if reported_store:
        return reported_store == expected_store

    if from_runtime_file:
        metadata = read_runtime_metadata(state_dir) or {}
        meta_store = str(metadata.get("store_id", "")).strip()
        if meta_store and meta_store != expected_store:
            return False
        return True

    identity = probe_bridge_identity(api_base_url, state_dir)
    if identity is not None:
        id_bridge = str(identity.get("bridge", "")).strip()
        id_store = str(identity.get("store_id", "")).strip()
        if id_bridge == "bob-whatsapp-mcp" and id_store == expected_store:
            return True
        return False

    if explicit_override:
        return True

    return False


def is_local_port_in_use(port: int) -> bool:
    """Return True if TCP loopback port already has an active listener."""
    if port <= 0 or port > 65535:
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        pass
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            try:
                sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
            except OSError:
                pass
        sock.bind(("127.0.0.1", port))
        return False
    except OSError:
        return True
    finally:
        sock.close()


def resolve_preferred_listen_port(
    state_dir: Path,
    requested_port: int | None = None,
    *,
    preferred_default: int = 8080,
    fallback_start: int = 18080,
) -> tuple[int, bool]:
    """Use requested_port, or preferred_default when free/owned by this state_dir, else next free port."""
    if requested_port is not None:
        return int(requested_port), False

    env_raw = os.environ.get("BOB_WHATSAPP_PORT", "").strip()
    candidate = int(env_raw) if env_raw else preferred_default
    if candidate <= 0:
        return candidate, False

    candidate_url = f"http://127.0.0.1:{candidate}/api"
    live = probe_bridge_status(candidate_url, timeout=0.6)
    if live is not None and bridge_matches_state(candidate_url, state_dir, live, from_runtime_file=False):
        return candidate, False

    if not is_local_port_in_use(candidate):
        return candidate, False

    for port in range(fallback_start, fallback_start + 40):
        if not is_local_port_in_use(port):
            return port, True
    return 0, True


def is_session_paired(state_dir: Path) -> bool:
    session_db = state_dir / "bridge" / "store" / "whatsapp.db"
    if not session_db.is_file():
        return False
    try:
        with connect_sqlite(sqlite_ro_uri(session_db), uri=True, timeout=2) as conn:
            conn.execute("PRAGMA busy_timeout = 2000")
            has_device_table = (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='whatsmeow_device'"
                ).fetchone()
                is not None
            )
            if not has_device_table:
                return True
            row = conn.execute(
                "SELECT 1 FROM whatsmeow_device WHERE jid IS NOT NULL AND TRIM(jid) <> '' LIMIT 1"
            ).fetchone()
            return row is not None
    except sqlite3.Error:
        return True


@contextmanager
def _interprocess_lock(lock_path: Path) -> Iterator[None]:
    """Serialize sidecar attach/spawn across concurrent MCP clients on macOS, Linux, and Windows."""
    ensure_private_dir(lock_path.parent)
    handle = open(lock_path, "a+", encoding="utf-8")
    try:
        if is_windows():
            import msvcrt

            deadline = time.monotonic() + 10.0
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if is_windows():
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


def _linux_linger_enabled() -> bool | None:
    if is_windows() or is_macos():
        return None
    user = os.environ.get("USER") or getpass.getuser()
    if (Path("/var/lib/systemd/linger") / user).is_file():
        return True
    if shutil.which("loginctl"):
        res = subprocess.run(
            ["loginctl", "show-user", user, "-p", "Linger", "--value"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        val = res.stdout.strip().lower()
        if val in {"yes", "no"}:
            return val == "yes"
    return False


def ensure_bridge_running(
    state_dir: Path,
    *,
    configured_url: str,
    preferred_port: int = 0,
    proxy_url: str = "",
    auto_start: bool = True,
    wait_seconds: float = 15.0,
) -> ManagedBridge | None:
    """Attach to an existing bridge or spawn a managed loopback sidecar if already paired."""
    with _interprocess_lock(state_dir / "bridge.launch.lock"):
        metadata = read_runtime_metadata(state_dir)
        if metadata:
            live_url = str(metadata["api_base_url"]).rstrip("/")
            live_status = probe_bridge_status(live_url)
            if bridge_matches_state(live_url, state_dir, live_status, from_runtime_file=True):
                meta_pid = _safe_int(metadata.get("pid"), 0)
                return ManagedBridge(
                    api_base_url=live_url,
                    port=_safe_int(metadata.get("port"), 0),
                    pid=meta_pid if meta_pid > 0 else None,
                    started_by_us=False,
                    uds_path=str(metadata.get("uds_path", "")).strip(),
                )

        env_urls = {
            os.environ.get("BOB_WHATSAPP_API_BASE_URL", "").strip().rstrip("/"),
            os.environ.get("WHATSAPP_API_BASE_URL", "").strip().rstrip("/"),
        }
        env_urls.discard("")
        explicit_override = bool(configured_url) and configured_url.rstrip("/") in env_urls
        if configured_url:
            configured_status = probe_bridge_status(configured_url)
            if bridge_matches_state(
                configured_url,
                state_dir,
                configured_status,
                from_runtime_file=False,
                explicit_override=explicit_override,
            ):
                return ManagedBridge(
                    api_base_url=configured_url.rstrip("/"),
                    port=0,
                    pid=None,
                    started_by_us=False,
                )

        if not auto_start or not is_session_paired(state_dir):
            return None

        bridge_bin = find_bridge_binary(state_dir)
        if bridge_bin is None:
            return None
        if bridge_bin.parent.name == "bin" or (not is_windows() and not os.access(bridge_bin, os.X_OK)):
            bridge_bin = _ensure_installed_bridge_binary(state_dir)

        store_dir = ensure_private_dir(state_dir / "bridge" / "store")
        log_dir = ensure_private_dir(state_dir / "logs")
        runtime_file = state_dir / "bridge.runtime.json"
        token_file = state_dir / "bridge.token"
        resolved_port = int(preferred_port or 0)
        if resolved_port > 0 and is_local_port_in_use(resolved_port):
            resolved_port, _ = resolve_preferred_listen_port(state_dir, None)

        cmd = [
            str(bridge_bin),
            "--store-dir",
            str(store_dir),
            "--port",
            str(resolved_port),
            "--runtime-file",
            str(runtime_file),
            "--token-file",
            str(token_file),
        ]
        uds_socket = resolve_uds_socket_path(state_dir)
        if uds_socket:
            cmd.extend(["--uds", uds_socket])
        if proxy_url.strip():
            cmd.extend(["--proxy", proxy_url.strip()])

        stdout_path = log_dir / "bridge.sidecar.stdout.log"
        stderr_path = log_dir / "bridge.sidecar.stderr.log"
        stdout_stream = open(stdout_path, "ab")
        stderr_stream = open(stderr_path, "ab")
        ensure_private_file(stdout_path)
        ensure_private_file(stderr_path)

        sidecar_env = {
            **os.environ,
            "BOB_WHATSAPP_HOME": str(state_dir),
            "BOB_WHATSAPP_STORE_DIR": str(store_dir),
            "BOB_WHATSAPP_BRIDGE_TOKEN_FILE": str(token_file),
        }
        if (
            not token_file.is_file()
            and not sidecar_env.get("BOB_WHATSAPP_BRIDGE_TOKEN", "").strip()
            and detect_secret_backend() != "private_file"
        ):
            try:
                native_token = load_native_secret(state_dir, "bridge.token")
                if native_token:
                    sidecar_env["BOB_WHATSAPP_BRIDGE_TOKEN"] = native_token
            except Exception:
                pass

        popen_kwargs: dict[str, Any] = {
            "cwd": str(store_dir.parent),
            "stdin": subprocess.DEVNULL,
            "stdout": stdout_stream,
            "stderr": stderr_stream,
            "env": sidecar_env,
        }
        if is_windows():
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        runtime_file.unlink(missing_ok=True)
        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        finally:
            stdout_stream.close()
            stderr_stream.close()

        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return None
            meta = read_runtime_metadata(state_dir)
            if meta:
                meta_pid = _safe_int(meta.get("pid"), -1)
                if meta_pid == proc.pid or (meta_pid > 0 and proc.poll() is None):
                    live_url = str(meta["api_base_url"]).rstrip("/")
                    if probe_bridge_status(live_url, timeout=1.0) is not None:
                        return ManagedBridge(
                            api_base_url=live_url,
                            port=_safe_int(meta.get("port"), 0),
                            pid=meta_pid,
                            started_by_us=True,
                            process=proc,
                            runtime_file=runtime_file,
                            uds_path=str(meta.get("uds_path", "")).strip(),
                        )
            time.sleep(0.25)

        ManagedBridge(api_base_url="", port=0, pid=proc.pid, started_by_us=True, process=proc, runtime_file=runtime_file).stop()
        return None


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_installed_bridge_binary(state_dir: Path) -> Path:
    found = find_bridge_binary(state_dir)
    if found is None:
        raise FileNotFoundError(
            "Could not locate bob-whatsapp-bridge binary. Install prebuilt package wheels or build bridge/ with `go build`."
        )
    target = ensure_private_dir(state_dir / "bridge") / found.name
    needs_copy = found.resolve() != target.resolve()
    if needs_copy and target.is_file():
        try:
            if target.stat().st_size == found.stat().st_size and _file_sha256(target) == _file_sha256(found):
                needs_copy = False
        except OSError:
            needs_copy = True
    if needs_copy:
        try:
            shutil.copy2(found, target)
        except PermissionError as exc:
            raise RuntimeError(
                f"Cannot overwrite running bridge binary at {target}; stop the active bridge/service and retry."
            ) from exc
    if not is_windows():
        if not os.access(target, os.X_OK):
            target.chmod(0o700)
        if needs_copy and is_macos() and shutil.which("codesign"):
            subprocess.run(["codesign", "--force", "--sign", "-", str(target)], check=False, capture_output=True)
    return target


def _ensure_installed_bridge_binary(state_dir: Path) -> Path:
    return ensure_installed_bridge_binary(state_dir)


def install_service(state_dir: Path, *, port: int | None = 8080, proxy_url: str = "") -> dict[str, Any]:
    """Install and start a native OS background service for the WhatsApp bridge."""
    if not is_session_paired(state_dir):
        raise RuntimeError("WhatsApp session is not paired yet. Run `bob-whatsapp pair` in a terminal first.")

    resolved_port, port_auto_selected = resolve_preferred_listen_port(state_dir, port)
    bridge_bin = _ensure_installed_bridge_binary(state_dir)
    store_dir = ensure_private_dir(state_dir / "bridge" / "store")
    log_dir = ensure_private_dir(state_dir / "logs")
    runtime_file = state_dir / "bridge.runtime.json"
    token_file = state_dir / "bridge.token"
    if not token_file.is_file():
        sealed_token = load_bridge_secret_token(state_dir)
        if not sealed_token:
            raise FileNotFoundError(f"Missing {token_file}. Run `bob-whatsapp init` first.")
        create_private_secret_file(token_file, sealed_token + "\n")

    args = [
        str(bridge_bin),
        "--store-dir",
        str(store_dir),
        "--port",
        str(resolved_port),
        "--runtime-file",
        str(runtime_file),
        "--token-file",
        str(token_file),
    ]
    uds_socket = resolve_uds_socket_path(state_dir)
    if uds_socket:
        args.extend(["--uds", uds_socket])
    if proxy_url.strip():
        args.extend(["--proxy", proxy_url.strip()])

    if is_macos():
        launch_agents = Path.home() / "Library" / "LaunchAgents"
        launch_agents.mkdir(parents=True, exist_ok=True)
        plist_path = launch_agents / f"{MACOS_LABEL}.plist"
        uid = os.getuid()
        bootout = subprocess.run(["launchctl", "bootout", f"gui/{uid}/{MACOS_LABEL}"], check=False, capture_output=True)
        if bootout.returncode == 0:
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                probe = subprocess.run(["launchctl", "print", f"gui/{uid}/{MACOS_LABEL}"], check=False, capture_output=True)
                if probe.returncode != 0:
                    break
                time.sleep(0.1)
        plist_payload = {
            "Label": MACOS_LABEL,
            "ProgramArguments": args,
            "WorkingDirectory": str(bridge_bin.parent),
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "StandardOutPath": str(log_dir / "bridge.stdout.log"),
            "StandardErrorPath": str(log_dir / "bridge.stderr.log"),
            "EnvironmentVariables": {
                "BOB_WHATSAPP_HOME": str(state_dir),
                "BOB_WHATSAPP_BRIDGE_TOKEN_FILE": str(token_file),
            },
        }
        plist_path.write_bytes(plistlib.dumps(plist_payload))
        ensure_private_file(plist_path)
        subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)], check=True)
        return {"platform": "macos", "service": MACOS_LABEL, "path": str(plist_path), "installed": True, "port": resolved_port, "port_auto_selected": port_auto_selected}

    if is_windows():
        cmd_script = ensure_private_dir(state_dir / "bridge") / "start-bridge-service.cmd"
        quoted = subprocess.list2cmdline(args)
        cmd_script.write_text(
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            f'set "BOB_WHATSAPP_HOME={state_dir}"\r\n'
            f'set "BOB_WHATSAPP_BRIDGE_TOKEN_FILE={token_file}"\r\n'
            f'cd /d "{bridge_bin.parent}"\r\n'
            f'{quoted} >> "{log_dir / "bridge.stdout.log"}" 2>> "{log_dir / "bridge.stderr.log"}"\r\n',
            encoding="utf-8",
        )
        ps_bin = shutil.which("powershell") or shutil.which("pwsh")
        ps_registered = False
        if ps_bin:
            escaped_cmd = str(cmd_script).replace("'", "''")
            ps_script = (
                f"$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c \"{escaped_cmd}\"'; "
                "$trigger = New-ScheduledTaskTrigger -AtLogOn; "
                "$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
                "-ExecutionTimeLimit (New-TimeSpan -Days 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1); "
                f"Register-ScheduledTask -TaskName '{WINDOWS_TASK_NAME}' -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null; "
                f"Start-ScheduledTask -TaskName '{WINDOWS_TASK_NAME}'"
            )
            ps_res = subprocess.run(
                [ps_bin, "-NoProfile", "-Command", ps_script],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            ps_registered = ps_res.returncode == 0
        if not ps_registered:
            subprocess.run(
                [
                    "schtasks",
                    "/Create",
                    "/TN",
                    WINDOWS_TASK_NAME,
                    "/TR",
                    f'cmd.exe /c "{cmd_script}"',
                    "/SC",
                    "ONLOGON",
                    "/RL",
                    "LIMITED",
                    "/F",
                ],
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            subprocess.run(["schtasks", "/Run", "/TN", WINDOWS_TASK_NAME], check=False, capture_output=True)
        return {"platform": "windows", "service": WINDOWS_TASK_NAME, "path": str(cmd_script), "installed": True, "battery_safe": ps_registered, "port": resolved_port, "port_auto_selected": port_auto_selected}

    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit_path = unit_dir / LINUX_UNIT
    exec_start = " ".join(shlex.quote(item) for item in args)
    unit_path.write_text(
        "[Unit]\n"
        "Description=BOB WhatsApp MCP Bridge\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        f"WorkingDirectory={bridge_bin.parent}\n"
        f'Environment="BOB_WHATSAPP_HOME={state_dir}"\n'
        f'Environment="BOB_WHATSAPP_BRIDGE_TOKEN_FILE={token_file}"\n'
        f"ExecStart={exec_start}\n"
        "Restart=on-failure\n"
        "RestartSec=5\n\n"
        "[Install]\n"
        "WantedBy=default.target\n",
        encoding="utf-8",
    )
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", LINUX_UNIT], check=True)
    linger = _linux_linger_enabled()
    user = os.environ.get("USER") or getpass.getuser()
    res: dict[str, Any] = {"platform": "linux", "service": LINUX_UNIT, "path": str(unit_path), "installed": True, "linger_enabled": linger, "port": resolved_port, "port_auto_selected": port_auto_selected}
    if not linger:
        res["hint"] = f"Run `sudo loginctl enable-linger {user}` to keep the bridge running across SSH logouts."
    return res


def uninstall_service(state_dir: Path) -> dict[str, Any]:
    if is_macos():
        plist_path = Path.home() / "Library" / "LaunchAgents" / f"{MACOS_LABEL}.plist"
        uid = os.getuid()
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{MACOS_LABEL}"], check=False, capture_output=True)
        if plist_path.exists():
            plist_path.unlink()
        return {"platform": "macos", "service": MACOS_LABEL, "uninstalled": True}

    if is_windows():
        subprocess.run(["schtasks", "/End", "/TN", WINDOWS_TASK_NAME], check=False, capture_output=True)
        subprocess.run(["schtasks", "/Delete", "/TN", WINDOWS_TASK_NAME, "/F"], check=False, capture_output=True)
        cmd_script = state_dir / "bridge" / "start-bridge-service.cmd"
        if cmd_script.exists():
            cmd_script.unlink()
        return {"platform": "windows", "service": WINDOWS_TASK_NAME, "uninstalled": True}

    unit_path = Path.home() / ".config" / "systemd" / "user" / LINUX_UNIT
    if shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "disable", "--now", LINUX_UNIT], check=False, capture_output=True)
        if unit_path.exists():
            unit_path.unlink()
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False, capture_output=True)
    return {"platform": "linux", "service": LINUX_UNIT, "uninstalled": True}


def service_status(state_dir: Path) -> dict[str, Any]:
    metadata = read_runtime_metadata(state_dir)
    live = probe_bridge_status(str(metadata["api_base_url"])) if metadata and metadata.get("api_base_url") else None
    if live is not None and not bridge_matches_state(str(metadata["api_base_url"]), state_dir, live, from_runtime_file=True):
        live = None
    result: dict[str, Any] = {
        "platform": sys.platform,
        "paired": is_session_paired(state_dir),
        "runtime_metadata": metadata,
        "bridge_live": live is not None,
        "bridge_status": live,
    }
    if is_macos():
        plist_path = Path.home() / "Library" / "LaunchAgents" / f"{MACOS_LABEL}.plist"
        result["service_installed"] = plist_path.is_file()
        result["service_name"] = MACOS_LABEL
    elif is_windows():
        probe = subprocess.run(
            ["schtasks", "/Query", "/TN", WINDOWS_TASK_NAME],
            check=False,
            capture_output=True,
        )
        result["service_installed"] = probe.returncode == 0
        result["service_name"] = WINDOWS_TASK_NAME
    else:
        unit_path = Path.home() / ".config" / "systemd" / "user" / LINUX_UNIT
        result["service_installed"] = unit_path.is_file()
        result["service_name"] = LINUX_UNIT
        result["linger_enabled"] = _linux_linger_enabled()
    return result
