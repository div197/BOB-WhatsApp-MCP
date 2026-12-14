"""Cross-platform paths, private file helpers, SQLite URI builders, and binary lookup."""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import sys
from typing import Any, Iterator, Sequence


APP_NAME = "bob-whatsapp-mcp"
LEGACY_FALLBACK_TOKEN_HEADER = "X-BOB-Bridge-Token"


def is_windows() -> bool:
    return sys.platform == "win32"


def is_macos() -> bool:
    return sys.platform == "darwin"


def native_default_state_dir() -> Path:
    """Return the OS-native private state directory ignoring environment overrides."""
    home = Path.home()
    if is_windows():
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_app_data) if local_app_data else (home / "AppData" / "Local")
        return base / APP_NAME
    if is_macos():
        return home / "Library" / "Application Support" / APP_NAME

    xdg_state = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg_state) if xdg_state else (home / ".local" / "state")
    return base / APP_NAME


def default_state_dir() -> Path:
    """Return the OS-native private state directory for BOB WhatsApp MCP."""
    for env_key in ("BOB_WHATSAPP_HOME", "BOB_WHATSAPP_STATE_DIR"):
        override = os.environ.get(env_key, "").strip()
        if override:
            return Path(override).expanduser()

    return native_default_state_dir()


def default_recovery_dir(state_dir: Path) -> Path:
    override = os.environ.get("BOB_WHATSAPP_RECOVERY_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return state_dir / "recovery"


def ensure_private_dir(path: Path) -> Path:
    """Create a directory and tighten permissions on POSIX hosts."""
    path.mkdir(parents=True, exist_ok=True)
    if not is_windows():
        try:
            path.chmod(0o700)
        except OSError:
            pass
    return path


def ensure_private_file(path: Path) -> Path:
    """Tighten file permissions on POSIX hosts (Windows relies on user-profile ACLs)."""
    if not is_windows() and path.exists():
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return path


def create_private_secret_file(path: Path, content: str) -> None:
    """Atomically write a private secret file if absent without overwriting an existing one."""
    ensure_private_dir(path.parent)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    mode = 0o600
    descriptor = os.open(path, flags, mode)
    try:
        os.write(descriptor, content.encode("utf-8"))
    finally:
        os.close(descriptor)
    ensure_private_file(path)


def sqlite_ro_uri(database_path: str | Path) -> str:
    """Build a cross-platform SQLite read-only URI safe for Windows drive paths."""
    resolved = Path(database_path).expanduser().resolve()
    return f"{resolved.as_uri()}?mode=ro"


class ClosingSQLiteConnection(sqlite3.Connection):
    """SQLite connection whose context manager closes its OS handle on exit."""

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        try:
            return bool(super().__exit__(exc_type, exc_val, exc_tb))
        finally:
            self.close()


def connect_sqlite(
    database: str | Path,
    *,
    uri: bool = False,
    timeout: float = 5.0,
) -> ClosingSQLiteConnection:
    """Open SQLite using ClosingSQLiteConnection to avoid Windows WinError 32 file locks."""
    return sqlite3.connect(database, uri=uri, timeout=timeout, factory=ClosingSQLiteConnection)


@contextmanager
def sqlite_connection(
    database_path: str | Path,
    *,
    uri: bool = False,
    timeout: float = 5.0,
    row_factory: Any = None,
    pragmas: Sequence[str] = (),
) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection, commit/rollback transactions, and close deterministically."""
    conn = sqlite3.connect(database_path, uri=uri, timeout=timeout)
    try:
        if row_factory is not None:
            conn.row_factory = row_factory
        for pragma in pragmas:
            conn.execute(pragma)
        with conn:
            yield conn
    finally:
        conn.close()


def checkpoint_and_optimize_sqlite(connection: sqlite3.Connection) -> None:
    """Run non-blocking WAL checkpoint and planner optimize for 24/7 SQLite durability."""
    try:
        connection.execute("PRAGMA wal_checkpoint(PASSIVE)")
        connection.execute("PRAGMA optimize")
    except sqlite3.Error:
        pass


def bridge_binary_name() -> str:
    return "bob-whatsapp-bridge.exe" if is_windows() else "bob-whatsapp-bridge"


def find_bridge_binary(state_dir: Path | None = None) -> Path | None:
    """Locate the prebuilt or compiled Go bridge binary across wheel, state dir, repo, and PATH."""
    binary_name = bridge_binary_name()
    candidates: list[Path] = []

    override = os.environ.get("BOB_WHATSAPP_BRIDGE_BIN", "").strip()
    if override:
        candidates.append(Path(override).expanduser())

    pkg_dir = Path(__file__).resolve().parent
    candidates.append(pkg_dir / "bin" / binary_name)

    if state_dir is not None:
        candidates.append(state_dir / "bridge" / binary_name)

    repo_root = pkg_dir.parent.parent
    candidates.append(repo_root / "bridge" / binary_name)

    on_path = shutil.which(binary_name) or shutil.which("bob-whatsapp-bridge")
    if on_path:
        candidates.append(Path(on_path))

    for candidate in candidates:
        if candidate.is_file():
            if not is_windows() and not os.access(candidate, os.X_OK):
                try:
                    candidate.chmod(0o755)
                except OSError:
                    pass
            return candidate
    return None


def default_system_bin_dirs() -> tuple[Path, ...]:
    """Return common package-manager binary dirs omitted by macOS/Windows GUI app PATHs."""
    home = Path.home()
    if is_windows():
        local_app_data = Path(os.environ.get("LOCALAPPDATA", "") or (home / "AppData" / "Local"))
        program_data = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
        program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        return (
            local_app_data / "Microsoft" / "WinGet" / "Links",
            home / "scoop" / "shims",
            program_data / "chocolatey" / "bin",
            program_files / "Gpg4win" / "bin",
            Path(r"C:\ffmpeg\bin"),
        )
    if is_macos():
        return (
            Path("/opt/homebrew/bin"),
            Path("/usr/local/bin"),
            Path("/opt/local/bin"),
            home / ".local" / "bin",
        )
    return (
        Path("/usr/local/bin"),
        Path("/home/linuxbrew/.linuxbrew/bin"),
        Path("/snap/bin"),
        home / ".local" / "bin",
    )


def resolve_system_binary(name: str, extra_dirs: tuple[Path, ...] | None = None) -> str | None:
    """Resolve an external tool on PATH or standard OS package-manager bin dirs."""
    found = shutil.which(name)
    if found:
        return found
    search_dirs = extra_dirs if extra_dirs is not None else default_system_bin_dirs()
    current_path = os.environ.get("PATH", "")
    parts = [p for p in current_path.split(os.pathsep) if p]
    for directory in search_dirs:
        candidate = str(directory)
        if directory.is_dir() and candidate not in parts:
            parts.append(candidate)
    if not parts:
        return None
    return shutil.which(name, path=os.pathsep.join(parts))


def platform_summary() -> dict[str, str]:
    return {
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "executable": sys.executable,
    }
