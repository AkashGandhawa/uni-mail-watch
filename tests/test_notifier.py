import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from src.fetcher import FetchedEmail
from src.notifier import (
    TOAST_BODY_LIMIT,
    _append_digest,
    notify_new_emails,
)
from src.rules import RuleMatch


def _email(
    subject: str,
    attachments: list[str] | None = None,
) -> FetchedEmail:
    return FetchedEmail(
        message_id=subject,
        subject=subject,
        sender="sender@example.edu",
        date_str="",
        snippet="Message body",
        attachments=list(attachments or []),
    )


class NotifierTests(unittest.TestCase):
    def test_digest_sorts_priority_and_displays_markers_and_triggers(self) -> None:
        emails = [
            (_email("Routine update"), RuleMatch()),
            (_email("Course information"), RuleMatch("ACADEMIC", ["subject:course"])),
            (_email("Exam tomorrow"), RuleMatch("URGENT", ["subject:exam"])),
        ]
        with tempfile.TemporaryDirectory() as directory:
            digest_path = _append_digest(
                emails,
                directory,
                datetime(2026, 11, 30, 9, 0),
            )
            content = Path(digest_path).read_text(encoding="utf-8")

        self.assertLess(content.index("[URGENT]"), content.index("[ACADEMIC]"))
        self.assertLess(content.index("[ACADEMIC]"), content.index("Routine update"))
        self.assertIn("subject\\:exam", content)

    def test_toast_orders_high_priority_emails_first(self) -> None:
        emails = [
            (_email("Routine update"), RuleMatch()),
            (_email("Course information"), RuleMatch("ACADEMIC")),
            (_email("Exam tomorrow"), RuleMatch("URGENT")),
        ]
        with tempfile.TemporaryDirectory() as directory:
            with patch("src.notifier.Notification") as notification:
                notify_new_emails(emails, directory)

        toast_body = notification.call_args.kwargs["msg"]
        self.assertLess(toast_body.index("[URGENT]"), toast_body.index("[ACADEMIC]"))
        self.assertLess(toast_body.index("[ACADEMIC]"), toast_body.index("Routine update"))

    def test_suppressed_emails_are_written_without_showing_toast(self) -> None:
        emails = [(_email("Daily digest"), RuleMatch("IGNORE", ["subject:daily digest"], True))]
        with tempfile.TemporaryDirectory() as directory:
            with patch("src.notifier.Notification") as notification:
                digest_path = notify_new_emails(emails, directory)

            notification.assert_not_called()
            self.assertIsNotNone(digest_path)
            content = Path(digest_path).read_text(encoding="utf-8")
            self.assertIn("[IGNORED]", content)

    def test_digest_lists_attachment_filenames_inline(self) -> None:
        email = _email("Lab results", ["lab_sheet.docx", "marks (1).pdf"])
        with tempfile.TemporaryDirectory() as directory:
            digest_path = _append_digest(
                [(email, RuleMatch())],
                directory,
                datetime(2026, 11, 30, 9, 0),
            )
            content = Path(digest_path).read_text(encoding="utf-8")

        self.assertIn(
            "- **Attachments:** lab\\_sheet\\.docx, marks \\(1\\)\\.pdf",
            content,
        )

    def test_digest_reports_no_attachments_when_the_list_is_empty(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            digest_path = _append_digest(
                [(_email("No files"), RuleMatch())],
                directory,
                datetime(2026, 11, 30, 9, 0),
            )
            content = Path(digest_path).read_text(encoding="utf-8")

        self.assertIn("- **Attachments:** No", content)

    def test_toast_shows_single_attachment_name(self) -> None:
        emails = [(_email("Timetable", ["timetable.pdf"]), RuleMatch())]
        with tempfile.TemporaryDirectory() as directory:
            with patch("src.notifier.Notification") as notification:
                notify_new_emails(emails, directory)

        toast_body = notification.call_args.kwargs["msg"]
        self.assertIn("[📎 timetable.pdf]", toast_body)

    def test_toast_summarises_multiple_attachments(self) -> None:
        emails = [
            (
                _email(
                    "Timetable",
                    ["timetable.pdf", "lab_sheet.docx", "notes.txt"],
                ),
                RuleMatch(),
            )
        ]
        with tempfile.TemporaryDirectory() as directory:
            with patch("src.notifier.Notification") as notification:
                notify_new_emails(emails, directory)

        toast_body = notification.call_args.kwargs["msg"]
        self.assertIn("[📎 timetable.pdf +2 more]", toast_body)

    def test_toast_with_attachments_stays_within_length_limit(self) -> None:
        emails = [
            (
                _email(
                    "Very long subject " * 10,
                    [f"attachment-{index}-" + "x" * 80 for index in range(5)],
                ),
                RuleMatch(),
            )
        ]
        with tempfile.TemporaryDirectory() as directory:
            with patch("src.notifier.Notification") as notification:
                notify_new_emails(emails, directory)

        toast_body = notification.call_args.kwargs["msg"]
        self.assertLessEqual(len(toast_body), TOAST_BODY_LIMIT)

    def test_toast_truncates_very_long_attachment_names(self) -> None:
        long_name = "a" * 100 + ".pdf"
        emails = [(_email("Timetable", [long_name]), RuleMatch())]
        with tempfile.TemporaryDirectory() as directory:
            with patch("src.notifier.Notification") as notification:
                notify_new_emails(emails, directory)

        toast_body = notification.call_args.kwargs["msg"]
        self.assertIn("[📎 ", toast_body)
        self.assertIn("…", toast_body)
        self.assertNotIn("a" * 40, toast_body)
        self.assertLessEqual(len(toast_body), TOAST_BODY_LIMIT)

    def test_toast_neutralises_powershell_expansion(self) -> None:
        email = FetchedEmail(
            message_id="<inject@example.edu>",
            subject="Results $(Start-Process calc) `n more",
            sender="Course Unit <course@example.edu>",
            date_str="Mon, 30 Nov 2026 10:00:00 +0530",
            snippet="Nothing to see here.",
            attachments=["marks $(1).pdf"],
        )
        with tempfile.TemporaryDirectory() as directory:
            with patch("src.notifier.Notification") as notification:
                notify_new_emails([(email, RuleMatch("URGENT", ["subject:results"]))], directory)

        title = notification.call_args.kwargs["title"]
        body = notification.call_args.kwargs["msg"]
        # winotify interpolates these into a PowerShell here-string, so both the
        # subexpression operator and the escape character must be removed.
        self.assertNotIn("$", title + body)
        self.assertNotIn("`", title + body)
        self.assertIn("Start-Process calc", body)
        self.assertIn("[📎 marks (1).pdf]", body)


if __name__ == "__main__":
    unittest.main()
