"""Windows system tray wrapper for Uni Mail Watch.

Runs the desktop GUI and a pystray icon in the same process. The tray icon owns
the process lifetime; closing the GUI window hides it to the tray.

Usage:
    python tray.py
    .venv\\Scripts\\pythonw.exe tray.py   (no console window)
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pystray

from src.paths import get_app_dir, get_data_dir, get_digests_dir, get_env_path, get_rules_path
from src.ui.app import App
from src.ui.icon import create_tray_icon

REPO_ROOT = get_app_dir()
DIGEST_DIR = get_digests_dir()
RULES_PATH = get_rules_path()
ENV_PATH = get_env_path()
LOG_DIR = get_data_dir() / "logs"


def _open_digests_folder() -> None:
    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    target = DIGEST_DIR.resolve()
    # Safety: only open the fixed digests directory (never email-derived paths/URLs).
    if target != DIGEST_DIR.resolve() or not target.exists() or not target.is_dir():
        raise ValueError("Digests folder path is invalid.")
    if os.name == "nt":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


def _safe_error_message(exc: Exception) -> str:
    text = str(exc) or exc.__class__.__name__
    text = re.sub(r"(?i)(UNI_PASSWORD\s*[:=]\s*)([^\s,;]+)", r"\1***", text)
    text = re.sub(r"(?i)(password\s*[:=]\s*)([^\s,;]+)", r"\1***", text)
    return text[:500]


def _notify_error(title: str, message: str) -> None:
    # Best-effort Windows toast for tray-initiated errors.
    try:
        from winotify import Notification, audio

        n = Notification(app_id="Uni Mail Watch", title=title[:80], msg=message[:180])
        n.set_audio(audio.Default, loop=False)
        n.show()
    except Exception:
        # Fall back to no-op; the GUI/logs remain the source of truth.
        pass


def run_check_now_background(app: App, icon: pystray.Icon) -> None:
    """Backward-compatible wrapper: route tray checks through the GUI's guarded path."""
    # Clearing the indicator is cosmetic; the real guard is in app.run_check_now().
    try:
        icon.icon = create_tray_icon(64, urgent=False)
        icon.title = "Uni Mail Watch"
    except Exception:
        pass
    try:
        app.after(0, app.run_check_now)
    except Exception:
        # App may already be shutting down.
        pass


def main() -> None:
    # Ensure working directory is app root so relative paths behave in dev.
    try:
        os.chdir(REPO_ROOT)
    except OSError:
        pass

    app = App(tray_mode=True)

    def on_open(icon: pystray.Icon, item: Any = None) -> None:
        app.after(0, app.show_from_tray)

    def on_check(icon: pystray.Icon, item: Any = None) -> None:
        run_check_now_background(app, icon)

    def on_open_digests(icon: pystray.Icon, item: Any = None) -> None:
        try:
            _open_digests_folder()
        except Exception as exc:
            _notify_error("Uni Mail Watch", f"Could not open digests folder: {_safe_error_message(exc)}")

    def on_quit(icon: pystray.Icon, item: Any = None) -> None:
        try:
            icon.stop()
        except Exception:
            pass
        # Schedule shutdown on Tk thread; main thread owns Tk.
        try:
            app.after(0, app.shutdown)
        except Exception:
            os._exit(0)

    menu = pystray.Menu(
        pystray.MenuItem("Open Dashboard", on_open, default=True),
        pystray.MenuItem("Check Mail Now", on_check),
        pystray.MenuItem("Open Digests Folder", on_open_digests),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit", on_quit),
    )

    icon = pystray.Icon("uni-mail-watch", create_tray_icon(64, urgent=False), "Uni Mail Watch", menu)
    app.set_tray_icon(icon)

    def on_urgent_found(urgent: bool) -> None:
        if urgent:
            icon.icon = create_tray_icon(64, urgent=True)
            icon.title = "Uni Mail Watch - URGENT mail detected"
        else:
            icon.icon = create_tray_icon(64, urgent=False)
            icon.title = "Uni Mail Watch"

    app.set_tray_urgent_callback(on_urgent_found)

    # Run tray icon on a background thread; Tk mainloop runs on the main thread.
    tray_thread = threading.Thread(target=icon.run, daemon=True)
    tray_thread.start()

    # Show dashboard initially (nice first-run behavior). Close button will hide to tray.
    app.show_from_tray()

    try:
        app.mainloop()
    finally:
        try:
            icon.stop()
        except Exception:
            pass


if __name__ == "__main__":
    main()
