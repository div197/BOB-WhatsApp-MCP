#!/usr/bin/env bash
set -euo pipefail

# BOB WhatsApp MCP — Universal macOS & Linux Installer
REPO_URL="${BOB_WHATSAPP_REPO:-https://github.com/div197/BOB-WhatsApp-MCP.git}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

echo "==> BOB WhatsApp MCP Installer (macOS / Linux)"

if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv (Astral Python package runner)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi

if [[ -f "$ROOT_DIR/bridge/go.mod" ]] && command -v go >/dev/null 2>&1; then
  echo "==> Building pure-Go WhatsApp bridge (CGO_ENABLED=0)..."
  (
    cd "$ROOT_DIR/bridge"
    CGO_ENABLED=0 go build -ldflags="-s -w" -o "$ROOT_DIR/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge" .
  )
  chmod +x "$ROOT_DIR/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge"
  echo "==> Installing bob-whatsapp-mcp from local checkout..."
  uv tool install --force --editable "$ROOT_DIR"
else
  echo "==> Installing bob-whatsapp-mcp package..."
  uv tool install --force bob-whatsapp-mcp || uv tool install --force "git+$REPO_URL"
fi

echo
echo "Installation complete!"
echo "Next steps:"
echo "  1. bob-whatsapp pair            # Scan QR code or pass --phone <E164> / --web"
echo "  2. bob-whatsapp setup --client claude-code   # or antigravity, codex, cursor, vscode, claude-desktop"
echo "  3. bob-whatsapp doctor          # Verify installation and bridge health"
