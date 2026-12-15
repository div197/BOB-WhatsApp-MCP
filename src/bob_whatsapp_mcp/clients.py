"""Cross-platform MCP host auto-registration adapters for popular AI agents."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
from typing import Any

from bob_whatsapp_mcp.paths import is_macos, is_windows, native_default_state_dir, resolve_system_binary
from bob_whatsapp_mcp.toolsets import normalize_toolset


SERVER_NAME = "bob-whatsapp-mcp"
SUPPORTED_CLIENTS = (
    "antigravity",
    "claude-code",
    "claude-desktop",
    "codex",
    "gemini",
    "cursor",
    "windsurf",
    "vscode",
)


def _is_non_default_state_dir(state_dir: Path | None) -> Path | None:
    if state_dir is None:
        return None
    resolved = state_dir.expanduser().resolve()
    if resolved == native_default_state_dir().expanduser().resolve():
        return None
    return resolved


def _cli_command_argv(binary: str, *args: str) -> list[str]:
    """Resolve Windows PowerShell (.ps1) npm shims safely so CreateProcess never raises WinError 193."""
    if is_windows() and binary.lower().endswith(".ps1"):
        for ext in (".exe", ".cmd"):
            sibling = Path(binary).with_suffix(ext)
            if sibling.is_file():
                return [str(sibling), *args]
        ps_bin = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
        return [ps_bin, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", binary, *args]
    return [binary, *args]


def _run_cli_mcp(binary: str, args: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        _cli_command_argv(binary, *args),
        check=check,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )


def _mcp_server_command(
    toolset: str,
    *,
    auto_bridge: bool = True,
    state_dir: Path | None = None,
) -> tuple[str, list[str]]:
    """Determine the cleanest cross-OS command & args to run bob-whatsapp-mcp stdio server."""
    bin_name = "bob-whatsapp-mcp.exe" if is_windows() else "bob-whatsapp-mcp"
    exe = shutil.which(bin_name) or shutil.which("bob-whatsapp-mcp")
    if not exe:
        candidates = [
            Path(sys.executable).parent / bin_name,
            Path(sys.executable).resolve().parent / bin_name,
            Path.home() / ".local" / "bin" / bin_name,
        ]
        user_scheme = "nt_user" if is_windows() else "posix_user"
        for scheme in (None, user_scheme):
            scripts_dir = sysconfig.get_path("scripts", scheme=scheme) if scheme else sysconfig.get_path("scripts")
            if scripts_dir:
                candidates.append(Path(scripts_dir) / bin_name)
        for candidate in candidates:
            if candidate.is_file() and (is_windows() or os.access(candidate, os.X_OK)):
                exe = str(candidate)
                break
    args: list[str] = ["--toolset", toolset]
    if auto_bridge:
        args.append("--auto-bridge")
    custom_state = _is_non_default_state_dir(state_dir)
    if custom_state is not None:
        args.extend(["--state-dir", str(custom_state)])
    if exe:
        return exe, args
    return sys.executable, ["-m", "bob_whatsapp_mcp.cli", "serve", *args]


def _find_client_cli(binary_name: str) -> str | None:
    return shutil.which(binary_name) or resolve_system_binary(binary_name)


def detect_installed_clients() -> list[str]:
    """Detect coding agents or desktop MCP hosts present on this machine."""
    detected: list[str] = []
    if _antigravity_config_path().is_file() or (Path.home() / ".gemini" / "antigravity").is_dir():
        detected.append("antigravity")
    if _find_client_cli("claude") or (Path.home() / ".claude.json").is_file():
        detected.append("claude-code")
    if _claude_desktop_path().is_file() or _claude_desktop_path().parent.is_dir():
        detected.append("claude-desktop")
    codex_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))).expanduser()
    if _find_client_cli("codex") or codex_home.is_dir():
        detected.append("codex")
    if _find_client_cli("gemini") or (Path.home() / ".gemini" / "settings.json").is_file():
        detected.append("gemini")
    if (Path.home() / ".cursor").is_dir():
        detected.append("cursor")
    if (Path.home() / ".codeium" / "windsurf").is_dir():
        detected.append("windsurf")
    return detected


def _json_config_upsert(config_path: Path, root_key: str, server_key: str, entry: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
    existing: dict[str, Any] = {}
    if config_path.is_file():
        raw = config_path.read_text(encoding="utf-8-sig").strip()
        if raw:
            existing = json.loads(raw)
    if not isinstance(existing, dict):
        raise ValueError(f"Expected JSON object in {config_path}")

    bucket = existing.setdefault(root_key, {})
    if not isinstance(bucket, dict):
        raise ValueError(f"Expected JSON object under {root_key!r} in {config_path}")
    bucket[server_key] = entry

    if not dry_run:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"path": str(config_path), "root_key": root_key, "entry": entry, "dry_run": dry_run}


def _json_config_remove(config_path: Path, root_key: str, server_key: str, *, dry_run: bool = False) -> dict[str, Any]:
    if not config_path.is_file():
        return {"path": str(config_path), "removed": False}
    existing = json.loads(config_path.read_text(encoding="utf-8-sig"))
    bucket = existing.get(root_key, {}) if isinstance(existing, dict) else {}
    removed = server_key in bucket if isinstance(bucket, dict) else False
    if removed and not dry_run:
        del bucket[server_key]
        config_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"path": str(config_path), "removed": removed, "dry_run": dry_run}


def _claude_desktop_path() -> Path:
    if is_windows():
        appdata = os.environ.get("APPDATA", "").strip()
        base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
        return base / "Claude" / "claude_desktop_config.json"
    if is_macos():
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "Claude" / "claude_desktop_config.json"


def _antigravity_config_path() -> Path:
    preferred = Path.home() / ".gemini" / "config" / "mcp_config.json"
    alt = Path.home() / ".gemini" / "antigravity" / "mcp_config.json"
    if preferred.exists():
        return preferred
    if alt.exists() or alt.parent.is_dir():
        return alt
    return preferred


def _install_codex_skill(dry_run: bool) -> str | None:
    codex_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))).expanduser()
    pkg_dir = Path(__file__).resolve().parent
    repo_skill = next(
        (
            candidate
            for candidate in (
                pkg_dir / "skills" / "bob-whatsapp-operator",
                pkg_dir.parent.parent / "skills" / "bob-whatsapp-operator",
            )
            if candidate.is_dir()
        ),
        None,
    )
    if repo_skill is None:
        return None
    dest = codex_home / "skills" / "bob-whatsapp-operator"
    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(repo_skill, dest, dirs_exist_ok=True)
    return str(dest)


def setup_client(
    client: str,
    *,
    toolset: str = "core",
    auto_bridge: bool = True,
    workspace_dir: Path | None = None,
    state_dir: Path | None = None,
    server_name: str = SERVER_NAME,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Register BOB WhatsApp MCP with a supported coding agent or desktop client."""
    normalized_client = client.strip().lower()
    if normalized_client == "claude":
        normalized_client = "claude-code"
    if normalized_client not in SUPPORTED_CLIENTS:
        raise ValueError(f"Unsupported client {client!r}. Supported: {', '.join(SUPPORTED_CLIENTS)}")
    target_server_name = server_name.strip() or SERVER_NAME

    selected_toolset = normalize_toolset(toolset)
    command, args = _mcp_server_command(selected_toolset, auto_bridge=auto_bridge, state_dir=state_dir)
    stdio_entry = {"command": command, "args": args}

    if normalized_client == "antigravity":
        res = _json_config_upsert(_antigravity_config_path(), "mcpServers", target_server_name, stdio_entry, dry_run=dry_run)
        return {"client": normalized_client, "server_name": target_server_name, **res}

    if normalized_client == "claude-desktop":
        res = _json_config_upsert(_claude_desktop_path(), "mcpServers", target_server_name, stdio_entry, dry_run=dry_run)
        return {"client": normalized_client, "server_name": target_server_name, **res}

    if normalized_client == "cursor":
        res = _json_config_upsert(Path.home() / ".cursor" / "mcp.json", "mcpServers", target_server_name, stdio_entry, dry_run=dry_run)
        return {"client": normalized_client, "server_name": target_server_name, **res}

    if normalized_client == "windsurf":
        res = _json_config_upsert(
            Path.home() / ".codeium" / "windsurf" / "mcp_config.json",
            "mcpServers",
            target_server_name,
            stdio_entry,
            dry_run=dry_run,
        )
        return {"client": normalized_client, "server_name": target_server_name, **res}

    if normalized_client == "vscode":
        ws = (workspace_dir or Path.cwd()).resolve()
        vscode_entry = {"type": "stdio", **stdio_entry}
        res = _json_config_upsert(ws / ".vscode" / "mcp.json", "servers", target_server_name, vscode_entry, dry_run=dry_run)
        return {"client": normalized_client, "server_name": target_server_name, **res}

    if normalized_client == "gemini":
        gemini_bin = _find_client_cli("gemini")
        if gemini_bin and not dry_run:
            try:
                _run_cli_mcp(gemini_bin, ["mcp", "remove", "--scope", "user", target_server_name])
                _run_cli_mcp(gemini_bin, ["mcp", "add", "--scope", "user", target_server_name, command, *args], check=True)
                return {"client": normalized_client, "server_name": target_server_name, "method": "cli", "command": [command, *args]}
            except (subprocess.SubprocessError, OSError):
                pass
        res = _json_config_upsert(Path.home() / ".gemini" / "settings.json", "mcpServers", target_server_name, stdio_entry, dry_run=dry_run)
        return {"client": normalized_client, "server_name": target_server_name, "method": "json", **res}

    if normalized_client == "claude-code":
        claude_bin = _find_client_cli("claude")
        if claude_bin and not dry_run:
            try:
                exists = _run_cli_mcp(claude_bin, ["mcp", "get", target_server_name])
                if exists.returncode == 0:
                    _run_cli_mcp(claude_bin, ["mcp", "remove", "--scope", "user", target_server_name])
                _run_cli_mcp(claude_bin, ["mcp", "add", "--scope", "user", target_server_name, "--", command, *args], check=True)
                return {"client": normalized_client, "server_name": target_server_name, "method": "cli", "command": [command, *args]}
            except (subprocess.SubprocessError, OSError):
                pass
        res = _json_config_upsert(Path.home() / ".claude.json", "mcpServers", target_server_name, stdio_entry, dry_run=dry_run)
        return {"client": normalized_client, "server_name": target_server_name, "method": "json", **res}

    # codex
    codex_bin = _find_client_cli("codex")
    skill_path = _install_codex_skill(dry_run)
    if codex_bin and not dry_run:
        try:
            exists = _run_cli_mcp(codex_bin, ["mcp", "get", target_server_name])
            if exists.returncode == 0:
                _run_cli_mcp(codex_bin, ["mcp", "remove", target_server_name])
            _run_cli_mcp(codex_bin, ["mcp", "add", target_server_name, "--", command, *args], check=True)
            return {"client": normalized_client, "server_name": target_server_name, "method": "cli", "skill_path": skill_path, "command": [command, *args]}
        except (subprocess.SubprocessError, OSError):
            pass
    return {
        "client": normalized_client,
        "server_name": target_server_name,
        "method": "manual_toml",
        "path": str(Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))).expanduser() / "config.toml"),
        "toml_snippet": f'[mcp_servers.{target_server_name}]\ncommand = {json.dumps(command)}\nargs = {json.dumps(args)}\n',
        "skill_path": skill_path,
        "dry_run": dry_run,
    }


