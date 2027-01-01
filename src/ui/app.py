import json
import os
import re
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime, timezone
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any, Callable

import customtkinter as ctk

from src.config import Config, read_env_settings, save_env_settings, test_imap_connection
from src.fetcher import build_imap_ssl_context
from src.db import StateDB
from src.fetcher import EmailFetchError, fetch_recent_emails
from src.notifier import notify_new_emails, prune_old_digests
from src.rules import RuleEngine, _PRIORITY_TIERS
from src.paths import (
    ensure_default_config,
    get_app_dir,
    get_bundled_file,
    get_data_dir,
    get_db_path,
    get_digests_dir,
    get_env_path,
    get_rules_path,
)

from . import theme
from .icon import get_app_icon_path
from .logic import (
    filter_inbox_items,
    normalize_rules_data,
    parse_keyword_input,
    run_mail_check,
    save_rules_file,
    validate_rules_data,
)

REPO_ROOT = get_app_dir()
DATA_DIR = get_data_dir()
DIGEST_DIR = get_digests_dir()
LOG_DIR = DATA_DIR / "logs"
WATCH_LOG = LOG_DIR / "watch.log"
SCHEDULER_LOG = LOG_DIR / "scheduler_errors.log"
RULES_PATH = get_rules_path()
DEFAULT_RULES_PATH = get_bundled_file("rules.example.json") or REPO_ROOT / "rules.example.json"
ENV_PATH = get_env_path()

PRIORITY_FILTERS = ["ALL", "NEW", "URGENT", "ACADEMIC", "CLUB", "NORMAL"]


def _safe_read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _resolve_db_path() -> str:
    # Avoid Config.from_env() so the GUI can open without credentials.
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip() == "DB_PATH":
                return value.strip().strip('"').strip("'") or str(get_db_path())
    return os.getenv("DB_PATH", str(get_db_path()))




def _format_last_check(value: str) -> str:
    """Format an ISO-8601 timestamp for the sidebar; return Never/raw on failure."""
    raw = str(value or "").strip()
    if not raw or raw in {"(none)", "none", "Never"}:
        return "Never"
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except Exception:
        return raw
def _shorten(text: str, limit: int = 120) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "..."


def _parse_digest_file(path: Path) -> list[dict[str, Any]]:
    """Best-effort parse of a markdown digest written by notify_new_emails."""
    text = _safe_read_text(path)
    if not text.strip():
        return []

    entries: list[dict[str, Any]] = []
    chunks = re.split(r"(?m)^## ", text)
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        lines = chunk.splitlines()
        heading = lines[0].strip()
        # Heading format: "<MARKER> <subject> â€” <timestamp>" or "<subject> â€” <timestamp>"
        subject = heading
        timestamp = ""
        if " â€” " in heading:
            subject, timestamp = heading.rsplit(" â€” ", 1)
        subject = re.sub(r"^\[(URGENT|ACADEMIC|CLUB|IGNORED|NORMAL)\]\s*", "", subject).strip()
        subject = subject.replace("\\", "")  # markdown escapes are cosmetic

        fields: dict[str, str] = {}
        for line in lines[1:]:
            m = re.match(r"^- \*\*(.+?):\*\*\s*(.*)$", line.strip())
            if m:
                fields[m.group(1)] = m.group(2).strip()

        priority = fields.get("Priority", "NORMAL").strip().upper() or "NORMAL"
        sender = fields.get("Sender", "").replace("\\", "")
        snippet = fields.get("Snippet", "").replace("\\", "")
        message_id = fields.get("Message-ID", "").replace("\\", "").strip()
        attachments_raw = fields.get("Attachments", "")
        attachments: list[str] = []
        if attachments_raw and attachments_raw.lower() != "no":
            attachments = [a.strip().replace("\\", "") for a in attachments_raw.split(",") if a.strip()]

        triggers_raw = fields.get("Matched triggers", "")
        triggers = [t.strip().replace("\\", "") for t in triggers_raw.split(",") if t.strip()]

        entries.append(
            {
                "source": "digest",
                "digest_file": str(path),
                "message_id": message_id,
                "timestamp": timestamp.strip() or path.stem,
                "priority": priority,
                "sender": sender,
                "subject": subject or fields.get("Subject", "").replace("\\", "") or "(no subject)",
                "snippet": snippet,
                "attachments": attachments,
                "matched_tags": triggers,
                "reviewed": 0,
            }
        )
    return entries


def load_digest_entries(limit_files: int = 14) -> list[dict[str, Any]]:
    if not DIGEST_DIR.is_dir():
        return []
    files = sorted(DIGEST_DIR.glob("*.md"), key=lambda p: p.name, reverse=True)[:limit_files]
    entries: list[dict[str, Any]] = []
    for path in files:
        entries.extend(_parse_digest_file(path))
    return entries


def load_recent_db_records(limit: int = 200) -> list[dict[str, Any]]:
    db_path = _resolve_db_path()
    db_resolved = db_path if Path(db_path).is_absolute() else str(REPO_ROOT / db_path)
    if not Path(db_resolved).exists():
        return []
    try:
        with StateDB(db_resolved, read_only=True) as db:
            rows = db.get_recent(limit)
    except Exception:
        return []
    records = []
    for row in rows:
        records.append(
            {
                "source": "db",
                "message_id": row.get("message_id") or "",
                "timestamp": row.get("notified_at") or row.get("received_date") or "",
                "priority": (row.get("priority") or "NORMAL"),
                "sender": row.get("sender") or "",
                "subject": row.get("subject") or "(no subject)",
                "snippet": "",
                "attachments": [],
                "matched_tags": [],
                "reviewed": int(row.get("reviewed") or 0),
            }
        )
    return records


def _reviewed_lookup_by_subject_sender() -> dict[tuple[str, str], bool]:
    """Best-effort local reviewed status map for digest entries without message IDs."""
    lookup: dict[tuple[str, str], bool] = {}
    for row in load_recent_db_records(limit=500):
        subject = str(row.get("subject") or "").strip().casefold()
        sender = str(row.get("sender") or "").strip().casefold()
        if not subject and not sender:
            continue
        key = (subject, sender)
        # get_recent is newest-first; keep newest status.
        if key not in lookup:
            lookup[key] = bool(int(row.get("reviewed") or 0))
    return lookup


def load_inbox_items() -> list[dict[str, Any]]:
    digest_entries = load_digest_entries()
    if digest_entries:
        # Merge local reviewed status from DB. Prefer message_id when available.
        db_rows = load_recent_db_records(limit=500)
        by_id = {str(r.get("message_id") or ""): bool(int(r.get("reviewed") or 0)) for r in db_rows if r.get("message_id")}
        by_subject_sender = _reviewed_lookup_by_subject_sender()
        for entry in digest_entries:
            message_id = str(entry.get("message_id") or "").strip()
            if message_id and message_id in by_id:
                entry["reviewed"] = 1 if by_id[message_id] else 0
            else:
                key = (str(entry.get("subject") or "").strip().casefold(), str(entry.get("sender") or "").strip().casefold())
                if key in by_subject_sender:
                    entry["reviewed"] = 1 if by_subject_sender[key] else 0
        return digest_entries
    # Fall back to DB records when no digests exist yet.
    return load_recent_db_records()


