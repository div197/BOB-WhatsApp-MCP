$ErrorActionPreference = "Stop"

Write-Host "==> BOB WhatsApp MCP Installer (Windows)"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $ScriptDir
$RepoUrl = if ($env:BOB_WHATSAPP_REPO) { $env:BOB_WHATSAPP_REPO } else { "https://github.com/div197/BOB-WhatsApp-MCP.git" }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv (Astral Python package runner)..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $env:Path = "$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin;$env:Path"
}

$BridgeMod = Join-Path $RootDir "bridge\go.mod"
if ((Test-Path $BridgeMod) -and (Get-Command go -ErrorAction SilentlyContinue)) {
    Write-Host "==> Building pure-Go WhatsApp bridge (CGO_ENABLED=0)..."
    $OutBin = Join-Path $RootDir "src\bob_whatsapp_mcp\bin\bob-whatsapp-bridge.exe"
    Push-Location (Join-Path $RootDir "bridge")
    try {
        $env:CGO_ENABLED = "0"
        go build -ldflags="-s -w" -o $OutBin .
        if ($LASTEXITCODE -ne 0) { throw "go build failed" }
    } finally {
        Pop-Location
    }
    Write-Host "==> Installing bob-whatsapp-mcp from local checkout..."
    uv tool install --force --editable $RootDir
} else {
    Write-Host "==> Installing bob-whatsapp-mcp package..."
    uv tool install --force bob-whatsapp-mcp
    if ($LASTEXITCODE -ne 0) {
        uv tool install --force "git+$RepoUrl"
    }
}

Write-Host ""
Write-Host "Installation complete!"
Write-Host "Next steps:"
Write-Host "  1. bob-whatsapp pair --web      # Scan QR in browser/terminal, or pass --phone <E164>"
Write-Host "  2. bob-whatsapp setup --client claude-desktop   # or antigravity, codex, cursor, vscode"
Write-Host "  3. bob-whatsapp doctor"
