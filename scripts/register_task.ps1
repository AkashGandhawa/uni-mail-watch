<#
.SYNOPSIS
    Registers (or updates) the twice-daily Uni Mail Watch scheduled task.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 `
        -MorningTime "07:15" -EveningTime "19:45"
#>

param(
    [string]$MorningTime = "08:30",
    [string]$EveningTime = "18:30",
    [string]$TaskName = "UniMailWatch",
    [switch]$DevOnly
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$workerExe = Join-Path $repoRoot "dist\uni-mail-worker\uni-mail-worker.exe"
$workerDir = Split-Path -Parent $workerExe
$pythonwPath = Join-Path $repoRoot ".venv\Scripts\pythonw.exe"
$mainPath = Join-Path $repoRoot "main.py"

function ConvertTo-DailyTime {
    param(
        [Parameter(Mandatory = $true)][string]$Value,
        [Parameter(Mandatory = $true)][string]$ParameterName
    )

    $parsed = [datetime]::MinValue
    $formats = [string[]]@("HH:mm", "H:mm")
    $parsedOk = [datetime]::TryParseExact(
        $Value,
        $formats,
        [System.Globalization.CultureInfo]::InvariantCulture,
        [System.Globalization.DateTimeStyles]::None,
        [ref]$parsed
    )
    if (-not $parsedOk) {
        throw "Invalid $ParameterName '$Value'. Use 24-hour HH:mm format, for example 08:30."
    }

    return $parsed
}

$morning = ConvertTo-DailyTime -Value $MorningTime -ParameterName "MorningTime"
$evening = ConvertTo-DailyTime -Value $EveningTime -ParameterName "EveningTime"

if (-not $DevOnly -and (Test-Path -LiteralPath $workerExe -PathType Leaf)) {
    $actionExecute = $workerExe
    $action = New-ScheduledTaskAction -Execute $workerExe -WorkingDirectory $workerDir
}
else {
    if (-not (Test-Path -LiteralPath $pythonwPath -PathType Leaf)) {
        throw "Python interpreter not found: $pythonwPath"
    }
    if (-not (Test-Path -LiteralPath $mainPath -PathType Leaf)) {
        throw "Application entry point not found: $mainPath"
    }
    $actionExecute = "$pythonwPath $mainPath"
    $action = New-ScheduledTaskAction -Execute $pythonwPath -Argument $mainPath -WorkingDirectory $repoRoot
}

$triggerMorning = New-ScheduledTaskTrigger -Daily -At $morning
$triggerEvening = New-ScheduledTaskTrigger -Daily -At $evening

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5) `
    -MultipleInstances IgnoreNew

$currentUser = if ($env:USERDOMAIN) { "$env:USERDOMAIN\$env:USERNAME" } else { $env:USERNAME }
$principal = New-ScheduledTaskPrincipal `
    -UserId $currentUser `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger @($triggerMorning, $triggerEvening) `
    -Settings $settings `
    -Principal $principal `
    -Description "Checks your university email twice daily." `
    -Force | Out-Null

$morningLabel = $morning.ToString("HH:mm", [System.Globalization.CultureInfo]::InvariantCulture)
$eveningLabel = $evening.ToString("HH:mm", [System.Globalization.CultureInfo]::InvariantCulture)

Write-Host "Registered scheduled task '$TaskName'."
Write-Host "  Runs daily at : $morningLabel and $eveningLabel"
Write-Host "  Target script : $actionExecute"
Write-Host "  Runs as user  : $currentUser (interactive, limited)"
Write-Host ""
Write-Host "Test it now : Start-ScheduledTask -TaskName `"$TaskName`""
Write-Host "Remove it   : powershell -NoProfile -ExecutionPolicy Bypass -File `"$PSScriptRoot\unregister_task.ps1`""
