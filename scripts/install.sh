#!/usr/bin/env bash
set -euo pipefail

# BOB WhatsApp MCP — Universal macOS & Linux Installer
REPO_URL="${BOB_WHATSAPP_REPO:-https://github.com/div197/BOB-WhatsApp-MCP.git}"
SCRIPT_PATH="${BASH_SOURCE[0]:-}"
ROOT_DIR=""
if [[ -n "$SCRIPT_PATH" && -f "$SCRIPT_PATH" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
  CANDIDATE_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
  if [[ -f "$CANDIDATE_ROOT/bridge/go.mod" ]]; then
    ROOT_DIR="$CANDIDATE_ROOT"
  fi
fi

echo "==> BOB WhatsApp MCP Installer (macOS / Linux)"

if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv (Astral Python package runner)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi
uv tool update-shell >/dev/null 2>&1 || true

if [[ -n "$ROOT_DIR" ]] && command -v go >/dev/null 2>&1; then
  echo "==> Building pure-Go WhatsApp bridge (CGO_ENABLED=0)..."
  (
    cd "$ROOT_DIR/bridge"
    CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o "$ROOT_DIR/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge" .
  )
  chmod +x "$ROOT_DIR/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge"
  echo "==> Installing bob-whatsapp-mcp from local checkout..."
  uv tool install --force --editable "$ROOT_DIR"
elif [[ -n "${BOB_WHATSAPP_WHEEL_URL:-}" ]]; then
  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "$TMP_DIR"' EXIT
  WHEEL_FILE="$TMP_DIR/bob_whatsapp_mcp.whl"
  echo "==> Downloading verified platform wheel..."
  curl -fsSL "$BOB_WHATSAPP_WHEEL_URL" -o "$WHEEL_FILE"
  if [[ -n "${BOB_WHATSAPP_WHEEL_SHA256:-}" ]]; then
    if command -v sha256sum >/dev/null 2>&1; then
      echo "$BOB_WHATSAPP_WHEEL_SHA256  $WHEEL_FILE" | sha256sum -c -
    elif command -v shasum >/dev/null 2>&1; then
      echo "$BOB_WHATSAPP_WHEEL_SHA256  $WHEEL_FILE" | shasum -a 256 -c -
    else
      echo "No SHA-256 verification utility found to check BOB_WHATSAPP_WHEEL_SHA256" >&2
      exit 1
    fi
  fi
  uv tool install --force "$WHEEL_FILE"
elif command -v git >/dev/null 2>&1 && command -v go >/dev/null 2>&1; then
  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "$TMP_DIR"' EXIT
  echo "==> Cloning repository and building pure-Go WhatsApp bridge..."
  git clone --depth 1 "$REPO_URL" "$TMP_DIR/repo"
  (
    cd "$TMP_DIR/repo/bridge"
    CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o "$TMP_DIR/repo/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge" .
  )
  chmod +x "$TMP_DIR/repo/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge"
  echo "==> Installing bob-whatsapp-mcp with bundled bridge binary..."
  uv tool install --force "$TMP_DIR/repo"
else
  echo "==> Installing bob-whatsapp-mcp package (prebuilt wheel path)..."
  if ! uv tool install --force bob-whatsapp-mcp; then
    echo "Prebuilt PyPI wheel unavailable; install Go 1.26+ and Git to build from $REPO_URL cleanly, or use Docker." >&2
    exit 1
  fi
fi

echo
echo "Installation complete!"
BOB_CMD="bob-whatsapp"
if ! command -v bob-whatsapp >/dev/null 2>&1 && [[ -x "$HOME/.local/bin/bob-whatsapp" ]]; then
  BOB_CMD="$HOME/.local/bin/bob-whatsapp"
  echo "Note: Open a new terminal (or run \`export PATH=\"\$HOME/.local/bin:\$PATH\"\`) before calling \`bob-whatsapp\` directly."
fi
echo "Next steps:"
echo "  1. $BOB_CMD onboard            # 1-command guided WhatsApp QR/browser/phone linking + client setup"
echo "  Or run individual steps:"
echo "     $BOB_CMD pair               # Terminal + browser QR, or --phone <E164> / --no-web"
echo "     $BOB_CMD setup --client claude-code   # or antigravity, codex, cursor, vscode, claude-desktop, gemini, windsurf"
echo "     $BOB_CMD doctor             # Verify binary, pairing, bridge, and client health"
