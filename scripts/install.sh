#!/usr/bin/env bash
set -euo pipefail

# BOB WhatsApp MCP — Universal macOS & Linux Installer
REPO_URL="${BOB_WHATSAPP_REPO:-https://github.com/div197/BOB-WhatsApp-MCP.git}"
REPO_SLUG="${BOB_WHATSAPP_REPO_SLUG:-div197/BOB-WhatsApp-MCP}"
RELEASE_VERSION="${BOB_WHATSAPP_VERSION:-0.1.0}"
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
  echo "==> Resolving prebuilt release wheel (no Go toolchain required)..."
  OS_NAME="$(uname -s | tr '[:upper:]' '[:lower:]')"
  ARCH_NAME="$(uname -m)"
  WHEEL_NEEDLE=""
  if [[ "$OS_NAME" == "darwin" && "$ARCH_NAME" == "arm64" ]]; then
    WHEEL_NEEDLE="macosx_11_0_arm64.whl"
  elif [[ "$OS_NAME" == "darwin" && ( "$ARCH_NAME" == "x86_64" || "$ARCH_NAME" == "amd64" ) ]]; then
    WHEEL_NEEDLE="macosx_10_15_x86_64.whl"
  elif [[ "$OS_NAME" == "linux" && ( "$ARCH_NAME" == "x86_64" || "$ARCH_NAME" == "amd64" ) ]]; then
    WHEEL_NEEDLE="x86_64.whl"
  elif [[ "$OS_NAME" == "linux" && ( "$ARCH_NAME" == "aarch64" || "$ARCH_NAME" == "arm64" ) ]]; then
    WHEEL_NEEDLE="aarch64.whl"
  fi
  INSTALLED_PREBUILT=0
  if [[ -n "$WHEEL_NEEDLE" ]]; then
    TMP_REL="$(mktemp -d)"
    trap 'rm -rf "$TMP_REL"' EXIT
    RELEASE_BASE="https://github.com/${REPO_SLUG}/releases/download/v${RELEASE_VERSION}"
    if curl -fsSL "${RELEASE_BASE}/CHECKSUMS.txt" -o "$TMP_REL/CHECKSUMS.txt" 2>/dev/null; then
      MATCH_LINE="$(awk -v needle="$WHEEL_NEEDLE" '$2 ~ needle "$" && $2 !~ /^binaries\// {print; exit}' "$TMP_REL/CHECKSUMS.txt")"
      if [[ -n "$MATCH_LINE" ]]; then
        EXPECTED_SHA="$(awk '{print $1}' <<<"$MATCH_LINE")"
        REL_WHEEL="$(awk '{print $2}' <<<"$MATCH_LINE")"
        WHEEL_OUT="$TMP_REL/$(basename "$REL_WHEEL")"
        echo "==> Downloading verified release wheel $(basename "$REL_WHEEL")..."
        if curl -fsSL "${RELEASE_BASE}/$(basename "$REL_WHEEL")" -o "$WHEEL_OUT"; then
          if command -v sha256sum >/dev/null 2>&1; then
            echo "$EXPECTED_SHA  $WHEEL_OUT" | sha256sum -c -
          elif command -v shasum >/dev/null 2>&1; then
            echo "$EXPECTED_SHA  $WHEEL_OUT" | shasum -a 256 -c -
          fi
          uv tool install --force "$WHEEL_OUT"
          INSTALLED_PREBUILT=1
        fi
      fi
    fi
  fi
  if [[ "$INSTALLED_PREBUILT" -eq 0 ]]; then
    echo "==> Falling back to PyPI wheel installation..."
    if ! uv tool install --force bob-whatsapp-mcp; then
      echo "Prebuilt GitHub Release/PyPI wheel unavailable; install Go 1.26+ and Git to build from $REPO_URL cleanly, or use Docker." >&2
      exit 1
    fi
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
