# Uni Mail Watch

A small Windows helper that checks a your university mailbox twice a day,
classifies new mail with local rules, and reports it through a Windows toast
notification and a Markdown digest.

IMAP access is strictly read-only: messages are opened with `BODY.PEEK[]`, no
server-side flags are changed, and nothing is ever sent back to the server.

## Components

| Path | Purpose |
| --- | --- |
| `main.py` | CLI entry point for mail checks, `--dry-run`, `--status` and `--recent`. |
| `gui.py` | Dark-teal `CustomTkinter` dashboard (`Inbox & Digests`, `Rule Editor`, `Logs & Health`). |
| `tray.py` | `pystray` system tray wrapper; opens/focuses the dashboard, runs manual checks and opens digests. |
| `scripts/launch_gui.vbs`, `scripts/launch_gui.ps1` | No-console launchers that start `tray.py` via `.venv\Scripts\pythonw.exe`. |
| `scripts/setup.ps1` | Bootstrap script; optional `-CreateGuiShortcut` / `-CreateTrayStartup` flags. |
| `src/config.py`, `src/fetcher.py`, `src/rules.py`, `src/db.py`, `src/notifier.py` | Shared configuration, read-only IMAP fetch, rule matching, SQLite state and notifications. |
| `src/ui/` | GUI widgets, dark-slate/teal theme and the programmatic tray icon. |

## Attachments

Attachment filenames are read from MIME part headers only; payloads are never
decoded, saved or opened. The daily digest lists the names inline, the toast
shows a compact `[📎 name]` marker, and `--dry-run` prints the full list.
Filenames are decoded from RFC 2047 / RFC 2231 encoding (including Sinhala) and
stripped of directory paths and control characters, so untrusted names cannot
inject Markdown, XML or path traversal.

All email text is treated as untrusted. Toast text is rendered by `winotify`
through `powershell -Command`, so `$` and backticks are stripped before display
(otherwise a subject such as `$(Start-Process calc)` would be expanded as a
PowerShell subexpression), and control characters are removed from headers and
snippets so escape sequences cannot reach the console or log.

## Priority rules

Rules live in `rules.json` at the repository root. `rules.example.json` is the
tracked template; `setup.ps1` copies it only when `rules.json` is missing. Each
tier (`URGENT`, `ACADEMIC`, `CLUB`, `IGNORE`) may define four optional lists:

| Key | Matched against |
| --- | --- |
| `sender_contains` | sender address/display name (substring, case-insensitive) |
| `subject_keywords` | subject line (whole words) |
| `body_keywords` | message snippet (whole words) |
| `attachment_keywords` | attachment **filenames** (whole words) |

Tiers are evaluated in the fixed order `URGENT` → `ACADEMIC` → `CLUB` →
`IGNORE` → `NORMAL`, and the first tier with any match wins. Every matching
trigger is reported as `sender:…`, `subject:…`, `body:…` or `attachment:…` in
the digest's **Matched triggers** line and in `--dry-run` output.

```json
"URGENT": {
  "subject_keywords": ["exam", "deadline"],
  "attachment_keywords": ["timetable", "repeat", "viva", "hall_allocation"],
  "suppress_toast": false
}
```

`attachment_keywords` lets a vague email ("Important Notice", "See attached.")
reach the right tier when the critical file is obvious in the filename. Names are
matched after lower-casing and treating underscores, hyphens, dots and other
punctuation as word separators, so `timetable` matches both `timetable.pdf` and
`CS2042_Exam_Timetable_2026.pdf`. Matching is on whole words, so `viva` matches
`viva-group-list.xlsx` but not `revival_poster.png`, and `repeat` does not match
`unrepeatable_demo.zip`. Multi-word keywords such as `hall_allocation` match
`Hall-Allocation-2026.pdf`. The key is optional: rules files without it load
unchanged and simply never match on filenames.

## Quick start

Run the bootstrap script from the repository root. It creates `.venv`, installs
dependencies, copies `.env.example` and `rules.example.json` when those files
are missing (never overwriting existing ones), runs the offline test suite, and
registers the twice-daily scheduled task:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1
```

To also create the optional Desktop dashboard shortcut and Startup tray shortcut:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -CreateGuiShortcut -CreateTrayStartup
```

Then:

1. Set `UNI_USERNAME` and `UNI_PASSWORD` in `.env`: `notepad .env`.
2. Preview without side effects: `.\.venv\Scripts\python.exe main.py --dry-run`.
3. Inspect local database, digest, log and task health:
   `.\.venv\Scripts\python.exe main.py --status`.
4. Launch the dashboard with no console window:
   `.\.venv\Scripts\pythonw.exe gui.py`.
5. Launch the system tray wrapper with no console window:
   `.\.venv\Scripts\pythonw.exe tray.py`.

`setup.ps1` is safe to re-run: it reuses `.venv`, leaves `.env` and `rules.json`
untouched, re-runs the tests, and refreshes the task schedule. Pass
`-SkipTaskRegistration` to skip the task step, `-MorningTime` / `-EveningTime`
to use different times, `-CreateGuiShortcut` for the Desktop
`Uni Mail Watch.lnk`, and `-CreateTrayStartup` for the Startup folder
`Uni Mail Watch Tray.lnk`. Both shortcuts require `.venv\Scripts\pythonw.exe`.

