"""Path helpers for source and PyInstaller-frozen runs."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_NAME = "UniMailWatch"

__all__ = [
    "is_frozen",
    "get_app_dir",
    "get_data_dir",
    "get_env_path",
    "get_rules_path",
    "get_db_path",
    "get_digests_dir",
    "get_bundled_file",
    "ensure_default_config",
    "ENV_FILE",
    "RULES_FILE",
    "DB_FILE",
    "DIGESTS_DIR",
]


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_app_dir() -> Path:
    """Directory containing the app/executable or the repo root in dev."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    # src/paths.py -> repo root
    return Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    """Directory for mutable user data (.env, db, rules, digests)."""
    if is_frozen():
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        data_dir = base / APP_NAME
        data_dir.mkdir(parents=True, exist_ok=True)
        return data_dir
    return get_app_dir()


def get_env_path() -> Path:
    return get_data_dir() / ".env"


def get_rules_path() -> Path:
    return get_data_dir() / "rules.json"


def get_db_path() -> Path:
    return get_data_dir() / "mail_state.db"


def get_digests_dir() -> Path:
    path = get_data_dir() / "digests"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_bundled_file(relative: str) -> Path | None:
    """Locate a read-only file bundled with the source tree or frozen app."""
    rel = Path(relative)
    candidates = [get_app_dir() / rel]
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        bundle_root = Path(bundle_dir)
        candidates.append(bundle_root / rel)
        # PyInstaller onedir keeps data inside _internal, alongside the exe.
        candidates.append(get_app_dir() / "_internal" / rel)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def ensure_default_config() -> Path | None:
    """In frozen mode, copy a bundled default rules file if user has none."""
    rules_path = get_rules_path()
    if rules_path.exists():
        return rules_path
    for name in ("rules.example.json", "rules.json"):
        candidate = get_bundled_file(name)
        if candidate is not None:
            get_data_dir().mkdir(parents=True, exist_ok=True)
            shutil.copyfile(candidate, rules_path)
            return rules_path
    return None


def __getattr__(name: str):
    # Lazy constants so monkeypatching sys.frozen / LOCALAPPDATA works in tests.
    if name == "ENV_FILE":
        return get_env_path()
    if name == "RULES_FILE":
        return get_rules_path()
    if name == "DB_FILE":
        return get_db_path()
    if name == "DIGESTS_DIR":
        return get_digests_dir()
    raise AttributeError(name)
