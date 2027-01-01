<#
.SYNOPSIS
    Bootstraps Uni Mail Watch on a Windows machine.

.DESCRIPTION
    Prepares the workspace, virtual environment, dependencies, config templates,
    offline test run and scheduled task in a single idempotent pass.
    Existing .env, rules.json, database, digests and mail history are never
    overwritten with template content, and the scheduled task is simply
    refreshed to the requested times.

.PARAMETER SkipTaskRegistration
    Skip Windows Task Scheduler registration entirely.

.PARAMETER CreateGuiShortcut
    Create "Uni Mail Watch.lnk" on the Desktop that launches gui.py windowlessly.

.PARAMETER CreateTrayStartup
    Create "Uni Mail Watch Tray.lnk" in the current user's Startup folder that
    launches tray.py windowlessly on login.

.PARAMETER MorningTime
    Daily morning run time in 24-hour HH:mm format. Default: 08:30.

.PARAMETER EveningTime
    Daily evening run time in 24-hour HH:mm format. Default: 18:30.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -SkipTaskRegistration

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -MorningTime "07:15" -EveningTime "19:45"

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -CreateGuiShortcut -CreateTrayStartup
#>

param(
    [switch]$SkipTaskRegistration,
    [switch]$CreateGuiShortcut,
    [switch]$CreateTrayStartup,
    [string]$MorningTime = "08:30",
    [string]$EveningTime = "18:30"
)

$ErrorActionPreference = "Stop"

# Task Scheduler and explorer launches can start anywhere; anchor to the repo.
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $repoRoot

$venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
$venvPythonw = Join-Path $repoRoot ".venv\Scripts\pythonw.exe"
$taskName = "UniMailWatch"
$taskScript = Join-Path $PSScriptRoot "register_task.ps1"
$envPath = Join-Path $repoRoot ".env"
$envTemplate = Join-Path $repoRoot ".env.example"
$rulesPath = Join-Path $repoRoot "rules.json"
$rulesTemplate = Join-Path $repoRoot "rules.example.json"


function Write-Step {
    param([Parameter(Mandatory = $true)][string]$Message)

    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}


function Write-Info {
    param([string]$Message)

    Write-Host "    $Message"
}


function Stop-Setup {
    param([Parameter(Mandatory = $true)][string]$Message)

    Write-Host ""
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}


function Invoke-Quiet {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @()
    )

    # Native commands write warnings to stderr; relax Stop so they are treated
    # as output rather than terminating the setup.
    $previousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $FilePath @Arguments *> $null
        return $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorAction
    }
}


function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$Description,
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @()
    )

    $previousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $FilePath @Arguments
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorAction
    }

    if ($exitCode -ne 0) {
        Stop-Setup "$Description failed with exit code $exitCode."
    }
}


function Test-VenvModule {
    param([Parameter(Mandatory = $true)][string]$Module)

    if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
        return $false
    }

    $exitCode = Invoke-Quiet -FilePath $venvPython -Arguments @("-c", "import $Module")
    return ($exitCode -eq 0)
}


function Test-CredentialsConfigured {
    param([Parameter(Mandatory = $true)][string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }

    try {
        $values = @{}
        foreach ($line in Get-Content -LiteralPath $Path) {
            if ($line -match '^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
                $values[$Matches[1]] = $Matches[2].Trim().Trim('"').Trim("'")
            }
        }
        $username = $values["UNI_USERNAME"]
        $password = $values["UNI_PASSWORD"]
        return (-not [string]::IsNullOrWhiteSpace($username)) -and
            (-not [string]::IsNullOrWhiteSpace($password))
    }
    catch {
        return $false
    }
}


function Get-ScheduledTaskSummary {
    try {
        $task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
        $info = Get-ScheduledTaskInfo -TaskName $taskName -ErrorAction Stop
        if ($null -ne $info.NextRunTime) {
            $nextRun = ([datetime]$info.NextRunTime).ToString("yyyy-MM-dd HH:mm")
        }
        else {
            $nextRun = "n/a"
        }
        return "state=$($task.State), next run=$nextRun"
    }
    catch {
        return $null
    }
}


function Write-ChecklistItem {
    param(
        [Parameter(Mandatory = $true)][string]$Label,
        [Parameter(Mandatory = $true)][bool]$Ok,
        [string]$Detail = "",
        [switch]$Warning
    )

    if ($Ok) {
        $status = "OK"
        $color = "Green"
    }
    elseif ($Warning) {
        $status = "WARN"
        $color = "Yellow"
    }
    else {
        $status = "MISSING"
        $color = "Red"
    }

    $statusText = $status.PadRight(7)
    Write-Host ("  [{0}] {1,-13} {2}" -f $statusText, $Label, $Detail) -ForegroundColor $color
}


function New-Shortcut {
    param(
        [Parameter(Mandatory = $true)][string]$ShortcutPath,
        [Parameter(Mandatory = $true)][string]$TargetPath,
        [Parameter(Mandatory = $true)][string]$Arguments,
        [Parameter(Mandatory = $true)][string]$WorkingDirectory,
        [string]$Description = "",
        [string]$IconLocation = ""
    )

    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($ShortcutPath)
    $shortcut.TargetPath = $TargetPath
    # Quote the script path so repositories with spaces launch correctly.
    $shortcut.Arguments = '"' + $Arguments + '"'
    $shortcut.WorkingDirectory = $WorkingDirectory
    if ($Description) {
        $shortcut.Description = $Description
    }
    if ($IconLocation) {
        $shortcut.IconLocation = $IconLocation
    }
    $shortcut.Save()
}


# ---------------------------------------------------------------------------
# 1. Workspace
# ---------------------------------------------------------------------------

Write-Step "Preparing workspace"
New-Item -ItemType Directory -Path (Join-Path $repoRoot "logs") -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $repoRoot "digests") -Force | Out-Null
Write-Info "Ensured logs\ and digests\ exist."


