$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch {}

Write-Host "==> BOB WhatsApp MCP Installer (Windows)"

$RepoUrl = if ($env:BOB_WHATSAPP_REPO) { $env:BOB_WHATSAPP_REPO } else { "https://github.com/div197/BOB-WhatsApp-MCP.git" }
$RepoSlug = if ($env:BOB_WHATSAPP_REPO_SLUG) { $env:BOB_WHATSAPP_REPO_SLUG } else { "div197/BOB-WhatsApp-MCP" }
$ReleaseVersion = if ($env:BOB_WHATSAPP_VERSION) { $env:BOB_WHATSAPP_VERSION } else { "0.1.0" }
$RootDir = ""
$ScriptPath = $MyInvocation.MyCommand.Path
if ($ScriptPath -and (Test-Path $ScriptPath)) {
    $ScriptDir = Split-Path -Parent $ScriptPath
    $CandidateRoot = Split-Path -Parent $ScriptDir
    if (Test-Path (Join-Path $CandidateRoot "bridge\go.mod")) {
        $RootDir = $CandidateRoot
    }
}

function Get-WindowsWheelNeedle {
    $Arch = ""
    try {
        $Arch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
    } catch {
        $Arch = "$($env:PROCESSOR_ARCHITECTURE)".ToLowerInvariant()
    }
    if ($Arch -eq "arm64") { return "win_arm64.whl" }
    return "win_amd64.whl"
}

function Try-PrebuiltWheel {
    $WheelNeedle = Get-WindowsWheelNeedle
    $TempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("bob-wa-rel-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $TempRoot | Out-Null
    Write-Host "==> Resolving prebuilt v$ReleaseVersion release wheel..."
    try {
        $ReleaseBase = "https://github.com/$RepoSlug/releases/download/v$ReleaseVersion"
        $ChecksumsFile = Join-Path $TempRoot "CHECKSUMS.txt"
        Invoke-WebRequest -UseBasicParsing -Uri "$ReleaseBase/CHECKSUMS.txt" -OutFile $ChecksumsFile -TimeoutSec 30 -ErrorAction Stop
        $MatchLine = Get-Content $ChecksumsFile | Where-Object { $_ -match "$WheelNeedle$" -and $_ -notmatch "^[0-9a-f]+\s+binaries/" } | Select-Object -First 1
        if ($MatchLine) {
            $Parts = $MatchLine -split "\s+", 2
            $ExpectedSha = $Parts[0].Trim().ToLowerInvariant()
            $WheelName = [System.IO.Path]::GetFileName($Parts[1].Trim())
            $WheelOut = Join-Path $TempRoot $WheelName
            Write-Host "==> Downloading verified release wheel $WheelName..."
            Invoke-WebRequest -UseBasicParsing -Uri "$ReleaseBase/$WheelName" -OutFile $WheelOut -TimeoutSec 180 -ErrorAction Stop
            $ActualSha = (Get-FileHash -Path $WheelOut -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($ActualSha -ne $ExpectedSha) {
                throw "Release wheel SHA-256 mismatch: expected $ExpectedSha, got $ActualSha"
            }
            uv tool install --force $WheelOut
            if ($LASTEXITCODE -eq 0) { return $true }
        }
    } catch {
        Write-Host "Prebuilt GitHub Release wheel unavailable ($($_.Exception.Message))."
    } finally {
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $TempRoot
    }
    return $false
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv (Astral Python package runner)..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $env:Path = "$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin;$env:LOCALAPPDATA\Programs\uv;$env:LOCALAPPDATA\Microsoft\WinGet\Links;$env:Path"
}
try { uv tool update-shell 2>$null | Out-Null } catch {}

if ($env:BOB_WHATSAPP_WHEEL_URL) {
    $TempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("bob-wa-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $TempRoot | Out-Null
    try {
        $WheelFile = Join-Path $TempRoot "bob_whatsapp_mcp.whl"
        Write-Host "==> Downloading verified platform wheel..."
        Invoke-WebRequest -UseBasicParsing -Uri $env:BOB_WHATSAPP_WHEEL_URL -OutFile $WheelFile -TimeoutSec 180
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
} elseif ($RootDir -and (Get-Command go -ErrorAction SilentlyContinue)) {
    Write-Host "==> Building pure-Go WhatsApp bridge (CGO_ENABLED=0)..."
    $OutBin = Join-Path $RootDir "src\bob_whatsapp_mcp\bin\bob-whatsapp-bridge.exe"
    Push-Location (Join-Path $RootDir "bridge")
    try {
        $env:CGO_ENABLED = "0"
        if (-not $env:GOTOOLCHAIN) { $env:GOTOOLCHAIN = "auto" }
        go build -trimpath -ldflags="-s -w" -o $OutBin .
        if ($LASTEXITCODE -ne 0) { throw "go build failed" }
    } finally {
        Pop-Location
    }
    Write-Host "==> Installing bob-whatsapp-mcp from local checkout..."
    uv tool install --force --editable $RootDir
    if ($LASTEXITCODE -ne 0) { throw "uv tool install failed" }
} elseif ($RootDir -and (Test-Path (Join-Path $RootDir "src\bob_whatsapp_mcp\bin\bob-whatsapp-bridge.exe"))) {
    Write-Host "==> Installing bob-whatsapp-mcp from local checkout with prebuilt bridge..."
    uv tool install --force --editable $RootDir
    if ($LASTEXITCODE -ne 0) { throw "uv tool install failed" }
} elseif (Try-PrebuiltWheel) {
    Write-Host "==> Installed verified release wheel."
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
            if (-not $env:GOTOOLCHAIN) { $env:GOTOOLCHAIN = "auto" }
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
    Write-Host "==> Falling back to PyPI wheel installation..."
    uv tool install --force bob-whatsapp-mcp
    if ($LASTEXITCODE -ne 0) {
        throw "Prebuilt GitHub Release/PyPI wheel unavailable; install Go 1.26+ and Git to build from $RepoUrl cleanly, or use Docker."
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
