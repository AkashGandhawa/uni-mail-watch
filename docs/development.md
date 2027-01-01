# Development

## Prerequisites

- Windows
- Python 3.11+ (recommended: same major version used by the project venv)
- PowerShell
- Inno Setup 6 (for installer builds)

## Local setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
Copy-Item rules.example.json rules.json
```

Then configure `.env` (or use the app Settings UI). For local development, `UNI_PASSWORD` in `.env` is supported as a fallback; the app prefers Windows Credential Manager when available.

## Run locally

```powershell
# Desktop GUI
.\.venv\Scripts\python.exe gui.py

# Tray wrapper
.\.venv\Scripts\python.exe tray.py

# Worker/check run (same pipeline used by scheduled task)
.\.venv\Scripts\python.exe main.py --silent-empty
```

Useful CLI options:

```powershell
.\.venv\Scripts\python.exe main.py --dry-run
.\.venv\Scripts\python.exe main.py --status
.\.venv\Scripts\python.exe main.py --recent 20
```

## Tests

Run the full test suite:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## Build executables (PyInstaller)

Build both onedir executables:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build.ps1
```

Outputs:

- `dist\UniMailWatch\UniMailWatch.exe` (GUI/tray app)
- `dist\uni-mail-worker\uni-mail-worker.exe` (background worker)

## Build installer (Inno Setup)

After the PyInstaller build completes, compile:

```powershell
ISCC.exe .\installer.iss
```

Installer output:

- `dist\installer\UniMailWatch-Setup-v1.0.0.exe`

## Scheduled task (development)

Register the scheduled task (uses packaged worker when present, otherwise falls back to `.venv\Scripts\pythonw.exe main.py`):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1
```

For source/venv-only development (force Python path even if a built worker exists), use:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 -DevOnly
```

Remove it with:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\unregister_task.ps1
```