# ---------------------------------------------------------------------------
# 2. Python, virtual environment and dependencies
# ---------------------------------------------------------------------------

Write-Step "Checking Python"
$pythonCommand = Get-Command -Name "python" -CommandType Application -ErrorAction SilentlyContinue |
    Select-Object -First 1
if ($null -eq $pythonCommand) {
    Stop-Setup ("Python was not found on PATH. Install Python 3.11+ from " +
        "https://www.python.org/downloads/windows/ and enable 'Add python.exe " +
        "to PATH' during installation, then re-run this script.")
}

$pythonExe = $pythonCommand.Source
$pythonExitCode = Invoke-Quiet -FilePath $pythonExe -Arguments @("--version")
if ($pythonExitCode -ne 0) {
    Stop-Setup ("The python.exe on PATH could not run (exit code " +
        "$pythonExitCode). Install a real Python interpreter (the Microsoft " +
        "Store alias does not count) and re-run this script.")
}
Write-Info "Using $pythonExe."

Write-Step "Preparing virtual environment"
if (Test-Path -LiteralPath $venvPython -PathType Leaf) {
    Write-Info ".venv already exists; reusing it."
}
else {
    Write-Info "Creating .venv (this can take a moment)..."
    Invoke-Checked -Description "python -m venv .venv" -FilePath $pythonExe `
        -Arguments @("-m", "venv", ".venv")
}

if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    Stop-Setup "Virtual environment was not created at .venv\Scripts\python.exe."
}

Write-Step "Installing dependencies"
Invoke-Checked -Description "pip upgrade" -FilePath $venvPython `
    -Arguments @("-m", "pip", "install", "--upgrade", "pip", "--quiet")

foreach ($requirementsFile in @("requirements.txt", "requirements-dev.txt")) {
    $requirementsPath = Join-Path $repoRoot $requirementsFile
    if (Test-Path -LiteralPath $requirementsPath -PathType Leaf) {
        Write-Info "Installing from $requirementsFile..."
        Invoke-Checked -Description "pip install -r $requirementsFile" `
            -FilePath $venvPython `
            -Arguments @("-m", "pip", "install", "-r", $requirementsFile)
    }
}


# ---------------------------------------------------------------------------
# 3. Config and rule templates (non-destructive)
# ---------------------------------------------------------------------------

Write-Step "Initializing configuration"
$envCreated = $false
if (Test-Path -LiteralPath $envPath -PathType Leaf) {
    Write-Info ".env already exists; leaving it untouched."
}
elseif (Test-Path -LiteralPath $envTemplate -PathType Leaf) {
    Copy-Item -LiteralPath $envTemplate -Destination $envPath
    $envCreated = $true
    Write-Info "Created .env from .env.example."
    Write-Warning "Reminder: set UNI_USERNAME and UNI_PASSWORD in .env before the first real run."
}
else {
    Write-Warning ".env is missing and .env.example was not found; create .env manually."
}

$rulesCreated = $false
if (Test-Path -LiteralPath $rulesPath -PathType Leaf) {
    Write-Info "rules.json already exists; leaving it untouched."
}
elseif (Test-Path -LiteralPath $rulesTemplate -PathType Leaf) {
    Copy-Item -LiteralPath $rulesTemplate -Destination $rulesPath
    $rulesCreated = $true
    Write-Info "Created rules.json from rules.example.json."
}
else {
    Write-Warning "rules.json is missing and rules.example.json was not found."
}


# ---------------------------------------------------------------------------
# 4. Offline test verification
# ---------------------------------------------------------------------------

Write-Step "Verifying offline tests"
$testsDirectory = Join-Path $repoRoot "tests"
$pytestInstalled = Test-VenvModule -Module "pytest"
$testsPassed = $false
$testsSkippedReason = ""

if (-not $pytestInstalled) {
    $testsSkippedReason = "pytest is not installed in .venv"
    Write-Info "$testsSkippedReason; skipping tests."
}
elseif (-not (Test-Path -LiteralPath $testsDirectory -PathType Container)) {
    $testsSkippedReason = "tests\ directory not found"
    Write-Info "$testsSkippedReason; skipping tests."
}
else {
    Invoke-Checked -Description "pytest -v" -FilePath $venvPython `
        -Arguments @("-m", "pytest", "-v")
    $testsPassed = $true
    Write-Info "All tests passed."
}


# ---------------------------------------------------------------------------
# 5. Scheduled task registration
# ---------------------------------------------------------------------------

Write-Step "Configuring scheduled task"
$taskOk = $false
$taskDetail = ""

if ($SkipTaskRegistration) {
    $taskDetail = "skipped (-SkipTaskRegistration)"
    Write-Info "Skipping Windows Task Scheduler registration."
}
elseif (-not (Test-Path -LiteralPath $taskScript -PathType Leaf)) {
    $taskDetail = "register_task.ps1 not found"
    Write-Warning "scripts\register_task.ps1 was not found; skipping registration."
}
else {
    try {
        & $taskScript -MorningTime $MorningTime -EveningTime $EveningTime
    }
    catch {
        Stop-Setup "Scheduled task registration failed: $($_.Exception.Message)"
    }

    $summary = Get-ScheduledTaskSummary
    if ($null -eq $summary) {
        $taskDetail = "task not found after registration"
    }
    else {
        $taskOk = $true
        $taskDetail = $summary
    }
}


# ---------------------------------------------------------------------------
# 6. Optional GUI / tray shortcuts
# ---------------------------------------------------------------------------

$guiShortcutRequested = $CreateGuiShortcut.IsPresent
$trayStartupRequested = $CreateTrayStartup.IsPresent
$guiShortcutCreated = $false
$trayStartupCreated = $false
$guiShortcutDetail = "not requested (-CreateGuiShortcut)"
$trayStartupDetail = "not requested (-CreateTrayStartup)"

if ($guiShortcutRequested -or $trayStartupRequested) {
    Write-Step "Creating GUI / tray shortcuts"

    if (-not (Test-Path -LiteralPath $venvPythonw -PathType Leaf)) {
        Stop-Setup ("pythonw.exe was not found at .venv\Scripts\pythonw.exe. " +
            "It is required to launch the GUI/tray with no console window.")
    }
    Write-Info "Using $venvPythonw for windowless launches."

    $guiScript = Join-Path $repoRoot "gui.py"
    $trayScript = Join-Path $repoRoot "tray.py"
    $iconPath = Join-Path $repoRoot "assets\app_icon.ico"
}

if ($guiShortcutRequested) {
    if (-not (Test-Path -LiteralPath $guiScript -PathType Leaf)) {
        Stop-Setup "gui.py was not found at $guiScript; cannot create Desktop shortcut."
    }

    $desktopDir = [Environment]::GetFolderPath("DesktopDirectory")
    if ([string]::IsNullOrWhiteSpace($desktopDir)) {
        $desktopDir = Join-Path $env:USERPROFILE "Desktop"
    }
    New-Item -ItemType Directory -Path $desktopDir -Force | Out-Null

    $guiShortcutPath = Join-Path $desktopDir "Uni Mail Watch.lnk"
    try {
        New-Shortcut -ShortcutPath $guiShortcutPath -TargetPath $venvPythonw `
            -Arguments $guiScript -WorkingDirectory $repoRoot `
            -Description "Launch the Uni Mail Watch dashboard without a console window." `
            -IconLocation $(if (Test-Path -LiteralPath $iconPath -PathType Leaf) { $iconPath } else { "" })
        $guiShortcutCreated = $true
        $guiShortcutDetail = $guiShortcutPath
        Write-Info "Created Desktop shortcut: $guiShortcutPath"
    }
    catch {
        Stop-Setup "Could not create Desktop GUI shortcut: $($_.Exception.Message)"
    }
}

