from datetime import datetime, timedelta
from email.utils import parseaddr
from html import escape as escape_xml
from pathlib import Path
from typing import Sequence

from winotify import Notification, audio

from .config import resolve_webmail_url
from .fetcher import FetchedEmail
from .rules import RuleMatch
from src.paths import get_digests_dir


APP_ID = "Uni Mail Watch"
TOAST_BODY_LIMIT = 180
TOAST_TITLE_LIMIT = 80
TOAST_ATTACHMENT_NAME_LIMIT = 32
_PRIORITY_ORDER = {"URGENT": 0, "ACADEMIC": 1, "CLUB": 2, "IGNORE": 3, "NORMAL": 4}

# C0/C1 control characters and DEL, removed from toast text.
_TOAST_CONTROL_CHARACTERS = dict.fromkeys(
    [*range(0x00, 0x20), 0x7F, *range(0x80, 0xA0)]
)


ClassifiedEmail = tuple[FetchedEmail, RuleMatch]


def _plain_text(value: str) -> str:
    return " ".join(value.split())


def _toast_safe(value: str) -> str:
    """Neutralise characters that winotify would expand in PowerShell.

    winotify renders toasts with ``powershell -Command`` and interpolates the
    title and body into a double-quoted here-string, where ``$(...)`` executes
    and backticks introduce escapes. Email text is untrusted, so neither dollar
    signs nor backticks are allowed through. Whitespace is collapsed and
    control characters are dropped so the here-string cannot be terminated.
    """
    text = _plain_text(value).replace("$", "").replace("`", "")
    return text.translate(_TOAST_CONTROL_CHARACTERS)


def _markdown_text(value: str) -> str:
    punctuation = r"\`*_{}[]<>()#+-.!|:/"
    text = _plain_text(value)
    return "".join(
        f"\\{character}" if character in punctuation else character
        for character in text
    )


