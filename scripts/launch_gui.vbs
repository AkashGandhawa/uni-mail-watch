' Launch Uni Mail Watch tray/GUI with no console window.
' Uses .venv\Scripts\pythonw.exe when available; falls back to pythonw on PATH.

Option Explicit

Dim shell, fso, repoRoot, pythonw, trayScript, cmd
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

repoRoot = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
shell.CurrentDirectory = repoRoot

pythonw = repoRoot & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(pythonw) Then
    pythonw = "pythonw.exe"
End If

trayScript = repoRoot & "\tray.py"
If Not fso.FileExists(trayScript) Then
    MsgBox "tray.py not found: " & trayScript, vbCritical, "Uni Mail Watch"
    WScript.Quit 1
End If

cmd = """" & pythonw & """ """ & trayScript & """"
shell.Run cmd, 0, False