def get_status_snapshot() -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "db_path": _resolve_db_path(),
        "db_exists": False,
        "db_size": "-",
        "total": 0,
        "last_24h": 0,
        "last_7d": 0,
        "last_check": "(none)",
        "task_status": "unknown",
        "watch_log": "",
        "scheduler_log": "",
    }
    db_path = snapshot["db_path"]
    db_resolved = db_path if Path(db_path).is_absolute() else str(REPO_ROOT / db_path)
    db_file = Path(db_resolved)
    snapshot["db_path"] = db_resolved
    if db_file.exists():
        snapshot["db_exists"] = True
        try:
            size = db_file.stat().st_size
            snapshot["db_size"] = f"{size / 1024:.1f} KB" if size >= 1024 else f"{size} B"
        except OSError:
            snapshot["db_size"] = "unknown"
        try:
            with StateDB(db_resolved, read_only=True) as db:
                stats = db.get_stats()
            snapshot.update({
                "total": stats.get("total", 0),
                "last_24h": stats.get("last_24h", 0),
                "last_7d": stats.get("last_7d", 0),
                "last_check": stats.get("latest_notified_at") or "(none)",
            })
        except Exception as exc:
            snapshot["last_check"] = f"error reading DB: {exc}"

    snapshot["task_status"] = get_scheduled_task_status()
    snapshot["watch_log"] = tail_text(WATCH_LOG)
    snapshot["scheduler_log"] = tail_text(SCHEDULER_LOG)
    return snapshot


def tail_text(path: Path, max_lines: int = 200, max_chars: int = 20000) -> str:
    if not path.exists():
        return f"(no file: {path.name})"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"(could not read {path.name}: {exc})"
    lines = text.splitlines()[-max_lines:]
    result = "\n".join(lines)
    if len(result) > max_chars:
        result = result[-max_chars:]
    return result or "(empty)"


def get_scheduled_task_status() -> str:
    if os.name != "nt":
        return "not available (Windows only)"
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        (
            "$task = Get-ScheduledTask -TaskName 'UniMailWatch' -ErrorAction Stop; "
            "$info = Get-ScheduledTaskInfo -TaskName 'UniMailWatch'; "
            "Write-Output ('State: ' + $task.State + ' | Last run: ' + $info.LastRunTime + ' | Next run: ' + $info.NextRunTime + ' | Last result: ' + $info.LastTaskResult)"
        ),
    ]
    try:
        completed = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    except Exception as exc:
        return f"unavailable ({type(exc).__name__})"
    if completed.returncode != 0:
        return "not registered"
    return (completed.stdout or "").strip() or "not registered"


def _is_safe_local_digest_path(path: Path) -> bool:
    """Allow only existing markdown files inside the digests directory."""
    try:
        digest_root = DIGEST_DIR.resolve()
        resolved = path.resolve()
    except OSError:
        return False
    return resolved.suffix.lower() == ".md" and digest_root in resolved.parents and resolved.exists()


def _safe_error_message(exc: Exception) -> str:
    """Return a user-facing error message without leaking secrets."""
    text = str(exc) or exc.__class__.__name__
    # Defensive redaction in case upstream libraries include credentials.
    text = re.sub(r"(?i)(UNI_PASSWORD\s*[:=]\s*)([^\s,;]+)", r"\1***", text)
    text = re.sub(r"(?i)(password\s*[:=]\s*)([^\s,;]+)", r"\1***", text)
    return text[:500]


def should_open_settings_on_startup(env_path: Path | None = None) -> bool:
    """True when no .env exists yet (first run) so the user can configure settings."""
    path = env_path if env_path is not None else get_env_path()
    return not Path(path).exists()


def open_path(path: Path) -> None:
    if not path.exists():
        raise FileNotFoundError(str(path))
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


class EmailCard(ctk.CTkFrame):
    def __init__(
        self,
        master: Any,
        item: dict[str, Any],
        *,
        on_toggle_reviewed: Callable[[dict[str, Any], bool], bool] | None = None,
        **kwargs: Any,
    ):
        super().__init__(master, fg_color=theme.CARD_BG, corner_radius=10, border_width=1, border_color=theme.BORDER, **kwargs)
        self.item = item
        self._expanded = False
        self._on_toggle_reviewed = on_toggle_reviewed

        priority = str(item.get("priority") or "NORMAL").upper()
        color = theme.PRIORITY_COLORS.get(priority, theme.NEUTRAL)
        self.reviewed = bool(int(item.get("reviewed") or 0))

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=12, pady=(10, 4))

        badge = ctk.CTkLabel(
            top,
            text=priority,
            fg_color=color,
            text_color="#0B1220" if priority in {"ACADEMIC", "NORMAL"} else "white",
            corner_radius=6,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
            width=78,
            height=24,
        )
        badge.pack(side="left")

        self.status_pill = ctk.CTkLabel(
            top,
            text="REVIEWED" if self.reviewed else "NEW",
            fg_color=theme.CARD_ALT_BG if self.reviewed else "#123B37",
            text_color=theme.MUTED_TEXT if self.reviewed else theme.PRIMARY,
            corner_radius=6,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10, weight="bold"),
            width=74,
            height=24,
        )
        self.status_pill.pack(side="left", padx=(8, 0))
        sender = str(item.get("sender") or "(unknown sender)")
        sender_label = ctk.CTkLabel(
            top,
            text=_shorten(sender, 42),
            text_color=theme.MUTED_TEXT,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12),
        )
        sender_label.pack(side="left", padx=(10, 0))

        ts = str(item.get("timestamp") or "")
        ts_label = ctk.CTkLabel(
            top,
            text=_shorten(ts, 25),
            text_color=theme.MUTED_TEXT,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11),
        )
        ts_label.pack(side="right")

        subject = str(item.get("subject") or "(no subject)")
        self.subject_label = ctk.CTkLabel(
            self,
            text=_shorten(subject, 120),
            text_color=theme.TEXT,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=14, weight="bold"),
            anchor="w",
            justify="left",
        )
        self.subject_label.pack(fill="x", padx=12, pady=(0, 6))

        attachments = item.get("attachments") or []
        if attachments:
            att_frame = ctk.CTkFrame(self, fg_color="transparent")
            att_frame.pack(fill="x", padx=12, pady=(0, 6))
            for name in attachments[:6]:
                chip = ctk.CTkLabel(
                    att_frame,
                    text=f"[ðŸ“Ž {_shorten(str(name), 36)}]",
                    fg_color=theme.CARD_ALT_BG,
                    text_color=theme.TEXT,
                    corner_radius=6,
                    font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11),
                    padx=8,
                    pady=4,
                )
                chip.pack(side="left", padx=(0, 6), pady=2)
            if len(attachments) > 6:
                more = ctk.CTkLabel(att_frame, text=f"+{len(attachments) - 6} more", text_color=theme.MUTED_TEXT)
                more.pack(side="left")

        snippet = str(item.get("snippet") or "").strip()
        self.detail_frame = ctk.CTkFrame(self, fg_color="transparent")
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(fill="x", padx=12, pady=(0, 10))
        self._toggle_btn = None
        self._mark_btn = ctk.CTkButton(
            actions,
            text="Mark new" if self.reviewed else "Mark reviewed",
            width=112,
            height=26,
            fg_color="transparent",
            hover_color=theme.CARD_ALT_BG,
            border_width=1,
            border_color=theme.BORDER,
            text_color=theme.MUTED_TEXT,
            command=self._toggle_reviewed,
        )
        self._mark_btn.pack(side="left")

        if snippet or item.get("matched_tags"):
            toggle = ctk.CTkButton(
                actions,
                text="Show details",
                width=100,
                height=26,
                fg_color="transparent",
                hover_color=theme.CARD_ALT_BG,
                border_width=1,
                border_color=theme.BORDER,
                text_color=theme.MUTED_TEXT,
                command=self._toggle,
            )
            toggle.pack(side="left", padx=(8, 0))
            self._toggle_btn = toggle

            if item.get("matched_tags"):
                tags = ", ".join(str(t) for t in item["matched_tags"])
                ctk.CTkLabel(
                    self.detail_frame,
                    text=f"Matched: {tags}",
                    text_color=theme.PRIMARY,
                    font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11),
                    anchor="w",
                    justify="left",
                    wraplength=820,
                ).pack(fill="x", padx=0, pady=(0, 4))
            if snippet:
                ctk.CTkLabel(
                    self.detail_frame,
                    text=snippet,
                    text_color=theme.MUTED_TEXT,
                    font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12),
                    anchor="w",
                    justify="left",
                    wraplength=820,
                ).pack(fill="x", padx=0)
        else:
            # spacer
            ctk.CTkFrame(self, fg_color="transparent", height=4).pack(fill="x")

    def _set_reviewed_ui(self, reviewed: bool) -> None:
        self.reviewed = bool(reviewed)
        self.item["reviewed"] = 1 if self.reviewed else 0
        self.status_pill.configure(
            text="REVIEWED" if self.reviewed else "NEW",
            fg_color=theme.CARD_ALT_BG if self.reviewed else "#123B37",
            text_color=theme.MUTED_TEXT if self.reviewed else theme.PRIMARY,
        )
        if hasattr(self, "_mark_btn"):
            self._mark_btn.configure(text="Mark new" if self.reviewed else "Mark reviewed")

    def _toggle_reviewed(self) -> None:
        target = not self.reviewed
        if self._on_toggle_reviewed is not None:
            if not self._on_toggle_reviewed(self.item, target):
                return
        self._set_reviewed_ui(target)

    def _toggle(self) -> None:
        self._expanded = not self._expanded
        if self._expanded:
            self.detail_frame.pack(fill="x", padx=12, pady=(0, 12))
            if self._toggle_btn is not None:
                self._toggle_btn.configure(text="Hide details")
            # Local-only: opening details marks as reviewed.
            if not self.reviewed:
                if self._on_toggle_reviewed is not None:
                    if not self._on_toggle_reviewed(self.item, True):
                        return
                self._set_reviewed_ui(True)
        else:
            self.detail_frame.pack_forget()
            if self._toggle_btn is not None:
                self._toggle_btn.configure(text="Show details")


