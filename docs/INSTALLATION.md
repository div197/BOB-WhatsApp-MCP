# Installation Guide

## Supported Platforms

**BOB WhatsApp MCP** runs natively on:
- **macOS** (Apple Silicon `arm64` & Intel `x86_64`) — `launchd` optional service
- **Windows** (`amd64` & `arm64`) — Task Scheduler optional service + pure-Go SQLite (`CGO_ENABLED=0`, zero C compiler required)
- **Linux** (`amd64` & `arm64`) — `systemd --user` optional service
- **Docker** (`linux/amd64` & `linux/arm64`) — `stdio` or `streamable-http`

## Prerequisites

- **From prebuilt release / wheel**: Python 3.11+ or `uv` only (Go bridge binary is bundled in platform wheels).
- **From source checkout**: Python 3.11+, `uv`, and Go 1.26+.
- **Optional**: `ffmpeg` if transcoding `.mp3`/`.wav`/`.m4a` to WhatsApp voice notes (`.ogg`/Opus files pass through directly without `ffmpeg`).

## Install

### macOS & Linux
```sh
curl -fsSL https://raw.githubusercontent.com/div197/BOB-WhatsApp-MCP/main/scripts/install.sh | bash
```

### Windows (PowerShell)
```powershell
irm https://raw.githubusercontent.com/div197/BOB-WhatsApp-MCP/main/scripts/install.ps1 | iex
```

### Local Source Build
```sh
CGO_ENABLED=0 go build -ldflags="-s -w" -o src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge ./bridge
uv tool install --editable .
```

On Windows PowerShell (from source):
```powershell
$env:CGO_ENABLED = "0"
go build -ldflags="-s -w" -o src\bob_whatsapp_mcp\bin\bob-whatsapp-bridge.exe .\bridge
uv tool install --editable .
```

## Runtime State Locations

Runtime databases (`whatsapp.db`, `messages.db`), tokens (`bridge.token`), audit keys (`audit.key`), and backups stay separated from source checkouts under your OS-native app data folder (overridable via `BOB_WHATSAPP_HOME`):

- **macOS**: `~/Library/Application Support/bob-whatsapp-mcp`
- **Windows**: `%LOCALAPPDATA%\bob-whatsapp-mcp`
- **Linux**: `$XDG_STATE_HOME/bob-whatsapp-mcp` (or `~/.local/share/...` / `~/.local/state/bob-whatsapp-mcp`)

## First-Time WhatsApp Pairing

Link once using terminal QR, localhost browser PNG QR (`--web`), or 8-digit phone-number pairing code:

```sh
bob-whatsapp pair                  # Terminal QR
bob-whatsapp pair --web            # Localhost 127.0.0.1 QR webpage
bob-whatsapp pair --phone 15551234567
```

On your phone, open **WhatsApp → Settings → Linked Devices → Link a device** and scan or enter the pairing code.

## Register Your AI Client

```sh
bob-whatsapp setup --client antigravity
# Supported: antigravity, claude-code, claude-desktop, codex, gemini, cursor, windsurf, vscode, all
```

Pass `--toolset core` (default, 28 tools), `--toolset progressive` (12 tools with lazy catalog discovery), `--toolset social` (90 tools), `--toolset orchestrator` (61 tools), or `--toolset full` (125 tools).

## Sidecar Mode vs. 24/7 Background Service

- **Default Sidecar Mode (`--auto-bridge`)**: Configured automatically by `bob-whatsapp setup`. Whenever your AI agent connects, `bob-whatsapp-mcp` attaches to a running bridge or starts a paired bridge sidecar automatically on a free loopback port.
- **24/7 Background Service**: Run `bob-whatsapp service install` to install a native `launchd` agent (macOS), `systemd --user` service (Linux), or Task Scheduler job (Windows).

## Verify

```sh
bob-whatsapp doctor
uv run python scripts/verify-all.py
```
