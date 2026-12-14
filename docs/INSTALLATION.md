# Installation & Onboarding Guide

## Supported Platforms

**BOB WhatsApp MCP** runs natively on:
- **macOS** (Apple Silicon `arm64` & Intel `x86_64`) — `launchd` optional service + automatic ad-hoc binary staging
- **Windows** (`amd64` & `arm64`) — Task Scheduler optional service + pure-Go SQLite (`CGO_ENABLED=0`, zero C compiler required)
- **Linux** (`amd64` & `arm64`) — `systemd --user` optional service
- **Docker** (`linux/amd64` & `linux/arm64`) — `stdio` or `streamable-http`

## Prerequisites

- **From prebuilt release / wheel**: Python 3.11+ or `uv` only (the Go bridge binary is bundled inside each platform wheel).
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

Both installers automatically install `uv` if missing, call `uv tool update-shell`, build/install `bob-whatsapp-mcp`, and tell you the exact executable path if your current shell needs a restart to pick up `~/.local/bin`.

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

Runtime databases (`whatsapp.db`, `messages.db`, `control.db`), tokens (`bridge.token`), audit keys (`audit.key`), and backups stay separated from source checkouts under your OS-native app data folder (overridable via `BOB_WHATSAPP_HOME`):

- **macOS**: `~/Library/Application Support/bob-whatsapp-mcp`
- **Windows**: `%LOCALAPPDATA%\bob-whatsapp-mcp`
- **Linux**: `$XDG_STATE_HOME/bob-whatsapp-mcp` (or `~/.local/state/bob-whatsapp-mcp`)

## One-Command Guided Onboarding

After installation, run:
```sh
bob-whatsapp onboard
```

This guided flow:
1. Initializes owner policy, HMAC audit chain, and private tokens.
2. Stages and verifies the platform bridge binary under `<state_dir>/bridge/`.
3. Checks whether `whatsapp.db` holds a valid linked device and launches pairing if needed.
4. Auto-detects installed AI hosts (`antigravity`, `claude-code`, `claude-desktop`, `codex`, `gemini`, `cursor`, `windsurf`) and registers `bob-whatsapp-mcp` (use `--client claude-desktop` or `--toolset progressive` to customize).
5. Reports next actions cleanly (`--non-interactive` skips QR prompts when automating).

## How QR Scanning & Phone Pairing Work

On your phone, open **WhatsApp → Settings → Linked Devices → Link a device**:

```sh
bob-whatsapp pair                          # Opens localhost PNG QR + terminal QR (desktop)
bob-whatsapp pair --no-web                 # Terminal QR only
bob-whatsapp pair --phone "+1 555 123 4567" # 8-digit numeric code (SSH / Docker / headless)
bob-whatsapp pair --relink                 # Safely archive old session and link a new device
```

What happens under the hood:
- **Browser PNG QR Server (`--web`, automatic on desktop terminals)**: Starts an ephemeral HTTP listener on `127.0.0.1:0` and opens it in your default browser (disable with `--no-web` or `BOB_WHATSAPP_NO_BROWSER=1`). Inline JS polls `/qr/status` every `500ms`, swaps `/qr.png` only when WhatsApp rotates the QR token (so mobile cameras never lose focus from full-page reloads), and displays **"WhatsApp Linked Successfully"** before shutting down.
- **Phone Pairing Code (`--phone`)**: Accepts `+`, spaces, dashes, and parentheses cleanly (`+91 98765-43210` normalizes automatically) and prints the 8-digit pairing code to enter inside WhatsApp → *Link with phone number instead*.
- **Safe Session Detection**: `bob-whatsapp` verifies an actual linked device row in `whatsmeow_device`, not merely file existence. If a previous scan timed out or was interrupted with Ctrl-C, re-running `bob-whatsapp pair` cleanly resumes pairing instead of thinking an empty database is paired.

## How AI Clients Load BOB WhatsApp MCP

```sh
bob-whatsapp setup --client antigravity
# Supported: antigravity, claude-code, claude-desktop, codex, gemini, cursor, windsurf, vscode, all
```

Pass `--toolset core` (default, 30 tools), `--toolset progressive` (14 tools with lazy catalog discovery), `--toolset social` (92 tools), `--toolset orchestrator` (63 tools), or `--toolset full` (127 tools).