def _truncate_cleanly(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    if limit <= 1:
        return "…"[:limit]

    shortened = value[: limit - 1]
    if " " in shortened:
        shortened = shortened.rsplit(" ", 1)[0]
    return shortened.rstrip(" ,;:-") + "…"


def _sender_name(sender: str) -> str:
    display_name, address = parseaddr(sender)
    return _plain_text(display_name or address or sender)


def _sort_emails(emails: Sequence[ClassifiedEmail]) -> list[ClassifiedEmail]:
    return sorted(
        emails,
        key=lambda item: _PRIORITY_ORDER.get(item[1].priority, len(_PRIORITY_ORDER)),
    )


def _priority_marker(match: RuleMatch) -> str:
    if match.priority == "IGNORE":
        return "[IGNORED]"
    if match.priority in ("URGENT", "ACADEMIC"):
        return f"[{match.priority}]"
    return ""


def _attachment_label(names: Sequence[str]) -> str:
    """Return the inline digest list, e.g. ``timetable.pdf, lab_sheet.docx``."""
    return ", ".join(_markdown_text(name) for name in names)


def _attachment_indicator(email: FetchedEmail) -> str:
    """Compact toast marker: ``[📎 timetable.pdf]`` or ``[📎 x +2 more]``."""
    names = email.attachments
    if not names:
        return ""
    first = _truncate_cleanly(_plain_text(names[0]), TOAST_ATTACHMENT_NAME_LIMIT)
    if len(names) == 1:
        return f"[📎 {first}]"
    return f"[📎 {first} +{len(names) - 1} more]"


def _toast_line(email: FetchedEmail, match: RuleMatch) -> str:
    parts = [
        f"{_priority_marker(match)} {_sender_name(email.sender)}:",
        _plain_text(email.subject) or "(no subject)",
        _attachment_indicator(email),
    ]
    # Every part is sender-controlled, so sanitise the joined line once.
    return _toast_safe(" ".join(part for part in parts if part))




def _append_digest(
    emails: Sequence[ClassifiedEmail],
    digest_directory: str | Path,
    timestamp: datetime,
) -> Path:
    digest_path = Path(digest_directory) / f"{timestamp.date().isoformat()}.md"
    digest_path.parent.mkdir(parents=True, exist_ok=True)

    with digest_path.open("a", encoding="utf-8", newline="\n") as digest:
        if digest_path.stat().st_size > 0:
            digest.write("\n")
        for email, match in _sort_emails(emails):
            marker = _priority_marker(match)
            subject = _markdown_text(email.subject) or "(no subject)"
            heading = f"{marker} {subject}".strip()
            digest.write(
                f"## {heading} — "
                f"{_plain_text(timestamp.isoformat(timespec='seconds'))}\n\n"
            )
            digest.write(f"- **Priority:** {_markdown_text(match.priority)}\n")
            if match.matched_tags:
                tags = ", ".join(_markdown_text(tag) for tag in match.matched_tags)
                digest.write(f"- **Matched triggers:** {tags}\n")
            digest.write(f"- **Sender:** {_markdown_text(email.sender)}\n")
            digest.write(f"- **Subject:** {subject}\n")
            if email.message_id:
                digest.write(f"- **Message-ID:** {_markdown_text(email.message_id)}\n")
            if email.attachments:
                digest.write(
                    f"- **Attachments:** {_attachment_label(email.attachments)}\n"
                )
            else:
                digest.write("- **Attachments:** No\n")
            digest.write(f"- **Snippet:** {_markdown_text(email.snippet[:250])}\n")
    return digest_path


def _valid_webmail_url(value: str | None) -> str | None:
    """Return a sanitised webmail URL only when it is an http(s) URL."""
    url = (value or "").strip()
    if url.startswith(("http://", "https://")) and len(url) > len("https://"):
        return url
    return None


def notify_new_emails(
    emails: Sequence[ClassifiedEmail],
    digest_directory: str | Path | None = None,
    webmail_url: str | None = None,
) -> Path | None:
    if not emails:
        return None

    if digest_directory is None:
        digest_directory = get_digests_dir()

    timestamp = datetime.now().astimezone()
    digest_path = _append_digest(emails, digest_directory, timestamp)
    toast_emails = [
        item for item in _sort_emails(emails) if not item[1].suppress_toast
    ]
    if not toast_emails:
        return digest_path

    if len(toast_emails) == 1:
        email, match = toast_emails[0]
        marker = _priority_marker(match)
        title = _truncate_cleanly(
            _toast_safe(
                f"{marker} {_plain_text(email.subject) or '(no subject)'}".strip()
            ),
            TOAST_TITLE_LIMIT,
        )
    else:
        title = f"{len(toast_emails)} New Uni Email(s)"

    body = " • ".join(
        _toast_line(email, match) for email, match in toast_emails
    )
    body = _truncate_cleanly(body, TOAST_BODY_LIMIT)

    notification = Notification(
        app_id=APP_ID,
        title=escape_xml(title),
        msg=escape_xml(body),
    )
    notification.set_audio(audio.Default, loop=False)
    safe_webmail_url = _valid_webmail_url(
        webmail_url if webmail_url is not None else resolve_webmail_url()
    )
    if safe_webmail_url is not None:
        notification.add_actions(label="Open Webmail", launch=safe_webmail_url)
    notification.add_actions(
        label="Open Digest",
        launch=digest_path.resolve().as_uri(),
    )
    notification.show()
    return digest_path


def prune_old_digests(
    retention_days: int = 30,
    digest_directory: str | Path | None = None,
) -> list[Path]:
    """Delete date-named Markdown digests older than retention_days.

    Digest files are written as ``YYYY-MM-DD.md`` by :func:`notify_new_emails`.
    Files with other names are left untouched. Returns the removed paths.
    """
    if retention_days <= 0:
        return []

    directory = Path(digest_directory) if digest_directory is not None else get_digests_dir()
    if not directory.is_dir():
        return []

    cutoff = datetime.now().date() - timedelta(days=retention_days)
    removed: list[Path] = []
    for digest_path in sorted(directory.glob("*.md")):
        if not digest_path.is_file():
            continue
        try:
            digest_date = datetime.strptime(digest_path.stem, "%Y-%m-%d").date()
        except ValueError:
            continue
        if digest_date >= cutoff:
            continue
        try:
            digest_path.unlink()
        except FileNotFoundError:
            continue
        removed.append(digest_path)
    return removed