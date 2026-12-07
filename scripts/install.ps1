$ErrorActionPreference = "Stop"

Write-Host "==> BOB WhatsApp MCP Installer (Windows)"

$RepoUrl = if ($env:BOB_WHATSAPP_REPO) { $env:BOB_WHATSAPP_REPO } else { "https://github.com/div197/BOB-WhatsApp-MCP.git" }
$RootDir = ""
$ScriptPath = $MyInvocation.MyCommand.Path
if ($ScriptPath -and (Test-Path $ScriptPath)) {
    $ScriptDir = Split-Path -Parent $ScriptPath
    $CandidateRoot = Split-Path -Parent $ScriptDir
    if (Test-Path (Join-Path $CandidateRoot "bridge\go.mod")) {
        $RootDir = $CandidateRoot
    }
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv (Astral Python package runner)..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $env:Path = "$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin;$env:Path"
}
try { uv tool update-shell 2>$null | Out-Null } catch {}

if ($RootDir -and (Get-Command go -ErrorAction SilentlyContinue)) {
    Write-Host "==> Building pure-Go WhatsApp bridge (CGO_ENABLED=0)..."
    $OutBin = Join-Path $RootDir "src\bob_whatsapp_mcp\bin\bob-whatsapp-bridge.exe"
    Push-Location (Join-Path $RootDir "bridge")
    try {
        $env:CGO_ENABLED = "0"
        go build -trimpath -ldflags="-s -w" -o $OutBin .
        if ($LASTEXITCODE -ne 0) { throw "go build failed" }
    } finally {
        Pop-Location
    }
    Write-Host "==> Installing bob-whatsapp-mcp from local checkout..."
    uv tool install --force --editable $RootDir
    if ($LASTEXITCODE -ne 0) { throw "uv tool install failed" }
} elseif ($env:BOB_WHATSAPP_WHEEL_URL) {
    $TempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("bob-wa-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $TempRoot | Out-Null
    try {
        $WheelFile = Join-Path $TempRoot "bob_whatsapp_mcp.whl"
        Write-Host "==> Downloading verified platform wheel..."
        Invoke-WebRequest -Uri $env:BOB_WHATSAPP_WHEEL_URL -OutFile $WheelFile
        if ($env:BOB_WHATSAPP_WHEEL_SHA256) {
            $ActualHash = (Get-FileHash -Path $WheelFile -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($ActualHash -ne $env:BOB_WHATSAPP_WHEEL_SHA256.ToLowerInvariant()) {
                throw "Wheel SHA-256 mismatch: expected $($env:BOB_WHATSAPP_WHEEL_SHA256), got $ActualHash"
            }
        }
        uv tool install --force $WheelFile
        if ($LASTEXITCODE -ne 0) { throw "uv tool install failed" }
    } finally {
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $TempRoot
    }
} elseif ((Get-Command git -ErrorAction SilentlyContinue) -and (Get-Command go -ErrorAction SilentlyContinue)) {
    $TempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("bob-wa-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $TempRoot | Out-Null
    try {
        Write-Host "==> Cloning repository and building pure-Go WhatsApp bridge..."
        $RepoDir = Join-Path $TempRoot "repo"
        git clone --depth 1 $RepoUrl $RepoDir
        if ($LASTEXITCODE -ne 0) { throw "git clone failed" }
        $OutBin = Join-Path $RepoDir "src\bob_whatsapp_mcp\bin\bob-whatsapp-bridge.exe"
        Push-Location (Join-Path $RepoDir "bridge")
        try {
            $env:CGO_ENABLED = "0"
            go build -trimpath -ldflags="-s -w" -o $OutBin .
            if ($LASTEXITCODE -ne 0) { throw "go build failed" }
        } finally {
            Pop-Location
        }
        Write-Host "==> Installing bob-whatsapp-mcp with bundled bridge binary..."
        uv tool install --force $RepoDir
        if ($LASTEXITCODE -ne 0) { throw "uv tool install failed" }
    } finally {
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $TempRoot
    }
} else {
    Write-Host "==> Installing bob-whatsapp-mcp package (prebuilt wheel path)..."
    uv tool install --force bob-whatsapp-mcp
    if ($LASTEXITCODE -ne 0) {
        throw "Prebuilt PyPI wheel unavailable; install Go 1.26+ and Git to build from $RepoUrl cleanly, or use Docker."
    }
}

Write-Host ""
Write-Host "Installation complete!"
$BobCmd = "bob-whatsapp"
if (-not (Get-Command bob-whatsapp -ErrorAction SilentlyContinue)) {
    $LocalExe = Join-Path $env:USERPROFILE ".local\bin\bob-whatsapp.exe"
    if (Test-Path $LocalExe) {
        $BobCmd = $LocalExe
        Write-Host "Note: Restart your PowerShell/Terminal window so PATH reloads, or run `$LocalExe` directly."
    }
}
Write-Host "Next steps:"
Write-Host "  1. $BobCmd onboard            # 1-command guided WhatsApp QR/browser/phone linking + client setup"
Write-Host "  Or run individual steps:"
Write-Host "     $BobCmd pair               # Browser PNG QR + terminal QR, or pass --phone <E164>"
Write-Host "     $BobCmd setup --client claude-desktop   # or antigravity, codex, cursor, vscode, gemini, windsurf"
Write-Host "     $BobCmd doctor             # Verify binary, pairing, bridge, and health"
