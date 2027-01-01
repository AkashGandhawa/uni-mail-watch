<#
.SYNOPSIS
    Runs Uni Mail Watch as a silent background task.

.DESCRIPTION
    Invoked by Windows Task Scheduler. Task Scheduler starts jobs in
    C:\Windows\System32, so this script anchors the working directory to the
    repository root before touching .env, rules.json, mail_state.db or
    digests/. Standard output and error are captured and appended to
    logs/scheduler_errors.log whenever the run fails.
#>

$ErrorActionPreference = "Stop"

# Task Scheduler's working directory is C:\Windows\System32, so resolve the
# repository root from this script's location and run everything from there.
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $repoRoot

# main.py and the rotating file logger both expect logs/ to exist.
$logDirectory = Join-Path $repoRoot "logs"
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$errorLog = Join-Path $logDirectory "scheduler_errors.log"

function Get-WatchPythonPath {
    param([string]$RepositoryRoot)

    $venvPython = Join-Path $RepositoryRoot ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venvPython -PathType Leaf) {
        return $venvPython
    }

    # Fall back to whatever python.exe is on PATH (Anaconda, system install).
    $pythonCommand = Get-Command -Name "python.exe" -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -ne $pythonCommand) {
        return $pythonCommand.Source
    }

    return $null
}

function Add-SchedulerError {
    param(
        [Parameter(Mandatory = $true)][string]$Message,
        [string[]]$Details = @()
    )

    $timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $entryLines = @("[$timestamp] $Message")
    foreach ($line in $Details) {
        $text = "$line"
        if ($text.Trim()) {
            $entryLines += "    $text"
        }
    }

    $entry = ($entryLines -join [Environment]::NewLine) + [Environment]::NewLine
    Add-Content -LiteralPath $errorLog -Value $entry -Encoding UTF8
}

$exitCode = 0
$outputLines = @()

try {
    $pythonPath = Get-WatchPythonPath -RepositoryRoot $repoRoot
    $mainPath = Join-Path $repoRoot "main.py"

    if ($null -eq $pythonPath) {
        $exitCode = 1
        $outputLines = @(
            "Python interpreter not found. Expected .venv\Scripts\python.exe or python.exe on PATH."
        )
    }
    elseif (-not (Test-Path -LiteralPath $mainPath -PathType Leaf)) {
        $exitCode = 1
        $outputLines = @("Application entry point not found: $mainPath")
    }
    else {
        # Native stderr must be captured for the error log rather than aborting
        # the script under ErrorActionPreference = "Stop".
        $previousErrorAction = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $outputLines = @(& $pythonPath $mainPath --silent-empty 2>&1)
            $exitCode = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $previousErrorAction
        }
    }
}
catch {
    if ($exitCode -eq 0) {
        $exitCode = 1
    }
    $outputLines = @(
        "Unhandled exception: $($_.Exception.Message)"
        $_.ScriptStackTrace
    )
}

if ($exitCode -ne 0) {
    try {
        Add-SchedulerError `
            -Message "main.py --silent-empty failed with exit code $exitCode." `
            -Details $outputLines
    }
    catch {
        Write-Error "Could not append to scheduler error log '$errorLog': $($_.Exception.Message)"
        exit 1
    }
}

exit $exitCode