- **Default Sidecar Mode (`--auto-bridge`)**: `setup` resolves the full binary path to `bob-whatsapp-mcp` (critical for macOS/Windows GUI apps whose Finder/Desktop `PATH` omits `~/.local/bin`; Antigravity prefers `~/.gemini/antigravity/mcp_config.json` when present). On startup, `bob-whatsapp-mcp` acquires an interprocess launch lock (`bridge.launch.lock`), stages the bridge binary onto a fresh executable (and on macOS Apple Silicon, ad-hoc codesigned) inode under `<state_dir>/bridge/`, verifies an active linked identity in `whatsapp.db`, attaches to an already-running bridge or starts a loopback sidecar, and maintains a self-healing SSE subscription loop into MCP `subscriptions/listen`. Set `BOB_WHATSAPP_USE_UDS=1` on macOS/Linux to additionally enable `0600` Unix domain socket IPC + bridge-owned `/api/reads/*`.
- **24/7 Background Service**: Run `bob-whatsapp service install` to install a native `launchd` agent (macOS), `systemd --user` service (Linux), or battery-safe Task Scheduler job (Windows). Service/sidecar logs auto-rotate above `10 MiB` (`*.log.1`). If secrets are sealed (`bob-whatsapp secrets seal`), service definitions delegate startup cleanly through `bob-whatsapp up` so tokens are fetched from Keychain/DPAPI/Secret Service at runtime rather than embedded in service files.
- **Docker Streamable HTTP**: Pair once inside the named `/data` volume before starting the compose stack:
  ```sh
  docker compose run --rm -it bob-whatsapp-mcp pair --no-web   # or --phone "+1 555 123 4567"
  BOB_WHATSAPP_HTTP_TOKEN="replace-with-strong-secret" docker compose up -d
  ```
- **Pre-Pairing & Transient Disconnect Protection**: If you open your AI client before pairing, the MCP server still loads cleanly and `get_runtime_health` / `whatsapp://status` returns `"action_required": "pair_required"`. Once paired, transient disconnects or upstream Meta server errors (e.g. `500/biz vname fetch error`) report `"action_required": "bridge_connecting"` rather than telling you to re-link—only run `bob-whatsapp pair --relink` if `"logged_out": true` (`"relink_required"`).

## Troubleshooting Onboarding

- **`bob-whatsapp: command not found` right after install**: Restart your terminal (or run `export PATH="$HOME/.local/bin:$PATH"` on macOS/Linux, `$env:Path += ";$env:USERPROFILE\.local\bin"` in PowerShell) so `uv tool update-shell` takes effect.
- **Port `8080` already in use by another app or legacy WhatsApp bridge**: BOB automatically verifies bridge `store_id` + bearer-protected `/api/bridge-identity` before attaching—never hijacking unrelated services on `:8080`—and selects the next free loopback port (`18080+`) cleanly when default `--port` is omitted.
- **Side-by-side isolated testing (`--state-dir`)**: Pass `--state-dir /path/to/test-state` (and optional `--server-name bob-whatsapp-test`) to `bob-whatsapp onboard` or `bob-whatsapp setup`. Non-default `--state-dir` is preserved automatically inside the generated MCP client entry.
- **Terminal QR looks garbled or skewed**: Terminal half-block characters (`▀▄█`) require UTF-8/monospace support. Run `bob-whatsapp pair --web` for the crisp browser PNG QR or `bob-whatsapp pair --phone <number>` for an 8-digit code.
- **Multiple bridge windows / `stream_replaced` warning**: WhatsApp only permits one active daemon per `whatsapp.db` store. Use a single background `bob-whatsapp service install` OR let `--auto-bridge` share one daemon cleanly across multiple IDE windows via `bridge.runtime.json`.
- **Transient disconnect vs. logged-out (`500/biz vname fetch error`)**: If `get_runtime_health` shows `"paired": true` and `"logged_out": false`, do **not** run `bob-whatsapp pair --relink` or unlink your phone; the bridge reconnects automatically once WhatsApp's servers recover.
- **Linux headless server stops syncing after SSH logout**: Enable systemd lingering once: `sudo loginctl enable-linger "$USER"`.

## Verify

```sh
bob-whatsapp doctor
uv run python scripts/verify-all.py
uv run python scripts/build-wheels.py --out dist/test --sdist --verify
```

See [Resilience & Murphy Hardening](RESILIENCE.md) for the chaos/stress suite (`tests/test_murphy_resilience.py`) and cross-platform failure-mode catalog.

Optional cross-OS container verification from macOS/Linux (requires Docker / OrbStack):

```sh
# Linux multi-arch container smoke test (arm64 + amd64)
docker build --platform linux/arm64 -t bob-whatsapp-mcp:test-arm64 . && docker run --rm bob-whatsapp-mcp:test-arm64 doctor
docker build --platform linux/amd64 -t bob-whatsapp-mcp:test-amd64 . && docker run --rm bob-whatsapp-mcp:test-amd64 doctor

# Real Windows Python 3.12 runtime check under Wine (tobix/pywine:3.12)
docker run --rm --platform linux/amd64 -v "$PWD:/src:ro" tobix/pywine:3.12 sh -c 'cp -r /src /tmp/bob && cd /tmp/bob && wine python -m pip install --no-cache-dir --quiet . && wine python tests/test_backup_restore.py && wine python tests/test_bridge_manager_and_http.py && wine python tests/test_mcp_agent_tools.py'
```

*(Full kernel testing for Windows DPAPI, Task Scheduler, Defender SmartScreen, and native `bob-whatsapp-bridge.exe` execution requires a real Windows host or a Windows 11 ARM64 VM via `utmapp/UTM` + `TuringSoftware/CrystalFetch` on Apple Silicon.)*