def uninstall_client(
    client: str,
    *,
    workspace_dir: Path | None = None,
    server_name: str = SERVER_NAME,
    dry_run: bool = False,
) -> dict[str, Any]:
    normalized_client = client.strip().lower()
    if normalized_client == "claude":
        normalized_client = "claude-code"
    target_server_name = server_name.strip() or SERVER_NAME
    if normalized_client == "antigravity":
        return {"client": normalized_client, **_json_config_remove(_antigravity_config_path(), "mcpServers", target_server_name, dry_run=dry_run)}
    if normalized_client == "claude-desktop":
        return {"client": normalized_client, **_json_config_remove(_claude_desktop_path(), "mcpServers", target_server_name, dry_run=dry_run)}
    if normalized_client == "cursor":
        return {"client": normalized_client, **_json_config_remove(Path.home() / ".cursor" / "mcp.json", "mcpServers", target_server_name, dry_run=dry_run)}
    if normalized_client == "windsurf":
        return {"client": normalized_client, **_json_config_remove(Path.home() / ".codeium" / "windsurf" / "mcp_config.json", "mcpServers", target_server_name, dry_run=dry_run)}
    if normalized_client == "vscode":
        ws = (workspace_dir or Path.cwd()).resolve()
        return {"client": normalized_client, **_json_config_remove(ws / ".vscode" / "mcp.json", "servers", target_server_name, dry_run=dry_run)}
    if normalized_client == "claude-code":
        claude_bin = _find_client_cli("claude")
        if claude_bin and not dry_run:
            try:
                _run_cli_mcp(claude_bin, ["mcp", "remove", "--scope", "user", target_server_name])
                return {"client": normalized_client, "removed": True}
            except (subprocess.SubprocessError, OSError):
                pass
        return {"client": normalized_client, **_json_config_remove(Path.home() / ".claude.json", "mcpServers", target_server_name, dry_run=dry_run)}
    if normalized_client == "codex":
        codex_bin = _find_client_cli("codex")
        if codex_bin and not dry_run:
            try:
                _run_cli_mcp(codex_bin, ["mcp", "remove", target_server_name])
            except (subprocess.SubprocessError, OSError):
                pass
        return {"client": normalized_client, "removed": True}
    if normalized_client == "gemini":
        gemini_bin = _find_client_cli("gemini")
        if gemini_bin and not dry_run:
            try:
                _run_cli_mcp(gemini_bin, ["mcp", "remove", "--scope", "user", target_server_name])
                return {"client": normalized_client, "removed": True}
            except (subprocess.SubprocessError, OSError):
                pass
        return {"client": normalized_client, **_json_config_remove(Path.home() / ".gemini" / "settings.json", "mcpServers", target_server_name, dry_run=dry_run)}
    raise ValueError(f"Unsupported client {client!r}")
