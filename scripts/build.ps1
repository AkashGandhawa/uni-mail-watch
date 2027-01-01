<#
.SYNOPSIS
    Builds the Uni Mail Watch GUI/tray app and the background worker executable.

.DESCRIPTION
    Runs the two PyInstaller onedir builds with the app icon and read-only data
    files bundled. Results are written to dist\UniMailWatch and
    dist\uni-mail-worker.
#>

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$pyInstaller = Join-Path $repoRoot ".venv\Scripts\pyinstaller.exe"

if (-not (Test-Path -LiteralPath $pyInstaller -PathType Leaf)) {
    throw "PyInstaller not found at $pyInstaller. Install requirements-dev.txt first."
}

Push-Location $repoRoot
try {
    Write-Host "Building UniMailWatch (GUI / Tray)..." -ForegroundColor Cyan
    & $pyInstaller `
        --noconfirm --onedir --windowed `
        --name UniMailWatch `
        --icon "assets\app_icon.ico" `
        --add-data "assets\app_icon.ico;assets" `
        --add-data "assets\app_icon.png;assets" `
        --add-data "rules.example.json;." `
        --add-data ".env.example;." `
        --collect-all customtkinter `
        gui.py
    if ($LASTEXITCODE -ne 0) { throw "UniMailWatch build failed ($LASTEXITCODE)." }

    Write-Host "Building uni-mail-worker (Background worker)..." -ForegroundColor Cyan
    & $pyInstaller `
        --noconfirm --onedir --noconsole `
        --name uni-mail-worker `
        --icon "assets\app_icon.ico" `
        --add-data "rules.example.json;." `
        --add-data ".env.example;." `
        main.py
    if ($LASTEXITCODE -ne 0) { throw "uni-mail-worker build failed ($LASTEXITCODE)." }

    Write-Host ""
    Write-Host "Build complete." -ForegroundColor Green
    Write-Host "  GUI:    dist\UniMailWatch\UniMailWatch.exe"
    Write-Host "  Worker: dist\uni-mail-worker\uni-mail-worker.exe"
}
finally {
    Pop-Location
}