if ($trayStartupRequested) {
    if (-not (Test-Path -LiteralPath $trayScript -PathType Leaf)) {
        Stop-Setup "tray.py was not found at $trayScript; cannot create Startup shortcut."
    }
    if ([string]::IsNullOrWhiteSpace($env:APPDATA)) {
        Stop-Setup "APPDATA is not set; cannot locate the Startup folder."
    }

    $startupDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup"
    New-Item -ItemType Directory -Path $startupDir -Force | Out-Null

    $trayShortcutPath = Join-Path $startupDir "Uni Mail Watch Tray.lnk"
    try {
        New-Shortcut -ShortcutPath $trayShortcutPath -TargetPath $venvPythonw `
            -Arguments $trayScript -WorkingDirectory $repoRoot `
            -Description "Start the Uni Mail Watch system tray wrapper without a console window." `
            -IconLocation $(if (Test-Path -LiteralPath $iconPath -PathType Leaf) { $iconPath } else { "" })
        $trayStartupCreated = $true
        $trayStartupDetail = $trayShortcutPath
        Write-Info "Created Startup shortcut: $trayShortcutPath"
    }
    catch {
        Stop-Setup "Could not create Startup tray shortcut: $($_.Exception.Message)"
    }
}


# ---------------------------------------------------------------------------
# 7. Completion checklist and next steps
# ---------------------------------------------------------------------------

$venvOk = Test-Path -LiteralPath $venvPython -PathType Leaf
$envOk = Test-Path -LiteralPath $envPath -PathType Leaf
$rulesOk = Test-Path -LiteralPath $rulesPath -PathType Leaf
$credentialsConfigured = Test-CredentialsConfigured -Path $envPath

Write-Host ""
Write-Host "Setup summary" -ForegroundColor Cyan
Write-Host ("-" * 64) -ForegroundColor DarkGray
Write-ChecklistItem -Label ".venv" -Ok $venvOk `
    -Detail $(if ($venvOk) { ".venv\Scripts\python.exe" } else { "not created" })
Write-ChecklistItem -Label ".env" -Ok ($envOk -and $credentialsConfigured) `
    -Warning:($envOk -and -not $credentialsConfigured) `
    -Detail $(
        if (-not $envOk) { ".env not found" }
        elseif ($credentialsConfigured) { "credentials set" }
        else { "fill UNI_USERNAME and UNI_PASSWORD" }
    )
Write-ChecklistItem -Label "rules.json" -Ok $rulesOk `
    -Detail $(if ($rulesCreated) { "created from template" } elseif ($rulesOk) { "present" } else { "not found" })
Write-ChecklistItem -Label "pytest" -Ok $testsPassed -Warning:($pytestInstalled -and -not $testsPassed) `
    -Detail $(
        if ($testsPassed) { "tests passed" }
        elseif ($pytestInstalled) { $testsSkippedReason }
        else { "not installed" }
    )
Write-ChecklistItem -Label "scheduled task" -Ok $taskOk -Warning:($SkipTaskRegistration) `
    -Detail $(if ($taskDetail) { $taskDetail } else { "not registered" })
Write-ChecklistItem -Label "gui shortcut" -Ok $guiShortcutCreated -Warning:(-not $guiShortcutRequested) `
    -Detail $guiShortcutDetail
Write-ChecklistItem -Label "tray startup" -Ok $trayStartupCreated -Warning:(-not $trayStartupRequested) `
    -Detail $trayStartupDetail
Write-Host ("-" * 64) -ForegroundColor DarkGray

Write-Host ""
Write-Host "Next steps" -ForegroundColor Cyan
if (-not $credentialsConfigured) {
    Write-Host "  Edit .env and set UNI_USERNAME plus UNI_PASSWORD:" -ForegroundColor Yellow
    Write-Host "     notepad .env"
}
Write-Host "  Safe preview (no notifications, no database writes):"
Write-Host "     .\.venv\Scripts\python.exe main.py --dry-run"
Write-Host "  Inspect database, digest, log and task health:"
Write-Host "     .\.venv\Scripts\python.exe main.py --status"
Write-Host "  Launch the dashboard with no console window:"
Write-Host "     .\.venv\Scripts\pythonw.exe gui.py"
Write-Host "  Launch the system tray wrapper with no console window:"
Write-Host "     .\.venv\Scripts\pythonw.exe tray.py"

Write-Host ""
if ($envCreated -or -not $credentialsConfigured) {
    Write-Host "Setup finished. Fill in .env before the next scheduled run." -ForegroundColor Yellow
}
else {
    Write-Host "Setup finished." -ForegroundColor Green
}

exit 0