class RuleTierEditor(ctk.CTkFrame):
    def __init__(self, master: Any, tier_name: str, tier_data: dict[str, Any], **kwargs: Any):
        super().__init__(master, fg_color="transparent", **kwargs)
        self.tier_name = tier_name
        self.vars: dict[str, tk.StringVar] = {}

        desc = ctk.CTkLabel(
            self,
            text=f"{tier_name} rules â€” comma-separated values. Matching is case-insensitive and uses the existing rule engine behavior.",
            text_color=theme.MUTED_TEXT,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12),
            anchor="w",
            justify="left",
        )
        desc.pack(fill="x", padx=4, pady=(4, 10))

        fields = [
            ("sender_contains", "Sender contains"),
            ("subject_keywords", "Subject keywords"),
            ("body_keywords", "Body keywords"),
            ("attachment_keywords", "Attachment keywords"),
        ]
        for key, label in fields:
            row = ctk.CTkFrame(self, fg_color=theme.CARD_BG, corner_radius=8)
            row.pack(fill="x", padx=0, pady=6)
            ctk.CTkLabel(
                row,
                text=label,
                width=160,
                anchor="w",
                text_color=theme.TEXT,
                font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold"),
            ).pack(side="left", padx=12, pady=12)
            var = tk.StringVar(value=", ".join(tier_data.get(key, []) or []))
            self.vars[key] = var
            entry = ctk.CTkEntry(
                row,
                textvariable=var,
                fg_color=theme.APP_BG,
                border_color=theme.BORDER,
                text_color=theme.TEXT,
                placeholder_text="value1, value2",
            )
            entry.pack(side="left", fill="x", expand=True, padx=(0, 12), pady=12)

        toggles = ctk.CTkFrame(self, fg_color="transparent")
        toggles.pack(fill="x", pady=(10, 4))
        self.suppress_var = tk.BooleanVar(value=bool(tier_data.get("suppress_toast", tier_name == "IGNORE")))
        self.suppress_cb = ctk.CTkCheckBox(
            toggles,
            text="Suppress toast notifications for this tier",
            variable=self.suppress_var,
            text_color=theme.TEXT,
            fg_color=theme.PRIMARY,
            hover_color=theme.PRIMARY_HOVER,
        )
        self.suppress_cb.pack(side="left", padx=4)

    def get_data(self) -> dict[str, Any]:
        return {
            "sender_contains": parse_keyword_input(self.vars["sender_contains"].get()),
            "subject_keywords": parse_keyword_input(self.vars["subject_keywords"].get()),
            "body_keywords": parse_keyword_input(self.vars["body_keywords"].get()),
            "attachment_keywords": parse_keyword_input(self.vars["attachment_keywords"].get()),
            "suppress_toast": bool(self.suppress_var.get()),
        }