## Desktop GUI & System Tray

The dashboard in `gui.py` is a dark-teal `CustomTkinter` window with three tabs:
`Inbox & Digests` (search/filter, priority badges, attachment chips and
expandable snippets), `Rule Editor` (tiered rule lists and `suppress_toast`
switches, validated before writing `rules.json`), and `Logs & Health` (DB size,
tracked-email counts, last check, scheduled task status and read-only log
viewers). The sidebar's `Check Mail Now` button runs the same
fetch → classify → notify → DB pipeline in a background thread so the UI stays
responsive.

`tray.py` hosts that dashboard plus a Windows notification-area icon. Its tray
menu offers `Open Dashboard`, `Check Mail Now`, `Open Digests Folder` and
`Quit`. The programmatically drawn envelope icon shows a small red dot after a
check finds new `URGENT` mail.

Launch windowlessly (recommended) with `pythonw.exe`, which opens no console
window:

```powershell
.\.venv\Scripts\pythonw.exe gui.py
.\.venv\Scripts\pythonw.exe tray.py
```

For debugging, use a console so tracebacks and logs are visible:

```powershell
.\.venv\Scripts\python.exe gui.py
.\.venv\Scripts\python.exe tray.py
```

Closing the window behaves differently depending on how it was launched:

- Running `gui.py` standalone: closing the window exits the app normally.
- Running via `tray.py`: closing the window hides it to the tray; choose
  `Quit` in the tray menu to exit completely.

The no-console launchers `scripts/launch_gui.vbs` and `scripts/launch_gui.ps1`
start `tray.py` via `.venv\Scripts\pythonw.exe`. To install persistent
shortcuts, re-run setup with both flags:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -CreateGuiShortcut -CreateTrayStartup
```

This creates `Uni Mail Watch.lnk` on the Desktop (pointing to `gui.py`) and
`Uni Mail Watch Tray.lnk` in
`$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup` (pointing to
`tray.py`), both using `pythonw.exe` with the repository root as the working
directory.

## Windows Task Scheduler Setup

`scripts/register_task.ps1` creates a task named `UniMailWatch` that runs
`scripts/run_watch.ps1` twice a day. The runner resolves the repository root
itself, hides the console window, and appends failures to
`logs/scheduler_errors.log`. The task uses `-StartWhenAvailable` so a run missed
while the PC was asleep or off starts as soon as possible, and it keeps running
on battery power.

Register with the defaults (08:30 and 18:30):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1
```

Register with custom times and/or a custom task name:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 `
    -MorningTime "07:15" -EveningTime "19:45" -TaskName "UniMailWatch"
```

Re-running the script updates the existing schedule (`-Force`), so no manual
cleanup is needed. Registration targets the current interactive user and does
not normally require elevation.

Trigger a run immediately to verify the setup:

```powershell
Start-ScheduledTask -TaskName "UniMailWatch"
```

Remove the schedule and optional GUI/tray shortcuts when they are no longer needed:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\unregister_task.ps1
```

`unregister_task.ps1` also removes the Desktop `Uni Mail Watch.lnk` and Startup
`Uni Mail Watch Tray.lnk` shortcuts (if present). Use `-KeepShortcuts` to
unregister only the scheduled task, or `-TaskName` for a custom task name.

Scheduled runs are silent. Check `logs/watch.log` for routine activity and
`logs/scheduler_errors.log` for failed runs.

## Sleep/wake resilience and retention

When Task Scheduler starts a run immediately after the laptop wakes, Wi-Fi may
still be reconnecting. IMAP connections therefore use a 15-second socket timeout
and retry transient failures (DNS errors, timeouts, dropped connections) on the
initial attempt plus up to four retries, waiting 3, 6, 12 and 24 seconds. Each
retry is logged at `WARNING` level in `logs/watch.log`. Authentication failures
are never retried, so a bad password cannot lock the Uni account.

Every successful run also deletes local history older than `RETENTION_DAYS`
(default `30`): rows in `mail_state.db` and `digests/YYYY-MM-DD.md` files. Set a
different window in `.env` if needed:

```dotenv
RETENTION_DAYS=30
```

`--dry-run` never prunes, since it must not modify local state.

## Inspecting status and history

Both commands work offline: they read only local files and never connect to
`mail.university.edu` or show notifications.

```powershell
python main.py --status
```

The status report shows the database path and size, total tracked emails, the
last recorded email, counts for the last 24 hours and 7 days, the latest digest
and its entry count, the last five lines of `logs/watch.log`, any scheduler
errors, and the `UniMailWatch` task state.

```powershell
python main.py --recent 10
```

`--recent` prints the most recently recorded emails (newest first) with
timestamp, priority when stored, sender and subject. Omit the number to list the
default of 10:

```powershell
python main.py --recent
```

## Tests

```powershell
python -m pytest -v
```
