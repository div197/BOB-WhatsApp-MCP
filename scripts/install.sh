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

verify_sha256() {
  local expected="$1"
  local target_file="$2"
  if command -v sha256sum >/dev/null 2>&1; then
    echo "${expected}  ${target_file}" | sha256sum -c -
  elif command -v shasum >/dev/null 2>&1; then
    echo "${expected}  ${target_file}" | shasum -a 256 -c -
  elif command -v python3 >/dev/null 2>&1; then
    python3 - "$expected" "$target_file" <<'PY'
import hashlib, sys
expected, path = sys.argv[1].strip().lower(), sys.argv[2]
actual = hashlib.sha256(open(path, "rb").read()).hexdigest().lower()
if actual != expected:
    raise SystemExit(f"SHA-256 mismatch for {path}: expected {expected}, got {actual}")
print(f"{path}: OK")
PY
  else
    echo "No SHA-256 verification utility found (sha256sum, shasum, or python3 required)" >&2
    return 1
  fi
}

try_prebuilt_wheel() {
  local os_name arch_name wheel_needle="" tmp_rel="" release_base="" match_line="" expected_sha="" rel_wheel="" wheel_out=""
  os_name="$(uname -s | tr '[:upper:]' '[:lower:]')"
  arch_name="$(uname -m)"
  if [[ "$os_name" == "darwin" && "$arch_name" == "arm64" ]]; then
    wheel_needle="macosx_11_0_arm64.whl"
  elif [[ "$os_name" == "darwin" && ( "$arch_name" == "x86_64" || "$arch_name" == "amd64" ) ]]; then
    wheel_needle="macosx_10_15_x86_64.whl"
  elif [[ "$os_name" == "linux" && ( "$arch_name" == "x86_64" || "$arch_name" == "amd64" ) ]]; then
    wheel_needle="x86_64.whl"
  elif [[ "$os_name" == "linux" && ( "$arch_name" == "aarch64" || "$arch_name" == "arm64" ) ]]; then
    wheel_needle="aarch64.whl"
  fi
  if [[ -z "$wheel_needle" ]]; then
    return 1
  fi
  echo "==> Resolving prebuilt v${RELEASE_VERSION} release wheel..."
  tmp_rel="$(mktemp -d)"
  release_base="https://github.com/${REPO_SLUG}/releases/download/v${RELEASE_VERSION}"
  if curl -fsSL --connect-timeout 15 --max-time 30 "${release_base}/CHECKSUMS.txt" -o "$tmp_rel/CHECKSUMS.txt" 2>/dev/null; then
    match_line="$(awk -v needle="$wheel_needle" '$2 ~ needle "$" && $2 !~ /^binaries\// {print; exit}' "$tmp_rel/CHECKSUMS.txt")"
    if [[ -n "$match_line" ]]; then
      expected_sha="$(awk '{print $1}' <<<"$match_line")"
      rel_wheel="$(awk '{print $2}' <<<"$match_line")"
      wheel_out="$tmp_rel/$(basename "$rel_wheel")"
      echo "==> Downloading verified release wheel $(basename "$rel_wheel")..."
      if curl -fsSL --connect-timeout 15 --max-time 180 "${release_base}/$(basename "$rel_wheel")" -o "$wheel_out"; then
        if verify_sha256 "$expected_sha" "$wheel_out" && uv tool install --force "$wheel_out"; then
          rm -rf "$tmp_rel"
          return 0
        fi
        rm -f "$wheel_out"
      fi
    fi
  fi
  rm -rf "$tmp_rel"
  return 1
}

echo "==> BOB WhatsApp MCP Installer (macOS / Linux)"

if ! command -v curl >/dev/null 2>&1; then
  echo "Error: curl is required to install BOB WhatsApp MCP. Install curl via your OS package manager and retry." >&2
  exit 1
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv (Astral Python package runner)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi
uv tool update-shell >/dev/null 2>&1 || true

if [[ -n "${BOB_WHATSAPP_WHEEL_URL:-}" ]]; then
  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "$TMP_DIR"' EXIT
  WHEEL_FILE="$TMP_DIR/bob_whatsapp_mcp.whl"
  echo "==> Downloading verified platform wheel..."
  curl -fsSL --connect-timeout 15 --max-time 180 "$BOB_WHATSAPP_WHEEL_URL" -o "$WHEEL_FILE"
  if [[ -n "${BOB_WHATSAPP_WHEEL_SHA256:-}" ]]; then
    verify_sha256 "$BOB_WHATSAPP_WHEEL_SHA256" "$WHEEL_FILE"
  fi
  uv tool install --force "$WHEEL_FILE"
elif [[ -n "$ROOT_DIR" ]] && command -v go >/dev/null 2>&1; then
  echo "==> Building pure-Go WhatsApp bridge (CGO_ENABLED=0)..."
  (
    cd "$ROOT_DIR/bridge"
    GOTOOLCHAIN="${GOTOOLCHAIN:-auto}" CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o "$ROOT_DIR/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge" .
  )
  chmod +x "$ROOT_DIR/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge"
  echo "==> Installing bob-whatsapp-mcp from local checkout..."
  uv tool install --force --editable "$ROOT_DIR"
elif [[ -n "$ROOT_DIR" && -x "$ROOT_DIR/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge" ]]; then
  echo "==> Installing bob-whatsapp-mcp from local checkout with prebuilt bridge..."
  uv tool install --force --editable "$ROOT_DIR"
elif try_prebuilt_wheel; then
  echo "==> Installed verified release wheel."
elif command -v git >/dev/null 2>&1 && command -v go >/dev/null 2>&1; then
  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "$TMP_DIR"' EXIT
  echo "==> Cloning repository and building pure-Go WhatsApp bridge..."
  git clone --depth 1 "$REPO_URL" "$TMP_DIR/repo"
  (
    cd "$TMP_DIR/repo/bridge"
    GOTOOLCHAIN="${GOTOOLCHAIN:-auto}" CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o "$TMP_DIR/repo/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge" .
  )
  chmod +x "$TMP_DIR/repo/src/bob_whatsapp_mcp/bin/bob-whatsapp-bridge"
  echo "==> Installing bob-whatsapp-mcp with bundled bridge binary..."
  uv tool install --force "$TMP_DIR/repo"
else
  echo "==> Falling back to PyPI wheel installation..."
  if ! uv tool install --force bob-whatsapp-mcp; then
    echo "Prebuilt GitHub Release/PyPI wheel unavailable; install Go 1.26+ and Git to build from $REPO_URL cleanly, or use Docker." >&2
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
