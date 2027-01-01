<#
.SYNOPSIS
    Removes the Uni Mail Watch scheduled task and optional GUI/tray shortcuts.

.DESCRIPTION
    Unregisters the Windows scheduled task (if present) and, by default, removes
    the optional Desktop and Startup shortcuts created by setup.ps1. Does not
    delete user data or config files (.env, rules.json, mail_state.db, digests/,
    logs/, or .venv/).

.PARAMETER TaskName
    Scheduled task name to remove. Default: UniMailWatch.

.PARAMETER KeepShortcuts
    When set, unregister only the scheduled task and leave shortcuts in place.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\unregister_task.ps1

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\unregister_task.ps1 -KeepShortcuts
#>

param(
    [string]$TaskName = "UniMailWatch",
    [switch]$KeepShortcuts
)

$ErrorActionPreference = "Stop"

$desktopShortcutPath = Join-Path ([Environment]::GetFolderPath("Desktop")) "Uni Mail Watch.lnk"
$startupShortcutPath = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup\Uni Mail Watch Tray.lnk"

# ---------------------------------------------------------------------------
# Scheduled task
# ---------------------------------------------------------------------------
$taskStatus = "NOT FOUND"
$existingTask = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -eq $existingTask) {
    Write-Host "Scheduled task '$TaskName' is not registered."
}
else {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    $taskStatus = "REMOVED"
    Write-Host "Removed scheduled task '$TaskName'."
}

# ---------------------------------------------------------------------------
# Optional GUI/tray shortcuts
# ---------------------------------------------------------------------------
$desktopStatus = "SKIPPED"
$startupStatus = "SKIPPED"

if (-not $KeepShortcuts.IsPresent) {
    if (Test-Path -LiteralPath $desktopShortcutPath -PathType Leaf) {
        Remove-Item -LiteralPath $desktopShortcutPath -Force
        $desktopStatus = "REMOVED"
        Write-Host "Removed Desktop shortcut: $desktopShortcutPath"
    }
    else {
        $desktopStatus = "NOT FOUND"
        Write-Host "Desktop shortcut not found: $desktopShortcutPath"
    }

    if (Test-Path -LiteralPath $startupShortcutPath -PathType Leaf) {
        Remove-Item -LiteralPath $startupShortcutPath -Force
        $startupStatus = "REMOVED"
        Write-Host "Removed Startup shortcut: $startupShortcutPath"
    }
    else {
        $startupStatus = "NOT FOUND"
        Write-Host "Startup shortcut not found: $startupShortcutPath"
    }
}
else {
    Write-Host "Keeping Desktop/Startup shortcuts (-KeepShortcuts)."
}

Write-Host ""
Write-Host "Cleanup summary"
Write-Host ("  Scheduled Task     : {0}" -f $taskStatus)
Write-Host ("  Desktop shortcut   : {0}  {1}" -f $desktopStatus, $desktopShortcutPath)
Write-Host ("  Startup shortcut   : {0}  {1}" -f $startupStatus, $startupShortcutPath)

exit 0
