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
Write-Host "Next steps:"
Write-Host "  1. bob-whatsapp pair --web      # Scan QR in browser/terminal, or pass --phone <E164>"
Write-Host "  2. bob-whatsapp setup --client claude-desktop   # or antigravity, codex, cursor, vscode"
Write-Host "  3. bob-whatsapp doctor"
