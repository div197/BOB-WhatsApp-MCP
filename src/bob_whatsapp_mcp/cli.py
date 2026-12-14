"""Unified cross-platform CLI for BOB WhatsApp MCP (`bob-whatsapp` & `bob-whatsapp-mcp`)."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from getpass import getpass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from bob_whatsapp_mcp import __version__
from bob_whatsapp_mcp.backup import CONFIRMATION, activate_restore, create_backup, decrypt_and_stage
from bob_whatsapp_mcp.bridge_manager import (
    bridge_matches_state,
    ensure_installed_bridge_binary,
    has_bridge_token_available,
    install_service,
    is_local_port_in_use,
    is_session_paired,
    load_bridge_secret_token,
    probe_bridge_status,
    read_runtime_metadata,
    resolve_bridge_token_env,
    resolve_preferred_listen_port,
    resolve_uds_socket_path,
    service_status,
    uninstall_service,
)
from bob_whatsapp_mcp.clients import (
    SERVER_NAME,
    SUPPORTED_CLIENTS,
    detect_installed_clients,
    setup_client,
    uninstall_client,
)
from bob_whatsapp_mcp.importers import import_whatsapp_export, unify_lid_chats
from bob_whatsapp_mcp.paths import (
    default_recovery_dir,
    default_state_dir,
    ensure_private_dir,
    find_bridge_binary,
    is_windows,
    platform_summary,
    resolve_system_binary,
)
from bob_whatsapp_mcp.runtime_control import OwnerProfile, RuntimeControl
from bob_whatsapp_mcp.secrets_store import detect_secret_backend, seal_state_secrets, secrets_status
from bob_whatsapp_mcp.smriti_engine import LocalHybridSmritiEngine
from bob_whatsapp_mcp.toolsets import TOOLSET_MAP, normalize_toolset, tools_for_toolset


def _resolve_cli_state_dir(args: argparse.Namespace) -> Path:
    raw = str(getattr(args, "state_dir", "") or "").strip()
    return Path(raw).expanduser() if raw else default_state_dir()


def _explicit_client_state_dir(args: argparse.Namespace, state_dir: Path) -> Path | None:
    if getattr(args, "state_dir", None) or os.environ.get("BOB_WHATSAPP_HOME") or os.environ.get("BOB_WHATSAPP_STATE_DIR"):
        return state_dir
    return None


def _cmd_init(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    os.environ["BOB_WHATSAPP_HOME"] = str(state_dir)
    if args.toolset:
        os.environ["BOB_WHATSAPP_TOOLSET"] = normalize_toolset(args.toolset)
    selected_port, _ = resolve_preferred_listen_port(state_dir, None)
    if not os.environ.get("BOB_WHATSAPP_PORT"):
        os.environ["BOB_WHATSAPP_PORT"] = str(selected_port)
    profile = OwnerProfile.defaults()
    runtime = RuntimeControl(profile, state_dir)
    profile_path = runtime.initialize(overwrite=args.overwrite)
    print(json.dumps({"initialized": True, "state_dir": str(state_dir), "profile": str(profile_path)}, indent=2))
    return 0


def _ensure_initialized(state_dir: Path) -> RuntimeControl:
    os.environ["BOB_WHATSAPP_HOME"] = str(state_dir)
    runtime = RuntimeControl.from_environment()
    runtime.initialize(overwrite=False)
    return runtime


def _resolve_pair_binary(state_dir: Path) -> Path:
    try:
        return ensure_installed_bridge_binary(state_dir)
    except FileNotFoundError:
        found = find_bridge_binary(state_dir)
        if found is None:
            raise SystemExit("bob-whatsapp-bridge binary not found. Install platform wheels or build bridge/ first.")
        return found


def _should_enable_web_qr(args: argparse.Namespace) -> bool:
    if getattr(args, "phone", "").strip():
        return False
    if getattr(args, "no_web", False):
        return False
    if getattr(args, "web", False):
        return True
    if not sys.stdout.isatty():
        return False
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY") or os.environ.get("CI"):
        return False
    return bool(is_windows() or sys.platform == "darwin" or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _cmd_pair(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    _ensure_initialized(state_dir)
    bridge_bin = _resolve_pair_binary(state_dir)

    meta = read_runtime_metadata(state_dir)
    live = probe_bridge_status(str(meta["api_base_url"])) if meta and meta.get("api_base_url") else None
    if live is not None and not bridge_matches_state(str(meta["api_base_url"]), state_dir, live, from_runtime_file=True):
        live = None
    if is_session_paired(state_dir):
        if not getattr(args, "relink", False):
            print(
                json.dumps(
                    {
                        "paired": True,
                        "already_paired": True,
                        "bridge_live": live is not None,
                        "message": "WhatsApp session is already linked. Pass --relink to unlink and pair a new device, or run `bob-whatsapp doctor`.",
                    },
                    indent=2,
                )
            )
            return 0
        if live is not None:
            svc_installed = bool(service_status(state_dir).get("service_installed"))
            print(
                json.dumps(
                    {
                        "paired": True,
                        "relinked": False,
                        "bridge_live": True,
                        "service_installed": svc_installed,
                        "error": f"Bridge PID {meta.get('pid')} is currently running. Stop the bridge/service before running `bob-whatsapp pair --relink`.",
                        **(
                            {
                                "hint": "Run `bob-whatsapp service uninstall` before `bob-whatsapp pair --relink`, then re-run `bob-whatsapp service install`."
                            }
                            if svc_installed
                            else {}
                        ),
                    },
                    indent=2,
                ),
                file=sys.stderr,
            )
            return 1
        store_dir = state_dir / "bridge" / "store"
        recovery_dir = ensure_private_dir(default_recovery_dir(state_dir) / f"relink-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
        for suffix in ("", "-wal", "-shm"):
            candidate = store_dir / f"whatsapp.db{suffix}"
            if candidate.is_file():
                for attempt in range(6):
                    try:
                        shutil.move(str(candidate), str(recovery_dir / candidate.name))
                        break
                    except PermissionError:
                        if attempt == 5:
                            raise
                        time.sleep(0.05)

    store_dir = ensure_private_dir(state_dir / "bridge" / "store")
    cmd = [str(bridge_bin), "--store-dir", str(store_dir), "--pair-only"]
    if args.phone:
        cmd.extend(["--phone", args.phone.strip()])
    if _should_enable_web_qr(args):
        cmd.append("--qr-web")
    if args.proxy:
        cmd.extend(["--proxy", args.proxy.strip()])

    pair_env = dict(os.environ)
    sync_wait = str(getattr(args, "sync_wait", "") or "").strip()
    if sync_wait:
        pair_env["BOB_WHATSAPP_PAIR_SYNC_WAIT"] = sync_wait
    elif sys.stdout.isatty() and "BOB_WHATSAPP_PAIR_SYNC_WAIT" not in pair_env:
        pair_env["BOB_WHATSAPP_PAIR_SYNC_WAIT"] = "8s"

    completed = subprocess.run(cmd, cwd=str(store_dir.parent), env=pair_env, check=False)
    return int(completed.returncode)


def _cmd_up(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    _ensure_initialized(state_dir)
    bridge_bin = _resolve_pair_binary(state_dir)
    selected_port, auto_selected = resolve_preferred_listen_port(state_dir, args.port)
    if auto_selected:
        print(
            f"Port 8080 is occupied by another process; starting BOB bridge on 127.0.0.1:{selected_port}.",
            file=sys.stderr,
        )

    store_dir = ensure_private_dir(state_dir / "bridge" / "store")
    token_file = state_dir / "bridge.token"
    cmd = [
        str(bridge_bin),
        "--store-dir",
        str(store_dir),
        "--port",
        str(selected_port),
        "--runtime-file",
        str(state_dir / "bridge.runtime.json"),
    ]
    if token_file.is_file():
        cmd.extend(["--token-file", str(token_file)])
    uds_socket = resolve_uds_socket_path(state_dir)
    if uds_socket:
        cmd.extend(["--uds", uds_socket])
    if args.proxy:
        cmd.extend(["--proxy", args.proxy.strip()])
    bridge_env = resolve_bridge_token_env(state_dir)
    sync_wait = str(getattr(args, "sync_wait", "") or "").strip()
    if sync_wait:
        bridge_env["BOB_WHATSAPP_PAIR_SYNC_WAIT"] = sync_wait
    elif sys.stdout.isatty() and "BOB_WHATSAPP_PAIR_SYNC_WAIT" not in bridge_env:
        bridge_env["BOB_WHATSAPP_PAIR_SYNC_WAIT"] = "8s"

    completed = subprocess.run(cmd, cwd=str(store_dir.parent), env=bridge_env, check=False)
    return int(completed.returncode)


def _cmd_serve(args: argparse.Namespace) -> int:
    if getattr(args, "state_dir", None):
        resolved = str(Path(args.state_dir).expanduser())
        os.environ["BOB_WHATSAPP_HOME"] = resolved
        os.environ["BOB_WHATSAPP_STATE_DIR"] = resolved
        for key in (
            "BOB_WHATSAPP_MESSAGES_DB",
            "WHATSAPP_MESSAGES_DB",
            "BOB_WHATSAPP_BRIDGE_TOKEN_FILE",
            "WHATSAPP_BRIDGE_TOKEN_FILE",
            "WHATSAPP_API_BASE_URL",
            "WHATSAPP_BRIDGE_TOKEN",
        ):
            os.environ.pop(key, None)
    from bob_whatsapp_mcp.server import run_server

    run_server(
        toolset=args.toolset,
        transport=args.transport,
        host=args.host,
        port=args.port,
        bearer_token=args.bearer_token or "",
        auto_bridge=args.auto_bridge,
        bridge_port=args.bridge_port,
        proxy_url=args.proxy or "",
    )
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    client_state = _explicit_client_state_dir(args, state_dir)
    target_server_name = getattr(args, "server_name", SERVER_NAME) or SERVER_NAME
    targets = list(SUPPORTED_CLIENTS) if args.client == "all" else [args.client]
    results = []
    for target in targets:
        if args.remove:
            results.append(
                uninstall_client(
                    target,
                    workspace_dir=Path(args.workspace) if args.workspace else None,
                    server_name=target_server_name,
                    dry_run=args.dry_run,
                )
            )
        else:
            results.append(
                setup_client(
                    target,
                    toolset=args.toolset,
                    auto_bridge=not args.no_auto_bridge,
                    workspace_dir=Path(args.workspace) if args.workspace else None,
                    state_dir=client_state,
                    server_name=target_server_name,
                    dry_run=args.dry_run,
                )
            )
    print(json.dumps({"results": results}, indent=2))
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    os.environ["BOB_WHATSAPP_HOME"] = str(state_dir)
    bridge_bin = find_bridge_binary(state_dir)
    meta = read_runtime_metadata(state_dir)
    live = probe_bridge_status(str(meta["api_base_url"])) if meta and meta.get("api_base_url") else None
    if live is not None and not bridge_matches_state(str(meta["api_base_url"]), state_dir, live, from_runtime_file=True):
        live = None
    runtime = RuntimeControl.from_environment()
    paired = is_session_paired(state_dir)
    has_token = has_bridge_token_available(state_dir) or bool(load_bridge_secret_token(state_dir))
    initialized = (state_dir / "profile.json").is_file() and has_token
    detected_clients = detect_installed_clients()
    default_8080_busy_other = is_local_port_in_use(8080) and not bridge_matches_state(
        "http://127.0.0.1:8080/api",
        state_dir,
        probe_bridge_status("http://127.0.0.1:8080/api", timeout=0.6),
        from_runtime_file=False,
    )
    next_steps: list[str] = []
    if bridge_bin is None:
        bin_target = "bob-whatsapp-bridge.exe" if is_windows() else "bob-whatsapp-bridge"
        next_steps.append(f"Install platform wheels or run: CGO_ENABLED=0 go build -ldflags='-s -w' -o src/bob_whatsapp_mcp/bin/{bin_target} ./bridge")
    if not initialized:
        next_steps.append("Run `bob-whatsapp init` to initialize owner controls and security tokens.")
    if not paired:
        next_steps.append("Run `bob-whatsapp pair` (or `bob-whatsapp pair --web` / `--phone <E164>`) to link WhatsApp.")
    elif live is None:
        next_steps.append("Paired session ready: MCP hosts with `--auto-bridge` launch the bridge automatically, or run `bob-whatsapp up` / `bob-whatsapp service install`.")
    if not detected_clients:
        next_steps.append("Register an MCP client: `bob-whatsapp setup --client antigravity` (or claude-code, claude-desktop, codex, cursor, gemini, windsurf, vscode).")
    ffmpeg_available = resolve_system_binary("ffmpeg") is not None
    gpg_available = resolve_system_binary("gpg") is not None
    if not ffmpeg_available:
        next_steps.append("Optional: install `ffmpeg` to enable .mp3/.wav/.m4a -> Opus voice-note transcoding.")
    report = {
        "version": __version__,
        "platform": platform_summary(),
        "state_dir": str(state_dir),
        "initialized": initialized,
        "paired": paired,
        "bridge_binary": str(bridge_bin) if bridge_bin else None,
        "bridge_live": live is not None,
        "bridge_uds_path": (meta or {}).get("uds_path"),
        "bridge_status": live,
        "port_8080_in_use_by_other": default_8080_busy_other,
        "protocol_warnings": (live or {}).get("protocol", {}).get("warnings", []),
        "detected_clients": detected_clients,
        "ffmpeg_available": ffmpeg_available,
        "gpg_available": gpg_available,
        "secret_backend": detect_secret_backend(),
        "secrets": secrets_status(state_dir),
        "audit_valid": runtime.verify_audit()[0] if (state_dir / "control.db").is_file() else None,
        "next_steps": next_steps,
    }
    print(json.dumps(report, indent=2))
    return 0


def _cmd_onboard(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    os.environ["BOB_WHATSAPP_HOME"] = str(state_dir)
    selected_toolset = normalize_toolset(args.toolset)
    os.environ["BOB_WHATSAPP_TOOLSET"] = selected_toolset
    selected_port, port_auto_selected = resolve_preferred_listen_port(state_dir, args.port)
    if not args.dry_run:
        if not os.environ.get("BOB_WHATSAPP_PORT") and not (state_dir / "profile.json").is_file():
            os.environ["BOB_WHATSAPP_PORT"] = str(selected_port)
        _ensure_initialized(state_dir)
        bridge_bin = ensure_installed_bridge_binary(state_dir) if find_bridge_binary(state_dir) else None
    else:
        bridge_bin = find_bridge_binary(state_dir)
    if bridge_bin is None:
        print(
            json.dumps(
                {
                    "onboarded": False,
                    "error": "bob-whatsapp-bridge binary not found. Install platform wheels or build ./bridge cleanly first.",
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1

    paired = is_session_paired(state_dir)
    pair_attempted = False
    if (not paired or args.relink) and not args.non_interactive and not args.dry_run:
        pair_attempted = True
        pair_exit = _cmd_pair(args)
        if pair_exit != 0:
            return pair_exit
        paired = is_session_paired(state_dir)

    requested_client = (args.client or "auto").strip().lower()
    if requested_client == "none":
        targets: list[str] = []
    elif requested_client == "auto":
        targets = detect_installed_clients()
    elif requested_client == "all":
        targets = list(SUPPORTED_CLIENTS)
    else:
        targets = [c.strip() for c in requested_client.split(",") if c.strip()]

    client_state = _explicit_client_state_dir(args, state_dir)
    target_server_name = getattr(args, "server_name", SERVER_NAME) or SERVER_NAME
    client_results = []
    for target in targets:
        try:
            client_results.append(
                setup_client(
                    target,
                    toolset=selected_toolset,
                    auto_bridge=not args.no_auto_bridge,
                    workspace_dir=Path(args.workspace) if args.workspace else None,
                    state_dir=client_state,
                    server_name=target_server_name,
                    dry_run=args.dry_run,
                )
            )
        except Exception as exc:
            client_results.append({"client": target, "error": str(exc)})

    service_res = None
    if args.service and paired and not args.dry_run:
        service_res = install_service(state_dir, port=selected_port, proxy_url=args.proxy or "")

    summary = {
        "onboarded": True,
        "state_dir": str(state_dir),
        "bridge_binary": str(bridge_bin),
        "paired": paired,
        "pair_attempted": pair_attempted,
        "toolset": selected_toolset,
        "bridge_port": selected_port,
        "port_auto_selected": port_auto_selected,
        "configured_clients": client_results,
        "service": service_res,
        "next_steps": (
            ["Run `bob-whatsapp pair` to complete WhatsApp device linking, then restart your AI client."]
            if not paired
            else [
                "Restart your configured AI client(s) so they reload MCP servers.",
                "Ask your agent to call `get_runtime_health` or inspect `whatsapp://status`.",
            ]
        ),
    }
    print(json.dumps(summary, indent=2))
    return 0


def _cmd_service(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    if args.service_action == "status":
        print(json.dumps(service_status(state_dir), indent=2))
        return 0
    if args.service_action == "install":
        _ensure_initialized(state_dir)
        selected_port, _ = resolve_preferred_listen_port(state_dir, args.port)
        print(json.dumps(install_service(state_dir, port=selected_port, proxy_url=args.proxy or ""), indent=2))
        return 0
    if args.service_action == "uninstall":
        print(json.dumps(uninstall_service(state_dir), indent=2))
        return 0
    return 2


def _cmd_backup(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    passphrase = args.passphrase or os.environ.get("BOB_BACKUP_PASSPHRASE")
    if not args.gpg_recipient and not passphrase:
        passphrase = getpass("Backup passphrase (min 8 chars): ")
    output = create_backup(
        state_dir=state_dir,
        output=Path(args.output) if args.output else None,
        passphrase=passphrase,
        gpg_recipient=args.gpg_recipient,
    )
    print(output)
    return 0


def _cmd_restore(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    passphrase = args.passphrase or os.environ.get("BOB_BACKUP_PASSPHRASE")
    archive = Path(args.archive).expanduser().resolve()
    if not passphrase and archive.suffix == ".bobenc":
        passphrase = getpass("Backup passphrase: ")
    dest = Path(args.destination).expanduser().resolve()
    manifest = decrypt_and_stage(archive, dest, passphrase=passphrase)
    result = {"verified": True, "files": len(manifest["files"]), "activated": False}
    if args.activate:
        if args.confirm != CONFIRMATION:
            raise SystemExit(f"Activation requires --confirm {CONFIRMATION}")
        messages_db = Path(args.messages_db) if args.messages_db else (state_dir / "bridge" / "store" / "messages.db")
        session_db = Path(args.session_db) if args.session_db else (state_dir / "bridge" / "store" / "whatsapp.db")
        recovery = activate_restore(dest / "runtime", state_dir, messages_db, session_db)
        result.update({"activated": True, "previous_files_recoverable_at": str(recovery)})
    print(json.dumps(result, indent=2))
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    self_names = tuple(s.strip() for s in (args.self_names or "").split(",") if s.strip())
    result = import_whatsapp_export(
        Path(args.path),
        chat_jid=args.chat_jid,
        chat_name=args.chat_name or "",
        self_sender_names=self_names,
        state_dir=state_dir,
        dry_run=args.dry_run,
    )
    print(json.dumps(result, indent=2))
    return 0


def _cmd_unify_lid(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    print(json.dumps(unify_lid_chats(state_dir, dry_run=args.dry_run), indent=2))
    return 0


def _cmd_tools(args: argparse.Namespace) -> int:
    selected = normalize_toolset(args.toolset)
    tools = sorted(tools_for_toolset(selected))
    print(json.dumps({"toolset": selected, "count": len(tools), "tools": tools}, indent=2))
    return 0


def _cmd_secrets(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    if args.secrets_action == "status":
        print(json.dumps(secrets_status(state_dir), indent=2))
        return 0
    if args.secrets_action == "seal":
        print(json.dumps(seal_state_secrets(state_dir, purge_plaintext=args.purge_plaintext), indent=2))
        return 0
    return 2


def _cmd_audit(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    os.environ["BOB_WHATSAPP_HOME"] = str(state_dir)
    runtime = RuntimeControl.from_environment()
    valid, count, head = runtime.verify_audit()
    print(json.dumps({"audit_valid": valid, "events": count, "head": head}, indent=2))
    return 0 if valid else 1


def _cmd_smriti(args: argparse.Namespace) -> int:
    state_dir = _resolve_cli_state_dir(args)
    os.environ["BOB_WHATSAPP_HOME"] = str(state_dir)
    runtime = RuntimeControl.from_environment()
    engine = LocalHybridSmritiEngine(state_dir, runtime.profile.messages_db)
    if args.smriti_action == "index":
        if not args.chat_jid:
            raise SystemExit("--chat-jid is required for `smriti index` (or use `smriti index-recent`)")
        print(json.dumps(engine.index_chat(args.chat_jid, limit=args.limit), indent=2))
        return 0
    if args.smriti_action == "index-recent":
        print(json.dumps(engine.index_recent_chats(limit_chats=args.limit), indent=2))
        return 0
    if args.smriti_action == "search":
        if not args.chat_jid:
            raise SystemExit("--chat-jid is required for `smriti search` (or use `smriti search-authorized`)")
        print(json.dumps(engine.search_chat(chat_jid=args.chat_jid, query=args.query, limit=args.limit), indent=2))
        return 0
    if args.smriti_action == "search-authorized":
        print(json.dumps(engine.search_authorized_memory(query=args.query, limit=args.limit), indent=2))
        return 0
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bob-whatsapp",
        description="BOB WhatsApp MCP — universal local-first WhatsApp control plane for AI agents.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--state-dir", default="", help="Override state directory (default: OS-native app data dir)")

    shared_state = argparse.ArgumentParser(add_help=False)
    shared_state.add_argument("--state-dir", default=argparse.SUPPRESS, help="Override state directory (default: OS-native app data dir)")

    sub = parser.add_subparsers(dest="command")

    p_init = sub.add_parser("init", parents=[shared_state], help="Initialize owner policy, bridge token, and audit database")
    p_init.add_argument("--toolset", default="core", choices=sorted(TOOLSET_MAP))
    p_init.add_argument("--overwrite", action="store_true")
    p_init.set_defaults(func=_cmd_init)

    p_pair = sub.add_parser("pair", parents=[shared_state], help="Pair WhatsApp via terminal QR, localhost web QR, or 8-digit phone code")
    p_pair.add_argument("--phone", default="", help="International phone number (+ and spaces allowed) for 8-digit pairing code")
    p_pair.add_argument("--web", action="store_true", help="Serve QR code on a local 127.0.0.1 browser page (auto-enabled on interactive desktop)")
    p_pair.add_argument("--no-web", action="store_true", help="Render terminal QR only without opening localhost web page")
    p_pair.add_argument("--relink", action="store_true", help="Back up existing session DB and link a fresh WhatsApp device")
    p_pair.add_argument("--sync-wait", default="", help="Wait window after QR link to pull initial contacts & chats (default: 8s interactive, e.g. 0s to skip)")
    p_pair.add_argument("--proxy", default="", help="Optional HTTP/SOCKS5 proxy URL")
    p_pair.set_defaults(func=_cmd_pair)

    p_onboard = sub.add_parser("onboard", parents=[shared_state], help="Guided 1-command onboarding: initialize, pair WhatsApp, register AI clients, and verify health")
    p_onboard.add_argument("--client", default="auto", help="Target client: auto (detected), all, none, or client name(s)")
    p_onboard.add_argument("--server-name", default=SERVER_NAME, help="MCP server key name in client config (default: bob-whatsapp-mcp)")
    p_onboard.add_argument("--toolset", default="core", help="core (default), progressive, social, orchestrator, or full")
    p_onboard.add_argument("--phone", default="", help="International phone number for 8-digit pairing code")
    p_onboard.add_argument("--web", action="store_true", help="Force localhost web QR page during pairing")
    p_onboard.add_argument("--no-web", action="store_true", help="Terminal QR only without opening browser")
    p_onboard.add_argument("--relink", action="store_true", help="Unlink/backup previous session and re-pair")
    p_onboard.add_argument("--sync-wait", default="", help="Wait window after QR link to pull initial contacts & chats (default: 8s interactive, e.g. 0s to skip)")
    p_onboard.add_argument("--no-auto-bridge", action="store_true")
    p_onboard.add_argument("--service", action="store_true", help="Also install 24/7 native OS background service when paired")
    p_onboard.add_argument("--port", type=int, default=None, help="Bridge HTTP port (default: 8080 or next free port if busy)")
    p_onboard.add_argument("--proxy", default="")
    p_onboard.add_argument("--workspace", default="", help="Workspace folder for VS Code .vscode/mcp.json")
    p_onboard.add_argument("--non-interactive", action="store_true", help="Configure state & AI clients without prompting to scan QR")
    p_onboard.add_argument("--dry-run", action="store_true")
    p_onboard.set_defaults(func=_cmd_onboard)

    p_up = sub.add_parser("up", parents=[shared_state], help="Run the WhatsApp bridge in the foreground")
    p_up.add_argument("--port", type=int, default=None, help="Bridge HTTP port (default: 8080 or next free port if busy)")
    p_up.add_argument("--proxy", default="")
    p_up.set_defaults(func=_cmd_up)

    p_serve = sub.add_parser("serve", parents=[shared_state], help="Run the MCP server (stdio or streamable-http)")
    p_serve.add_argument("--toolset", default=None, help="core (default), progressive, social, orchestrator, or full")
    p_serve.add_argument("--transport", default="stdio", choices=("stdio", "streamable-http"))
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--bearer-token", default="")
    p_serve.add_argument("--auto-bridge", action="store_true", help="Auto-start paired bridge sidecar if not already running")
    p_serve.add_argument("--bridge-port", type=int, default=0)
    p_serve.add_argument("--proxy", default="")
    p_serve.set_defaults(func=_cmd_serve)

    p_setup = sub.add_parser("setup", parents=[shared_state], help="Register BOB WhatsApp MCP in an installed AI coding agent or app")
    p_setup.add_argument("--client", required=True, choices=(*SUPPORTED_CLIENTS, "claude", "all"))
    p_setup.add_argument("--server-name", default=SERVER_NAME, help="MCP server key name in client config (default: bob-whatsapp-mcp)")
    p_setup.add_argument("--toolset", default="core")
    p_setup.add_argument("--no-auto-bridge", action="store_true")
    p_setup.add_argument("--workspace", default="", help="Workspace folder for VS Code .vscode/mcp.json")
    p_setup.add_argument("--remove", action="store_true")
    p_setup.add_argument("--dry-run", action="store_true")
    p_setup.set_defaults(func=_cmd_setup)

    p_doc = sub.add_parser("doctor", parents=[shared_state], help="Inspect binary, pairing, bridge health, and dependencies")
    p_doc.set_defaults(func=_cmd_doctor)

    p_svc = sub.add_parser("service", parents=[shared_state], help="Manage native background service (launchd / systemd / Windows Task)")
    p_svc.add_argument("service_action", choices=("install", "uninstall", "status"))
    p_svc.add_argument("--port", type=int, default=None, help="Bridge HTTP port (default: 8080 or next free port if busy)")
    p_svc.add_argument("--proxy", default="")
    p_svc.set_defaults(func=_cmd_service)

    p_bak = sub.add_parser("backup", parents=[shared_state], help="Create an encrypted snapshot of databases, session, and keys")
    p_bak.add_argument("--output", default="")
    p_bak.add_argument("--passphrase", default="")
    p_bak.add_argument("--gpg-recipient", default="")
    p_bak.set_defaults(func=_cmd_backup)

    p_res = sub.add_parser("restore", parents=[shared_state], help="Verify and optionally activate an encrypted backup")
    p_res.add_argument("--archive", required=True)
    p_res.add_argument("--destination", required=True)
    p_res.add_argument("--passphrase", default="")
    p_res.add_argument("--activate", action="store_true")
    p_res.add_argument("--confirm", default="")
    p_res.add_argument("--messages-db", default="")
    p_res.add_argument("--session-db", default="")
    p_res.set_defaults(func=_cmd_restore)

    p_imp = sub.add_parser("import-export", parents=[shared_state], help="Import a standard WhatsApp .zip or .txt chat export")
    p_imp.add_argument("path")
    p_imp.add_argument("--chat-jid", required=True)
    p_imp.add_argument("--chat-name", default="")
    p_imp.add_argument("--self-names", default="")
    p_imp.add_argument("--dry-run", action="store_true")
    p_imp.set_defaults(func=_cmd_import)

    p_lid = sub.add_parser("unify-lid", parents=[shared_state], help="Merge duplicate LID chats into phone-number chats")
    p_lid.add_argument("--dry-run", action="store_true")
    p_lid.set_defaults(func=_cmd_unify_lid)

    p_tools = sub.add_parser("tools", parents=[shared_state], help="List tools included in a toolset")
    p_tools.add_argument("--toolset", default="core")
    p_tools.set_defaults(func=_cmd_tools)

    p_sec = sub.add_parser("secrets", parents=[shared_state], help="Inspect or seal local secrets via OS Keychain / DPAPI / Secret Service")
    p_sec.add_argument("secrets_action", choices=("status", "seal"))
    p_sec.add_argument("--purge-plaintext", action="store_true", help="Remove plaintext files after sealing to OS keychain/DPAPI")
    p_sec.set_defaults(func=_cmd_secrets)

    p_aud = sub.add_parser("audit", parents=[shared_state], help="Verify HMAC tamper-evident control audit ledger")
    p_aud.add_argument("audit_action", choices=("verify",))
    p_aud.set_defaults(func=_cmd_audit)

    p_smr = sub.add_parser("smriti", parents=[shared_state], help="Build or query local hybrid BM25+trigram memory under SmritiGateway")
    p_smr.add_argument("smriti_action", choices=("index", "search", "index-recent", "search-authorized"))
    p_smr.add_argument("--chat-jid", default="")
    p_smr.add_argument("--query", default="")
    p_smr.add_argument("--limit", type=int, default=20)
    p_smr.set_defaults(func=_cmd_smriti)

    return parser


def _configure_utf8_stdio() -> None:
    """Ensure UTF-8 CLI output on Windows consoles where default encoding is cp1252."""
    for stream in (sys.stdout, sys.stderr):
        reconfig = getattr(stream, "reconfigure", None)
        if callable(reconfig):
            try:
                reconfig(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    return int(args.func(args))


def mcp_main(argv: list[str] | None = None) -> int:
    """Direct entrypoint for `bob-whatsapp-mcp` (defaults to `serve` when run by MCP hosts)."""
    raw = list(sys.argv[1:] if argv is None else argv)
    known = {"init", "pair", "onboard", "up", "serve", "setup", "doctor", "service", "backup", "restore", "import-export", "unify-lid", "tools", "secrets", "audit", "smriti", "-h", "--help", "--version"}
    if not raw or raw[0] not in known:
        raw = ["serve", *raw]
    return main(raw)


if __name__ == "__main__":
    raise SystemExit(main())