class App(ctk.CTk):
    def __init__(self, tray_mode: bool = False) -> None:
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.title("Uni Mail Watch")
        self.geometry("1000x660")
        self.minsize(1000, 660)
        self.configure(fg_color=theme.APP_BG)

        icon_path = get_app_icon_path()
        if icon_path is not None:
            try:
                self.iconbitmap(str(icon_path))
            except (tk.TclError, OSError):
                # Icon is cosmetic; continue without it if unsupported.
                pass

        self.tray_mode = bool(tray_mode)
        self._busy = False
        self._check_lock = threading.Lock()
        self._status_text = tk.StringVar(value="Ready")
        self._status_color = theme.MUTED_TEXT
        self._last_check_text = tk.StringVar(value="Last check: never")
        self._filter_priority = "ALL"
        self._search_text = tk.StringVar(value="")
        self._search_text.trace_add("write", lambda *_: self.refresh_inbox())
        self._tray_icon = None  # set by tray.py when running in tray mode
        self._tray_on_urgent = None  # optional callback(bool) set by tray.py
        self._after_ids: list[str] = []
        self._closing = False

        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_layout()
        # Single global wheel binding with safe bounds checking; works for standard
        # mouse wheels over cards, labels, and buttons in the inbox list.
        self.bind_all("<MouseWheel>", self._on_mail_list_scroll, add="+")
        # Keyboard scrolling fallback for the Inbox tab.
        self.bind_all("<Up>", self._on_inbox_key_scroll, add="+")
        self.bind_all("<Down>", self._on_inbox_key_scroll, add="+")
        self.bind_all("<Prior>", self._on_inbox_key_scroll, add="+")
        self.bind_all("<Next>", self._on_inbox_key_scroll, add="+")

        env_path = get_env_path()
        self._first_run = should_open_settings_on_startup(env_path)
        if self._first_run:
            # No .env yet: land on Settings (no IMAP fetch/sync happens on startup).
            self._show_settings_onboarding_banner()
            self.show_tab("Settings")
            self.refresh_all()
        else:
            self.show_tab("Inbox & Digests")
            self.refresh_all()
        self._schedule_after(1500, self._refresh_status_async)

    # ---------------- layout ----------------
    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.sidebar = ctk.CTkFrame(self, fg_color=theme.SIDEBAR_BG, corner_radius=0, width=240)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        header = ctk.CTkLabel(
            self.sidebar,
            text="Uni Mail Watch",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=24, weight="bold"),
            text_color=theme.TEXT,
        )
        header.pack(anchor="w", padx=20, pady=(24, 4))

        sub = ctk.CTkLabel(
            self.sidebar,
            text="Local mail monitor",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12),
            text_color=theme.MUTED_TEXT,
        )
        sub.pack(anchor="w", padx=20, pady=(0, 12))

        self.status_pill = ctk.CTkLabel(
            self.sidebar,
            text="\u25cf Idle",
            fg_color=theme.CARD_BG,
            text_color=theme.MUTED_TEXT,
            corner_radius=999,
            padx=12,
            pady=6,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12),
        )
        self.status_pill.pack(anchor="w", padx=20, pady=(0, 6))

        self.last_check_label = ctk.CTkLabel(
            self.sidebar,
            textvariable=self._last_check_text,
            text_color=theme.MUTED_TEXT,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11),
            wraplength=200,
            justify="left",
        )
        self.last_check_label.pack(anchor="w", padx=20, pady=(0, 20))

        nav_label = ctk.CTkLabel(
            self.sidebar,
            text="NAVIGATION",
            text_color=theme.MUTED_TEXT,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
        )
        nav_label.pack(anchor="w", padx=20, pady=(0, 8))

        self.nav_buttons: dict[str, ctk.CTkButton] = {}
        for name in ("Inbox & Digests", "Rule Editor", "Settings", "Logs & Health"):
            btn = ctk.CTkButton(
                self.sidebar,
                text=name,
                anchor="w",
                height=40,
                fg_color="transparent",
                hover_color=theme.CARD_BG,
                text_color=theme.TEXT,
                font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13),
                command=lambda n=name: self.show_tab(n),
            )
            btn.pack(fill="x", padx=12, pady=4)
            self.nav_buttons[name] = btn

        spacer = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        spacer.pack(fill="both", expand=True)

        self.check_btn = ctk.CTkButton(
            self.sidebar,
            text="Check Mail Now",
            height=44,
            fg_color=theme.PRIMARY,
            hover_color=theme.PRIMARY_HOVER,
            text_color="#062925",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=14, weight="bold"),
            command=self.run_check_now,
        )
        self.check_btn.pack(fill="x", padx=16, pady=(8, 10))

        hint = ctk.CTkLabel(
            self.sidebar,
            text="Runs fetch -> classify -> notify -> DB in a background thread.",
            text_color=theme.MUTED_TEXT,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10),
            wraplength=200,
            justify="left",
        )
        hint.pack(anchor="w", padx=20, pady=(4, 12))

        self.main = ctk.CTkFrame(self, fg_color=theme.APP_BG, corner_radius=0)
        self.main.grid(row=0, column=1, sticky="nsew")
        self.main.grid_rowconfigure(1, weight=1)
        self.main.grid_columnconfigure(0, weight=1)

        self.page_title = ctk.CTkLabel(
            self.main,
            text="",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=28, weight="bold"),
            text_color=theme.TEXT,
        )
        self.page_title.grid(row=0, column=0, sticky="w", padx=28, pady=(24, 8))

        self.pages: dict[str, ctk.CTkFrame] = {}
        self.pages["Inbox & Digests"] = self._build_inbox_page(self.main)
        self.pages["Rule Editor"] = self._build_rules_page(self.main)
        self.pages["Settings"] = self._build_settings_page(self.main)
        self.pages["Logs & Health"] = self._build_logs_page(self.main)
        for page in self.pages.values():
            page.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 20))
            page.grid_remove()

    def _build_inbox_page(self, master: ctk.CTkFrame) -> ctk.CTkFrame:
        page = ctk.CTkFrame(master, fg_color="transparent")

        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill="x", pady=(0, 10))

        self.search_entry = ctk.CTkEntry(
            top,
            textvariable=self._search_text,
            placeholder_text="Search subject or sender...",
            width=340,
            height=36,
            fg_color=theme.CARD_BG,
            border_color=theme.BORDER,
            text_color=theme.TEXT,
        )
        self.search_entry.pack(side="left", padx=(0, 10))

        self.filter_buttons: dict[str, ctk.CTkButton] = {}
        filters = ctk.CTkFrame(top, fg_color="transparent")
        filters.pack(side="left", padx=(0, 10))
        for name in PRIORITY_FILTERS:
            btn = ctk.CTkButton(
                filters,
                text=name,
                width=74,
                height=32,
                fg_color=theme.CARD_BG,
                hover_color=theme.CARD_ALT_BG,
                border_width=1,
                border_color=theme.BORDER,
                text_color=theme.TEXT,
                font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
                command=lambda n=name: self._set_filter(n),
            )
            btn.pack(side="left", padx=3)
            self.filter_buttons[name] = btn

        open_digest_btn = ctk.CTkButton(
            top,
            text="Open Today's Digest (.md)",
            height=34,
            fg_color=theme.CARD_BG,
            hover_color=theme.CARD_ALT_BG,
            border_width=1,
            border_color=theme.PRIMARY,
            text_color=theme.PRIMARY,
            command=self.open_today_digest,
        )
        open_digest_btn.pack(side="right")

        self.inbox_summary = ctk.CTkLabel(
            page,
            text="",
            text_color=theme.MUTED_TEXT,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12),
            anchor="w",
        )
        self.inbox_summary.pack(fill="x", pady=(0, 8))

        self.inbox_scroll = ctk.CTkScrollableFrame(page, fg_color="transparent")
        self.inbox_scroll.pack(fill="both", expand=True)
        # Alias used by scroll handler/tests; also bind directly on the canvas so
        # Windows touchpad/wheel events over the scroll viewport are handled.
        self.mail_list_frame = self.inbox_scroll
        canvas = getattr(self.mail_list_frame, "_parent_canvas", None)
        if canvas is not None:
            canvas.bind("<MouseWheel>", self._on_mail_list_scroll, add="+")
            canvas.bind("<TouchpadScroll>", self._on_mail_list_scroll, add="+")
        return page

    def _on_mail_list_scroll(self, event: Any) -> str | None:
        """Scroll the active scrollable area on standard mouse wheel events.

        Bound globally so hovering over child widgets still scrolls. Uses safe
        bounds checking against the active/visible scroll frame.
        """
        frames: list[Any] = []
        active = getattr(self, "_active_page", None)
        if active == "Settings":
            frames = [getattr(self, "settings_scroll", None)]
        elif active == "Inbox & Digests":
            frames = [getattr(self, "mail_list_frame", None) or getattr(self, "inbox_scroll", None)]
        else:
            frames = [getattr(self, "settings_scroll", None), getattr(self, "mail_list_frame", None) or getattr(self, "inbox_scroll", None)]

        frame = None
        x_root = int(getattr(event, "x_root", -1))
        y_root = int(getattr(event, "y_root", -1))
        for candidate in frames:
            if candidate is None:
                continue
            try:
                if not candidate.winfo_ismapped():
                    continue
                left = candidate.winfo_rootx()
                top = candidate.winfo_rooty()
                right = left + candidate.winfo_width()
                bottom = top + candidate.winfo_height()
            except tk.TclError:
                continue
            if left <= x_root < right and top <= y_root < bottom:
                frame = candidate
                break
        if frame is None:
            return None

        delta = int(getattr(event, "delta", 0) or 0)
        if delta == 0:
            return None

        units = int(-delta / 120)
        if units == 0:
            units = -1 if delta > 0 else 1

        canvas = getattr(frame, "_parent_canvas", None)
        if canvas is None:
            return None
        canvas.yview_scroll(units, "units")
        return "break"

    def _scroll_mail_list_units(self, units: int) -> str | None:
        frame = getattr(self, "mail_list_frame", None) or getattr(self, "inbox_scroll", None)
        if frame is None or units == 0:
            return None
        canvas = getattr(frame, "_parent_canvas", None)
        if canvas is None:
            return None
        canvas.yview_scroll(units, "units")
        return "break"

    def _on_inbox_key_scroll(self, event: Any) -> str | None:
        if getattr(self, "_active_page", None) != "Inbox & Digests":
            return None
        widget = getattr(event, "widget", None)
        try:
            if isinstance(widget, (tk.Entry, tk.Text)):
                return None
            widget_name = widget.winfo_class() if widget is not None else ""
            if widget_name in {"Entry", "Text", "TEntry"}:
                return None
        except Exception:
            pass

        key = getattr(event, "keysym", "")
        if key == "Down":
            return self._scroll_mail_list_units(1)
        if key == "Up":
            return self._scroll_mail_list_units(-1)
        if key in ("Next", "Prior"):
            frame = getattr(self, "mail_list_frame", None) or getattr(self, "inbox_scroll", None)
            if frame is None:
                return None
            try:
                height = max(int(frame.winfo_height()), 1)
            except Exception:
                height = 400
            units = max(3, height // 60)
            return self._scroll_mail_list_units(units if key == "Next" else -units)
        return None

    def _build_rules_page(self, master: ctk.CTkFrame) -> ctk.CTkFrame:
        page = ctk.CTkFrame(master, fg_color="transparent")

        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill="x", pady=(0, 10))
        ctk.CTkLabel(
            top,
            text="Edit classification rules used by the live RuleEngine. Changes are validated before saving.",
            text_color=theme.MUTED_TEXT,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12),
        ).pack(side="left")

        self.save_rules_btn = ctk.CTkButton(
            top,
            text="Save Rules",
            fg_color=theme.PRIMARY,
            hover_color=theme.PRIMARY_HOVER,
            text_color="#062925",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold"),
            command=self.save_rules,
        )
        self.save_rules_btn.pack(side="right")

        self.reload_rules_btn = ctk.CTkButton(
            top,
            text="Reload",
            fg_color=theme.CARD_BG,
            hover_color=theme.CARD_ALT_BG,
            border_width=1,
            border_color=theme.BORDER,
            text_color=theme.TEXT,
            command=self.load_rules_editor,
        )
        self.reload_rules_btn.pack(side="right", padx=8)

        self.rules_tabview = ctk.CTkTabview(page, fg_color=theme.CARD_BG, segmented_button_selected_color=theme.PRIMARY,
                                            segmented_button_selected_hover_color=theme.PRIMARY_HOVER,
                                            segmented_button_unselected_color=theme.CARD_ALT_BG,
                                            segmented_button_unselected_hover_color=theme.BORDER)
        self.rules_tabview.pack(fill="both", expand=True)
        self.rule_editors: dict[str, RuleTierEditor] = {}
        for tier in _PRIORITY_TIERS:
            self.rules_tabview.add(tier)
        return page

    def _build_settings_page(self, master: ctk.CTkFrame) -> ctk.CTkFrame:
        page = ctk.CTkFrame(master, fg_color=theme.CARD_BG, corner_radius=14, border_width=1, border_color=theme.BORDER)
        page.grid_rowconfigure(2, weight=1)
        page.grid_columnconfigure(0, weight=1)
        self._settings_busy = False
        self._settings_entries: dict[str, ctk.CTkEntry] = {}

        # Row 0: optional onboarding banner (hidden by default).
        self.settings_onboarding_banner = ctk.CTkFrame(
            page,
            fg_color=theme.PRIMARY_SOFT,
            corner_radius=10,
            border_width=1,
            border_color=theme.PRIMARY,
        )
        self.settings_onboarding_label = ctk.CTkLabel(
            self.settings_onboarding_banner,
            text="Welcome! Enter your webmail settings below and click Save Settings to get started.",
            text_color=theme.TEXT,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            anchor="w",
            justify="left",
            wraplength=760,
        )
        self.settings_onboarding_label.pack(fill="x", padx=12, pady=10)
        # Shown on first run via grid(); hidden on save via grid_remove().

        # Row 1: fixed header.
        header = ctk.CTkFrame(page, fg_color="transparent")
        header.grid(row=1, column=0, sticky="ew", padx=16, pady=(14, 8))
        header.grid_columnconfigure(0, weight=1)
        self._settings_header = header
        ctk.CTkLabel(
            header,
            text="Edit .env settings used by the app. Save writes to the active data location; Test Connection runs a read-only IMAP login.",
            text_color=theme.MUTED_TEXT,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12),
            anchor="w",
            justify="left",
            wraplength=620,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 12))
        ctk.CTkButton(
            header,
            text="Reload",
            width=90,
            fg_color=theme.CARD_ALT_BG,
            hover_color="#2A4B66",
            command=self.load_settings_form,
        ).grid(row=0, column=1, sticky="e")

        # Row 2: scrollable form.
        self.settings_scroll = ctk.CTkScrollableFrame(page, fg_color="transparent")
        self.settings_scroll.grid(row=2, column=0, sticky="nsew", padx=16, pady=(4, 8))
        form = self.settings_scroll
        form.grid_columnconfigure(1, weight=1)

        row = 0
        def add_row(label: str, key: str, *, show: str | None = None, hint: str = "") -> ctk.CTkEntry:
            nonlocal row
            ctk.CTkLabel(form, text=label, text_color=theme.TEXT, font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold")).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=8)
            entry = ctk.CTkEntry(form, height=36, fg_color=theme.APP_BG, border_color=theme.BORDER, text_color=theme.TEXT, show=show)
            entry.grid(row=row, column=1, sticky="ew", pady=8)
            self._settings_entries[key] = entry
            if hint:
                ctk.CTkLabel(form, text=hint, text_color=theme.MUTED_TEXT, font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10)).grid(row=row + 1, column=1, sticky="w", pady=(0, 2))
                row += 2
            else:
                row += 1
            return entry

        add_row("IMAP Host", "UNI_IMAP_HOST", hint="Example: mail.example.edu")
        add_row("IMAP Port", "UNI_IMAP_PORT", hint="Usually 993 (SSL)")
        add_row("Email / Username", "UNI_USERNAME")

        ctk.CTkLabel(form, text="Password", text_color=theme.TEXT, font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold")).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=8)
        pw_wrap = ctk.CTkFrame(form, fg_color="transparent")
        pw_wrap.grid(row=row, column=1, sticky="ew", pady=8)
        pw_wrap.grid_columnconfigure(0, weight=1)
        self._password_visible = False
        pw_entry = ctk.CTkEntry(pw_wrap, height=36, fg_color=theme.APP_BG, border_color=theme.BORDER, text_color=theme.TEXT, show="*")
        pw_entry.grid(row=0, column=0, sticky="ew")
        self._settings_entries["UNI_PASSWORD"] = pw_entry
        self._pw_toggle_btn = ctk.CTkButton(pw_wrap, text="Show", width=72, fg_color=theme.CARD_ALT_BG, hover_color="#2A4B66", command=self._toggle_password_visibility)
        self._pw_toggle_btn.grid(row=0, column=1, padx=(8, 0))
        row += 1

        add_row("Webmail URL", "UNI_WEBMAIL_URL", hint="Optional — defaults to https://<IMAP Host>")
        add_row("Lookback Days", "LOOKBACK_DAYS", hint="How many days back to scan for mail")
        add_row("DB Path", "DB_PATH", hint="Local SQLite file (default uses app data location)")
        add_row("Retention Days", "RETENTION_DAYS", hint="Delete local records/digests older than this")

        # Row 3: pinned footer.
        footer = ctk.CTkFrame(page, fg_color="transparent")
        footer.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 14))
        footer.grid_columnconfigure(2, weight=1)

        self.settings_save_btn = ctk.CTkButton(footer, text="Save Settings", width=130, fg_color=theme.PRIMARY, hover_color=theme.PRIMARY_HOVER, text_color="#062925", command=self.save_settings)
        self.settings_save_btn.grid(row=0, column=0, sticky="w")
        self.settings_test_btn = ctk.CTkButton(footer, text="Test Connection", width=140, fg_color=theme.CARD_ALT_BG, hover_color="#2A4B66", border_width=1, border_color=theme.PRIMARY, text_color=theme.PRIMARY, command=self.test_connection)
        self.settings_test_btn.grid(row=0, column=1, sticky="w", padx=8)
        ctk.CTkLabel(footer, text=f"File: {ENV_PATH}", text_color=theme.MUTED_TEXT, font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10), anchor="w", justify="left").grid(row=0, column=2, sticky="ew", padx=(8, 0))

        self.settings_status = ctk.CTkLabel(footer, text="", text_color=theme.MUTED_TEXT, font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12), anchor="w", justify="left", wraplength=700)
        self.settings_status.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 0))

        canvas = getattr(self.settings_scroll, "_parent_canvas", None)
        if canvas is not None:
            canvas.bind("<MouseWheel>", self._on_mail_list_scroll, add="+")
            canvas.bind("<TouchpadScroll>", self._on_mail_list_scroll, add="+")

        self.load_settings_form()
        return page

    def _build_logs_page(self, master: ctk.CTkFrame) -> ctk.CTkFrame:
        page = ctk.CTkFrame(master, fg_color="transparent")

        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill="x", pady=(0, 10))
        ctk.CTkLabel(
            top,
            text="Local health and logs. No IMAP connection is made by this page.",
            text_color=theme.MUTED_TEXT,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12),
        ).pack(side="left")
        ctk.CTkButton(
            top,
            text="Refresh",
            fg_color=theme.CARD_BG,
            hover_color=theme.CARD_ALT_BG,
            border_width=1,
            border_color=theme.BORDER,
            text_color=theme.TEXT,
            command=self.refresh_health,
        ).pack(side="right")

        cards = ctk.CTkFrame(page, fg_color="transparent")
        cards.pack(fill="x", pady=(0, 10))
        cards.grid_columnconfigure((0, 1, 2, 3), weight=1)
        self.metric_labels: dict[str, ctk.CTkLabel] = {}
        metrics = [
            ("db", "Database"),
            ("total", "Tracked emails"),
            ("last", "Last check (UTC)"),
            ("task", "Scheduled task"),
        ]
        for col, (key, title) in enumerate(metrics):
            card = ctk.CTkFrame(cards, fg_color=theme.CARD_BG, corner_radius=10, border_width=1, border_color=theme.BORDER)
            card.grid(row=0, column=col, sticky="nsew", padx=6)
            ctk.CTkLabel(card, text=title, text_color=theme.MUTED_TEXT, font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11)).pack(anchor="w", padx=12, pady=(10, 2))
            value = ctk.CTkLabel(card, text="-", text_color=theme.TEXT, font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold"), wraplength=220, justify="left")
            value.pack(anchor="w", padx=12, pady=(0, 10))
            self.metric_labels[key] = value

        logs = ctk.CTkFrame(page, fg_color="transparent")
        logs.pack(fill="both", expand=True)
        logs.grid_columnconfigure(0, weight=1)
        logs.grid_columnconfigure(1, weight=1)
        logs.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(logs, text="logs/watch.log", text_color=theme.TEXT, font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold")).grid(row=0, column=0, sticky="w", padx=6, pady=(0, 4))
        ctk.CTkLabel(logs, text="logs/scheduler_errors.log", text_color=theme.TEXT, font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold")).grid(row=0, column=1, sticky="w", padx=6, pady=(0, 4))

        self.watch_log_box = ctk.CTkTextbox(logs, fg_color=theme.CARD_BG, border_color=theme.BORDER, border_width=1, text_color=theme.TEXT, font=ctk.CTkFont(family=theme.MONO_FAMILY, size=12), wrap="none")
        self.watch_log_box.grid(row=1, column=0, sticky="nsew", padx=(0, 6))
        self.scheduler_log_box = ctk.CTkTextbox(logs, fg_color=theme.CARD_BG, border_color=theme.BORDER, border_width=1, text_color=theme.TEXT, font=ctk.CTkFont(family=theme.MONO_FAMILY, size=12), wrap="none")
        self.scheduler_log_box.grid(row=1, column=1, sticky="nsew", padx=(6, 0))
        return page

    # ---------------- navigation / state ----------------
    def show_tab(self, name: str) -> None:
        self.page_title.configure(text=name)
        for tab_name, btn in self.nav_buttons.items():
            active = tab_name == name
            btn.configure(
                fg_color=theme.CARD_BG if active else "transparent",
                text_color=theme.PRIMARY if active else theme.TEXT,
                border_width=1 if active else 0,
                border_color=theme.PRIMARY if active else theme.BORDER,
            )
        for tab_name, page in self.pages.items():
            if tab_name == name:
                page.grid()
            else:
                page.grid_remove()
        if name == "Logs & Health":
            self.refresh_health()

    def _set_status(self, text: str, color: str | None = None) -> None:
        color = color or theme.MUTED_TEXT
        self.status_pill.configure(text=f"\u25cf {text}", text_color=color)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        if busy:
            self.check_btn.configure(state="disabled", text="Checking...", fg_color=theme.NEUTRAL)
            self._set_status("Checking mail...", theme.WARNING)
        else:
            self.check_btn.configure(state="normal", text="Check Mail Now", fg_color=theme.PRIMARY)
            self._set_status("Ready", theme.SUCCESS)

    def _set_filter(self, name: str) -> None:
        self._filter_priority = name
        for key, btn in self.filter_buttons.items():
            active = key == name
            btn.configure(
                fg_color=theme.PRIMARY if active else theme.CARD_BG,
                text_color="#062925" if active else theme.TEXT,
                border_color=theme.PRIMARY if active else theme.BORDER,
            )
        self.refresh_inbox()

    # ---------------- data refresh ----------------
    def refresh_all(self) -> None:
        self.load_rules_editor()
        self.refresh_inbox()
        self.refresh_health()
        self._set_filter(self._filter_priority)

    def _set_message_reviewed(self, item: dict[str, Any], reviewed: bool) -> bool:
        """Persist local reviewed status in mail_state.db. No IMAP/server flags."""
        message_id = str(item.get("message_id") or "").strip()
        db_resolved = _resolve_db_path()
        db_resolved = db_resolved if Path(db_resolved).is_absolute() else str(REPO_ROOT / db_resolved)
        if not message_id:
            # Best-effort fallback for older digest entries without Message-ID.
            try:
                with StateDB(db_resolved, read_only=True) as db:
                    rows = db.get_recent(500)
            except Exception:
                rows = []
            wanted_subject = str(item.get("subject") or "").strip()
            wanted_sender = str(item.get("sender") or "").strip()
            for row in rows:
                if str(row.get("subject") or "").strip() == wanted_subject and str(row.get("sender") or "").strip() == wanted_sender:
                    message_id = str(row.get("message_id") or "").strip()
                    if message_id:
                        break
        if not message_id:
            # No DB row to update (e.g. digest-only item); keep UI state local.
            item["reviewed"] = 1 if reviewed else 0
            return True
        try:
            with StateDB(db_resolved) as db:
                db.mark_reviewed(message_id, reviewed=reviewed)
            item["message_id"] = message_id
            item["reviewed"] = 1 if reviewed else 0
            return True
        except Exception as exc:
            messagebox.showerror("Could not update status", _safe_error_message(exc))
            return False

    def refresh_inbox(self) -> None:
        for child in self.inbox_scroll.winfo_children():
            child.destroy()

        items = load_inbox_items()
        query = self._search_text.get()
        priority_filter = self._filter_priority
        filtered = filter_inbox_items(items, query=query, priority=priority_filter)

        total = len(items)
        source = "today/recent digests" if any(i.get("source") == "digest" for i in items) else "local DB history (no digests found yet)"
        self.inbox_summary.configure(
            text=f"Showing {len(filtered)} of {total} item(s). Source: {source}."
        )

        if not filtered:
            empty = ctk.CTkFrame(self.inbox_scroll, fg_color=theme.CARD_BG, corner_radius=10, border_width=1, border_color=theme.BORDER)
            empty.pack(fill="x", pady=8)
            msg = "No emails match the current filters." if total else "No tracked emails yet. Run 'Check Mail Now' (with credentials configured) or wait for the scheduled task."
            ctk.CTkLabel(empty, text=msg, text_color=theme.MUTED_TEXT, font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13), wraplength=800, justify="left").pack(anchor="w", padx=16, pady=18)
            return

        for item in filtered[:200]:
            def _toggle(target_item=item, reviewed=False):
                # Local DB only; no IMAP flags touched. Cards update their pill in place.
                if not self._set_message_reviewed(target_item, reviewed):
                    return False
                if self._filter_priority == "NEW" and reviewed:
                    self.refresh_inbox()
                return True
            card = EmailCard(self.inbox_scroll, item, on_toggle_reviewed=_toggle)
            card.pack(fill="x", pady=6)

    def refresh_health(self) -> None:
        snapshot = get_status_snapshot()
        db_text = f"{Path(snapshot['db_path']).name} ({snapshot['db_size']})" if snapshot["db_exists"] else f"{Path(snapshot['db_path']).name} (not created yet)"
        self.metric_labels["db"].configure(text=db_text)
        total = snapshot["total"]
        extra = f"24h: {snapshot['last_24h']} | 7d: {snapshot['last_7d']}"
        self.metric_labels["total"].configure(text=f"{total}  ({extra})")
        last = str(snapshot.get("last_check") or "(none)")
        self.metric_labels["last"].configure(text=_format_last_check(last))
        self.metric_labels["task"].configure(text=_shorten(str(snapshot.get("task_status") or "unknown"), 90))
        self._last_check_text.set(f"Last check: {_format_last_check(last)}")

        self._set_textbox(self.watch_log_box, snapshot.get("watch_log", ""))
        self._set_textbox(self.scheduler_log_box, snapshot.get("scheduler_log", ""))

    def _schedule_after(self, ms: int, callback):
        """Schedule a Tk callback and track its id for clean shutdown."""
        if self._closing:
            return None
        def wrapped():
            try:
                self._after_ids.remove(after_id)
            except ValueError:
                pass
            if not self._closing:
                callback()
        after_id = self.after(ms, wrapped)
        self._after_ids.append(after_id)
        return after_id

    def _cancel_after_callbacks(self) -> None:
        for after_id in list(self._after_ids):
            try:
                self.after_cancel(after_id)
            except Exception:
                pass
        self._after_ids.clear()

    def _refresh_status_async(self) -> None:
        # lightweight periodic status refresh (local only)
        def work() -> None:
            snap = get_status_snapshot()
            try:
                self.after(0, lambda: self._apply_status_snapshot(snap))
            except Exception:
                pass

        threading.Thread(target=work, daemon=True, name="status-refresh").start()
        self._schedule_after(30000, self._refresh_status_async)

    def _apply_status_snapshot(self, snapshot: dict[str, Any]) -> None:
        last = str(snapshot.get("last_check") or "(none)")
        self._last_check_text.set(f"Last check: {_format_last_check(last)}")
        # Only update metrics if logs page is visible to avoid churn.
        try:
            if str(self.page_title.cget("text")) == "Logs & Health":
                db_text = f"{Path(snapshot['db_path']).name} ({snapshot['db_size']})" if snapshot["db_exists"] else f"{Path(snapshot['db_path']).name} (not created yet)"
                self.metric_labels["db"].configure(text=db_text)
                total = snapshot["total"]
                extra = f"24h: {snapshot['last_24h']} | 7d: {snapshot['last_7d']}"
                self.metric_labels["total"].configure(text=f"{total}  ({extra})")
                self.metric_labels["last"].configure(text=_format_last_check(last))
                self.metric_labels["task"].configure(text=_shorten(str(snapshot.get("task_status") or "unknown"), 90))
        except Exception:
            pass

    @staticmethod
    def _set_textbox(box: ctk.CTkTextbox, text: str) -> None:
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text or "(empty)")
        box.configure(state="disabled")

    # ---------------- window / tray integration ----------------
    def _on_close(self) -> None:
        if self.tray_mode:
            # Hide to tray instead of exiting. tray.py owns the process.
            try:
                self.withdraw()
            except Exception:
                pass
        else:
            self.shutdown()

    def shutdown(self) -> None:
        """Cancel pending callbacks and destroy the window cleanly."""
        if self._closing:
            return
        self._closing = True
        self._cancel_after_callbacks()
        try:
            self.quit()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass

    def show_from_tray(self) -> None:
        """Bring the window back when launched/managed by tray.py."""
        try:
            self.deiconify()
            self.lift()
            self.focus_force()
            # On Windows, briefly set topmost to ensure it appears above others.
            self.attributes("-topmost", True)
            self._schedule_after(200, lambda: self.attributes("-topmost", False))
        except Exception:
            pass

    def request_check_from_tray(self) -> None:
        """Called by tray.py to trigger a manual check in the GUI context."""
        # run_check_now() already guards concurrent runs.
        self.run_check_now()

    def set_tray_icon(self, icon: Any) -> None:
        self._tray_icon = icon

    def set_tray_urgent_callback(self, callback: Any) -> None:
        """Callback signature: callback(urgent_found: bool) -> None."""
        self._tray_on_urgent = callback

    # ---------------- actions ----------------
    def open_today_digest(self) -> None:
        today = datetime.now().astimezone().date().isoformat()
        path = (DIGEST_DIR / f"{today}.md").resolve()
        if not path.exists():
            # fall back to latest digest
            if DIGEST_DIR.is_dir():
                candidates = sorted(DIGEST_DIR.glob("*.md"), key=lambda p: p.name, reverse=True)
                if candidates:
                    path = candidates[0].resolve()
                else:
                    messagebox.showinfo("No digest", "No digest files were found in the digests/ folder yet.")
                    return
            else:
                messagebox.showinfo("No digest", "No digest files were found yet.")
                return
        try:
            if not _is_safe_local_digest_path(path):
                raise ValueError("Refusing to open a path outside the digests folder.")
            open_path(path)
        except Exception as exc:
            messagebox.showerror("Could not open digest", _safe_error_message(exc))

    def run_check_now(self) -> None:
        if self._closing:
            return
        with self._check_lock:
            if self._busy:
                return
            self._busy = True
        self._set_busy_ui(True)

        def work() -> None:
            try:
                result = self._run_pipeline()
            except Exception as exc:
                message = _safe_error_message(exc)
                self.after(0, lambda m=message: self._on_check_done(False, f"Error: {m}"))
                return
            self.after(0, lambda r=result: self._on_check_done(True, r))

        threading.Thread(target=work, daemon=True, name="mail-check-ui").start()

    def _set_busy_ui(self, busy: bool) -> None:
        if busy:
            self.check_btn.configure(state="disabled", text="Checking...", fg_color=theme.NEUTRAL)
            self._set_status("Checking mail...", theme.WARNING)
        else:
            self.check_btn.configure(state="normal", text="Check Mail Now", fg_color=theme.PRIMARY)
            self._set_status("Ready", theme.SUCCESS)

    def _run_pipeline(self) -> str:
        # Load env/config (may raise ValueError if creds missing)
        config = Config.from_env()
        result = run_mail_check(
            config=config,
            rules_path=RULES_PATH,
            digest_dir=DIGEST_DIR,
            fetch_fn=fetch_recent_emails,
            notify_fn=notify_new_emails,
            prune_digests_fn=prune_old_digests,
        )

        # Inform tray (if any) about urgent status.
        if self._tray_on_urgent is not None:
            try:
                self._tray_on_urgent(bool(result.get("urgent_found")))
            except Exception:
                pass
        return str(result["message"])

    def _on_check_done(self, ok: bool, message: str) -> None:
        with self._check_lock:
            self._busy = False
        self._set_busy_ui(False)
        if ok:
            self._set_status("Ready", theme.SUCCESS)
            self.refresh_inbox()
            self.refresh_health()
            # Non-blocking status in title bar area via summary; also show info for visibility.
            self.inbox_summary.configure(text=message)
        else:
            self._set_status("Error", theme.DANGER)
            messagebox.showerror("Mail check failed", _safe_error_message(Exception(message)))
            self.refresh_health()

    # ---------------- settings ----------------
    def _show_settings_onboarding_banner(self) -> None:
        banner = getattr(self, "settings_onboarding_banner", None)
        if banner is not None and not banner.winfo_manager():
            banner.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 0))

    def _hide_settings_onboarding_banner(self) -> None:
        banner = getattr(self, "settings_onboarding_banner", None)
        if banner is not None and banner.winfo_manager():
            banner.grid_remove()

    def load_settings_form(self) -> None:
        try:
            values = read_env_settings(ENV_PATH)
        except Exception as exc:
            if hasattr(self, "settings_status"):
                self._set_settings_status(f"Could not load settings: {_safe_error_message(exc)}", theme.DANGER)
            return
        for key, entry in getattr(self, "_settings_entries", {}).items():
            entry.delete(0, "end")
            entry.insert(0, str(values.get(key, "")))
        if hasattr(self, "settings_status"):
            self._set_settings_status(f"Loaded settings from {ENV_PATH}", theme.MUTED_TEXT)

    def _set_settings_status(self, message: str, color: str) -> None:
        if hasattr(self, "settings_status"):
            self.settings_status.configure(text=message, text_color=color)

    def _toggle_password_visibility(self) -> None:
        self._password_visible = not getattr(self, "_password_visible", False)
        entry = self._settings_entries.get("UNI_PASSWORD")
        if entry is not None:
            entry.configure(show="" if self._password_visible else "*")
        if hasattr(self, "_pw_toggle_btn"):
            self._pw_toggle_btn.configure(text="Hide" if self._password_visible else "Show")

    def _collect_settings_form(self) -> dict[str, str]:
        return {key: entry.get().strip() for key, entry in self._settings_entries.items()}

    def save_settings(self) -> None:
        values = self._collect_settings_form()
        try:
            save_env_settings(values, ENV_PATH, reload=True)
        except ValueError as exc:
            self._set_settings_status(f"Invalid setting: {_safe_error_message(exc)}", theme.DANGER)
            return
        except Exception as exc:
            self._set_settings_status(f"Save failed: {_safe_error_message(exc)}", theme.DANGER)
            return
        status = f"Saved to {ENV_PATH}"
        password = values.get("UNI_PASSWORD", "")
        username = values.get("UNI_USERNAME", "").strip()
        if password and username:
            try:
                from src.config import _get_password as _get_keyring_password

                if _get_keyring_password(username):
                    status += " (password stored in Windows Credential Manager)"
            except Exception:
                pass
        self._set_settings_status(status, theme.SUCCESS)
        self._hide_settings_onboarding_banner()
        self._first_run = False
        # Refresh visible paths/status that depend on env-backed values.
        try:
            self.refresh_health()
        except Exception:
            pass

    def _set_settings_busy(self, busy: bool) -> None:
        self._settings_busy = busy
        state = "disabled" if busy else "normal"
        if hasattr(self, "settings_save_btn"):
            self.settings_save_btn.configure(state=state)
        if hasattr(self, "settings_test_btn"):
            self.settings_test_btn.configure(state=state, text="Testing..." if busy else "Test Connection")

    def test_connection(self) -> None:
        if getattr(self, "_settings_busy", False):
            return
        values = self._collect_settings_form()
        try:
            port = int(values.get("UNI_IMAP_PORT", ""))
        except ValueError:
            self._set_settings_status("Invalid setting: UNI_IMAP_PORT must be an integer.", theme.DANGER)
            return
        host = values.get("UNI_IMAP_HOST", "").strip()
        username = values.get("UNI_USERNAME", "").strip()
        password = values.get("UNI_PASSWORD", "")
        if not host or not username or not password:
            self._set_settings_status("IMAP host, username, and password are required to test the connection.", theme.WARNING)
            return

        self._set_settings_busy(True)
        self._set_settings_status("Testing IMAP connection (read-only login)...", theme.WARNING)

        def work() -> None:
            try:
                test_imap_connection(
                    host,
                    port,
                    username,
                    password,
                    ssl_context=build_imap_ssl_context(),
                )
            except Exception as exc:
                msg = _safe_error_message(exc)
                self.after(0, lambda m=msg: self._on_test_connection_done(False, m))
                return
            self.after(0, lambda: self._on_test_connection_done(True, "Connection successful (IMAP login + read-only INBOX select + logout OK)."))

        threading.Thread(target=work, daemon=True, name="imap-test-connection").start()

    def _on_test_connection_done(self, ok: bool, message: str) -> None:
        self._set_settings_busy(False)
        self._set_settings_status(message, theme.SUCCESS if ok else theme.DANGER)

    # ---------------- rules editor ----------------
    def load_rules_editor(self) -> None:
        # (Re)build editors from disk
        for tier in _PRIORITY_TIERS:
            tab = self.rules_tabview.tab(tier)
            for child in tab.winfo_children():
                child.destroy()

        data = self._read_rules_file()
        self.rule_editors = {}
        for tier in _PRIORITY_TIERS:
            tier_data = data.get(tier, {}) if isinstance(data.get(tier, {}), dict) else {}
            editor = RuleTierEditor(self.rules_tabview.tab(tier), tier, tier_data)
            editor.pack(fill="both", expand=True, padx=8, pady=8)
            self.rule_editors[tier] = editor

    def _read_rules_file(self) -> dict[str, Any]:
        # Ensure a frozen build has a local editable rules.json when possible.
        try:
            ensure_default_config()
        except Exception:
            pass
        path = RULES_PATH if RULES_PATH.exists() else DEFAULT_RULES_PATH
        if not path.exists():
            return {tier: {} for tier in _PRIORITY_TIERS}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {tier: {} for tier in _PRIORITY_TIERS}
        return raw if isinstance(raw, dict) else {tier: {} for tier in _PRIORITY_TIERS}

    def save_rules(self) -> None:
        try:
            data = normalize_rules_data({tier: editor.get_data() for tier, editor in self.rule_editors.items()})
            ok, error = validate_rules_data(data)
            if not ok:
                raise ValueError(error)
            # save_rules_file validates + writes + reloads RuleEngine
            ok, error = save_rules_file(RULES_PATH, data)
            if not ok:
                raise ValueError(error)
        except Exception as exc:
            messagebox.showerror("Could not save rules", str(exc))
            return
        messagebox.showinfo("Rules saved", f"Saved rules to {RULES_PATH.name} and reloaded the rule engine.")

    def _validate_rules_data(self, data: dict[str, Any]) -> None:
        ok, error = validate_rules_data(data)
        if not ok:
            raise ValueError(error)


def main() -> None:
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()


