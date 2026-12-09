"""Cross-platform bridge sidecar lifecycle and native OS background service management."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import getpass
import json
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
from typing import Any, Iterator
from urllib.error import URLError
from urllib.request import urlopen

from bob_whatsapp_mcp.paths import (
    ensure_private_dir,
    ensure_private_file,
    find_bridge_binary,
    is_macos,
    is_windows,
    sqlite_connection,
    sqlite_ro_uri,
)
from bob_whatsapp_mcp.secrets_store import detect_secret_backend, load_native_secret


MACOS_LABEL = "com.bob.whatsapp-mcp.bridge"
LINUX_UNIT = "bob-whatsapp-mcp-bridge.service"
WINDOWS_TASK_NAME = "BOB-WhatsApp-MCP-Bridge"


def _windows_descendant_pids(root_pid: int) -> set[int]:
    """Return all descendant PIDs of `root_pid` using Win32 Toolhelp snapshots."""
    if not is_windows() or root_pid <= 0:
        return set()
    import ctypes
    from ctypes import wintypes

    th32cs_snapprocess = 0x00000002
    invalid_handle = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snapshot = kernel32.CreateToolhelp32Snapshot(th32cs_snapprocess, 0)
    if snapshot == invalid_handle:
        return set()
    children_by_parent: dict[int, list[int]] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            while True:
                children_by_parent.setdefault(int(entry.th32ParentProcessID), []).append(int(entry.th32ProcessID))
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snapshot)

    descendants: set[int] = set()
    queue = list(children_by_parent.get(root_pid, []))
    while queue:
        current = queue.pop()
        if current not in descendants:
            descendants.add(current)
            queue.extend(children_by_parent.get(current, []))
    return descendants


def _terminate_windows_pid(pid: int) -> None:
    """Terminate a Windows process handle synchronously so file locks are released."""
    if not is_windows() or pid <= 0:
        return
    import ctypes
    from ctypes import wintypes

    process_terminate = 0x0001
    synchronize = 0x00100000
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(process_terminate | synchronize, False, pid)
    if not handle:
        return
    try:
        kernel32.TerminateProcess(handle, 1)
        kernel32.WaitForSingleObject(handle, 3000)
    finally:
        kernel32.CloseHandle(handle)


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
        if is_windows():
            target_pids = list(_windows_descendant_pids(self.process.pid))
            if self.pid and self.pid != self.process.pid and self.pid not in target_pids:
                target_pids.append(self.pid)
            for child_pid in target_pids:
                _terminate_windows_pid(child_pid)
        if self.process.poll() is None:
            try:
                self.process.terminate()
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
            except OSError:
                pass
        if self.runtime_file is not None and self.runtime_file.is_file():
            try:
                meta = json.loads(self.runtime_file.read_text(encoding="utf-8"))
                if isinstance(meta, dict) and meta.get("pid") == self.pid:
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


def is_session_paired(state_dir: Path) -> bool:
    session_db = state_dir / "bridge" / "store" / "whatsapp.db"
    if not session_db.is_file():
        return False
    try:
        with sqlite_connection(
            sqlite_ro_uri(session_db),
            uri=True,
            timeout=2,
            pragmas=("PRAGMA busy_timeout = 2000",),
        ) as conn:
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
        res = subprocess.run(["loginctl", "show-user", user, "-p", "Linger", "--value"], check=False, capture_output=True, text=True)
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
            if probe_bridge_status(live_url) is not None:
                return ManagedBridge(
                    api_base_url=live_url,
                    port=int(metadata.get("port", 0)),
                    pid=int(metadata["pid"]) if metadata.get("pid") else None,
                    started_by_us=False,
                    uds_path=str(metadata.get("uds_path", "")).strip(),
                )

        if configured_url and probe_bridge_status(configured_url) is not None:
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
        if not is_windows() and (not os.access(bridge_bin, os.X_OK) or (is_macos() and bridge_bin.parent.name == "bin")):
            bridge_bin = _ensure_installed_bridge_binary(state_dir)

        store_dir = ensure_private_dir(state_dir / "bridge" / "store")
        log_dir = ensure_private_dir(state_dir / "logs")
        runtime_file = state_dir / "bridge.runtime.json"
        token_file = state_dir / "bridge.token"

        cmd = [
            str(bridge_bin),
            "--store-dir",
            str(store_dir),
            "--port",
            str(preferred_port),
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
        managed_pid: int | None = proc.pid
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return None
            meta = read_runtime_metadata(state_dir)
            if meta:
                meta_pid = int(meta.get("pid", -1))
                pid_matches = meta_pid == proc.pid or (
                    is_windows()
                    and bridge_bin.suffix.lower() in {".bat", ".cmd"}
                    and meta_pid in _windows_descendant_pids(proc.pid)
                )
                if pid_matches:
                    managed_pid = meta_pid
                    live_url = str(meta["api_base_url"]).rstrip("/")
                    if probe_bridge_status(live_url, timeout=1.0) is not None:
                        return ManagedBridge(
                            api_base_url=live_url,
                            port=int(meta.get("port", 0)),
                            pid=meta_pid,
                            started_by_us=True,
                            process=proc,
                            runtime_file=runtime_file,
                            uds_path=str(meta.get("uds_path", "")).strip(),
                        )
            time.sleep(0.25)

        ManagedBridge(api_base_url="", port=0, pid=managed_pid, started_by_us=True, process=proc, runtime_file=runtime_file).stop()
        return None


def ensure_installed_bridge_binary(state_dir: Path) -> Path:
    found = find_bridge_binary(state_dir)
    if found is None:
        raise FileNotFoundError(
            "Could not locate bob-whatsapp-bridge binary. Install prebuilt package wheels or build bridge/ with `go build`."
        )
    target = ensure_private_dir(state_dir / "bridge") / found.name
    if found.resolve() != target.resolve():
        shutil.copy2(found, target)
    if not is_windows():
        if not os.access(target, os.X_OK):
            target.chmod(0o700)
        if is_macos() and shutil.which("codesign"):
            subprocess.run(["codesign", "--force", "--sign", "-", str(target)], check=False, capture_output=True)
    return target


def _ensure_installed_bridge_binary(state_dir: Path) -> Path:
    return ensure_installed_bridge_binary(state_dir)


def install_service(state_dir: Path, *, port: int = 8080, proxy_url: str = "") -> dict[str, Any]:
    """Install and start a native OS background service for the WhatsApp bridge."""
    if not is_session_paired(state_dir):
        raise RuntimeError("WhatsApp session is not paired yet. Run `bob-whatsapp pair` in a terminal first.")

    bridge_bin = _ensure_installed_bridge_binary(state_dir)
    store_dir = ensure_private_dir(state_dir / "bridge" / "store")
    log_dir = ensure_private_dir(state_dir / "logs")
    runtime_file = state_dir / "bridge.runtime.json"
    token_file = state_dir / "bridge.token"
    if not token_file.is_file():
        raise FileNotFoundError(f"Missing {token_file}. Run `bob-whatsapp init` first.")

    args = [
        str(bridge_bin),
        "--store-dir",
        str(store_dir),
        "--port",
        str(port),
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
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{MACOS_LABEL}"], check=False, capture_output=True)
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
        return {"platform": "macos", "service": MACOS_LABEL, "path": str(plist_path), "installed": True}

    if is_windows():
        cmd_script = ensure_private_dir(state_dir / "bridge") / "start-bridge-service.cmd"
        quoted = subprocess.list2cmdline(args)
        cmd_script.write_text(
            "@echo off\r\n"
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
            ps_res = subprocess.run([ps_bin, "-NoProfile", "-Command", ps_script], check=False, capture_output=True, text=True)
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
            )
            subprocess.run(["schtasks", "/Run", "/TN", WINDOWS_TASK_NAME], check=False, capture_output=True)
        return {"platform": "windows", "service": WINDOWS_TASK_NAME, "path": str(cmd_script), "installed": True, "battery_safe": ps_registered}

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
    res: dict[str, Any] = {"platform": "linux", "service": LINUX_UNIT, "path": str(unit_path), "installed": True, "linger_enabled": linger}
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
