<#
.SYNOPSIS
    Launches the Uni Mail Watch tray/GUI with no console window.

.DESCRIPTION
    Starts tray.py using .venv\Scripts\pythonw.exe (falls back to pythonw on PATH).
    The window is hidden so no background console remains.
#>

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $repoRoot ".venv\Scripts\pythonw.exe"
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $cmd) {
        $pythonw = $cmd.Source
    } else {
        throw "pythonw.exe not found. Create .venv or install Python on PATH."
    }
}

$trayScript = Join-Path $repoRoot "tray.py"
if (-not (Test-Path -LiteralPath $trayScript -PathType Leaf)) {
    throw "Tray script not found: $trayScript"
}

Start-Process -FilePath $pythonw -ArgumentList @($trayScript) -WorkingDirectory $repoRoot -WindowStyle Hidden
