#define MyAppName "UniMailWatch"
#define MyAppVersion "1.0.0"
#define MyAppExeName "UniMailWatch.exe"
#define MyWorkerExeName "uni-mail-watch-worker.exe"

[Setup]
AppId={{C7B4E2D9-6A18-4F3B-9D24-8E5A1C3F7B02}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
OutputDir=dist\installer
OutputBaseFilename=UniMailWatch-Setup-v{#MyAppVersion}
SetupIconFile=assets\app_icon.ico
UninstallDisplayIcon={app}\gui\{#MyAppExeName}
Compression=lzma
SolidCompression=yes
WizardStyle=modern

[Files]
Source: "dist\UniMailWatch\*"; DestDir: "{app}\gui"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "dist\uni-mail-worker\*"; DestDir: "{app}\worker"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\gui\{#MyAppExeName}"; IconFilename: "{app}\gui\_internal\assets\app_icon.ico"
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\gui\{#MyAppExeName}"; Tasks: desktopicon
Name: "{userstartup}\{#MyAppName} Tray"; Filename: "{app}\gui\{#MyAppExeName}"; Parameters: "--tray"; Tasks: autostart

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked
Name: "autostart"; Description: "Start {#MyAppName} in the system tray at sign-in"; GroupDescription: "Startup:"

[Run]
; Register twice-daily scheduled task dynamically pointing to the chosen {app}\worker folder
Filename: "powershell.exe"; \
  Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""$a = New-ScheduledTaskAction -Execute '{app}\worker\{#MyWorkerExeName}' -WorkingDirectory '{app}\worker'; $t1 = New-ScheduledTaskTrigger -Daily -At 8:00AM; $t2 = New-ScheduledTaskTrigger -Daily -At 6:00PM; $s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries; Register-ScheduledTask -TaskName 'UniMailWatch' -Action $a -Trigger @($t1,$t2) -Settings $s -Force"""; \
  Flags: runhidden

; Option to launch the app right after finishing setup
Filename: "{app}\gui\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Remove the scheduled task on uninstall
Filename: "schtasks.exe"; Parameters: "/Delete /TN ""UniMailWatch"" /F"; Flags: runhidden; RunOnceId: "DeleteUniMailWatchTask"