import base64
import imaplib
import logging
import re
import socket
import ssl
from datetime import date, timedelta
from email.message import EmailMessage, Message
from email.mime.application import MIMEApplication
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from unittest.mock import MagicMock, patch

import pytest

from src.fetcher import (
    EmailFetchError,
    _normalize_attachment_name,
    _since_date,
    fetch_recent_emails,
)

HOST = "mail.university.edu"
PORT = 993
USERNAME = "user@example.edu"
PASSWORD = "test-password"
LOOKBACK_DAYS = 2

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89"
    b"\x00\x00\x00\nIDAT\x78\x9c\x63\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def imap_factory():
    with patch("imaplib.IMAP4_SSL") as factory:
        yield factory


@pytest.fixture
def mock_imap(imap_factory):
    client = imap_factory.return_value
    client.login.return_value = ("OK", [b"LOGIN completed"])
    client.select.return_value = ("OK", [b"1"])
    client.search.return_value = ("OK", [b"1"])
    client.fetch.return_value = ("OK", [(b"1 (BODY.PEEK[])", _plain_message())])
    client.logout.return_value = ("BYE", [b"LOGOUT completed"])
    return client


def _plain_message(
    *,
    subject: str | None = "Exam timetable",
    sender: str | None = "Lecturer <lecturer@example.edu>",
    message_id: str | None = "<message-1@example.edu>",
    body: str = "Email body",
    html: bool = False,
) -> bytes:
    message = EmailMessage()
    if subject is not None:
        message["Subject"] = subject
    if sender is not None:
        message["From"] = sender
    if message_id is not None:
        message["Message-ID"] = message_id
    message["Date"] = "Mon, 30 Nov 2026 10:00:00 +0530"
    message.set_content(body, subtype="html" if html else "plain")
    return message.as_bytes()


def _raw_message(**headers: str) -> bytes:
    """Build a raw message with verbatim (possibly non-ASCII) headers."""
    header_block = "".join(f"{name}: {value}\r\n" for name, value in headers.items())
    return f"{header_block}\r\nPlain body text\r\n".encode("utf-8")


def _b64_header(text: str) -> str:
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return f"=?utf-8?b?{encoded}?="


def _qp_header(text: str) -> str:
    encoded = "".join(
        "_" if byte == 0x20 else f"={byte:02X}" for byte in text.encode("utf-8")
    )
    return f"=?utf-8?q?{encoded}?="


def _fetch(mock_imap, raw_message: bytes, *, lookback_days: int = LOOKBACK_DAYS):
    mock_imap.fetch.return_value = ("OK", [(b"1 (BODY.PEEK[])", raw_message)])
    return fetch_recent_emails(
        HOST,
        PORT,
        USERNAME,
        PASSWORD,
        lookback_days,
    )


def _message_with_attachments(*names: str) -> bytes:
    message = EmailMessage()
    message["Subject"] = "Attachments"
    message["From"] = "Lecturer <lecturer@example.edu>"
    message["Message-ID"] = "<attachments@example.edu>"
    message["Date"] = "Mon, 30 Nov 2026 10:00:00 +0530"
    message.set_content("Please find the attachments.")

    payloads = {
        "timetable.pdf": (
            "application",
            "pdf",
            b"%PDF-1.7\nATTACHMENT_SECRET",
        ),
        "lab_sheet.docx": (
            "application",
            "vnd.openxmlformats-officedocument.wordprocessingml.document",
            b"PK\x03\x04DOCX_SECRET",
        ),
    }
    for name in names:
        maintype, subtype, payload = payloads.get(
            name,
            ("application", "octet-stream", b"ATTACHMENT"),
        )
        message.add_attachment(
            payload,
            maintype=maintype,
            subtype=subtype,
            filename=name,
        )
    return message.as_bytes()


# ---------------------------------------------------------------------------
# Read-only IMAP behaviour
# ---------------------------------------------------------------------------


def test_imap_fetch_is_read_only_and_uses_body_peek(
    mock_imap,
    imap_factory,
) -> None:
    _fetch(mock_imap, _plain_message())

    imap_factory.assert_called_once()
    args, kwargs = imap_factory.call_args
    assert args == (HOST, PORT)
    assert kwargs["timeout"] == 15
    context = kwargs["ssl_context"]
    assert isinstance(context, ssl.SSLContext)
    assert context.check_hostname is True
    assert context.verify_mode == ssl.CERT_REQUIRED

    mock_imap.login.assert_called_once_with(USERNAME, PASSWORD)
    mock_imap.select.assert_called_once_with("INBOX", readonly=True)
    mock_imap.fetch.assert_called_once_with(b"1", "(BODY.PEEK[])")
    mock_imap.logout.assert_called_once_with()

    assert "RFC822" not in mock_imap.fetch.call_args.args[1]
    assert "BODY[]" not in mock_imap.fetch.call_args.args[1]


def test_fetch_never_mutates_flags_or_mailbox(mock_imap) -> None:
    _fetch(mock_imap, _plain_message())

    for mutating_method in ("store", "expunge", "copy", "append", "delete", "close"):
        getattr(mock_imap, mutating_method).assert_not_called()


def test_search_uses_since_date_with_imap_day_month_year_format(mock_imap) -> None:
    _fetch(mock_imap, _plain_message(), lookback_days=5)

    mock_imap.search.assert_called_once_with(
        None,
        f'(SINCE "{_since_date(5)}")',
    )
    assert re.fullmatch(r"\d{2}-[A-Z][a-z]{2}-\d{4}", _since_date(5))


def test_since_date_is_computed_from_lookback_days() -> None:
    expected = date.today() - timedelta(days=30)
    assert _since_date(30) == (
        f"{expected.day:02d}-{expected.strftime('%b')}-{expected.year:04d}"
    )


def test_since_date_supports_same_day_lookback() -> None:
    today = date.today()
    assert _since_date(0) == f"{today.day:02d}-{today.strftime('%b')}-{today.year:04d}"


# ---------------------------------------------------------------------------
# Header decoding: UTF-8, RFC 2047, Base64 and Quoted-Printable
# ---------------------------------------------------------------------------


def test_decodes_utf8_sinhala_rfc2047_base64_and_quoted_printable(mock_imap) -> None:
    subject = "විභාග කාලසටහන - Exam Timetable"
    sender_name = "විභාග අංශය"

    fetched = _fetch(
        mock_imap,
        _raw_message(
            Subject=_b64_header(subject),
            From=f"{_qp_header(sender_name)} <lecturer@dept.university.edu>",
            **{"Message-ID": "<sinhala@example.edu>"},
        ),
    )

    assert fetched[0].subject == subject
    assert fetched[0].sender == f"{sender_name} <lecturer@dept.university.edu>"
    assert fetched[0].message_id == "<sinhala@example.edu>"


def test_decodes_adjacent_encoded_words_without_stray_whitespace(mock_imap) -> None:
    fetched = _fetch(
        mock_imap,
        _raw_message(
            Subject=f"{_b64_header('විභාග')} {_b64_header(' Exam')}",
            From="exam@university.edu",
        ),
    )

    assert "විභාග" in fetched[0].subject
    assert "Exam" in fetched[0].subject


def test_decodes_non_utf8_charset_headers(mock_imap) -> None:
    fetched = _fetch(
        mock_imap,
        _raw_message(
            Subject="=?iso-8859-1?q?Caf=E9_deadline?=",
            From="=?iso-8859-1?q?Ren=E9?= <rene@example.edu>",
        ),
    )

    assert fetched[0].subject == "Café deadline"
    assert "René" in fetched[0].sender


def test_decodes_raw_utf8_headers_without_encoded_words(mock_imap) -> None:
    subject = "විභාග කාලසටහන - Exam Timetable"

    fetched = _fetch(
        mock_imap,
        _raw_message(
            Subject=subject,
            From="විභාග අංශය <lecturer@dept.university.edu>",
            **{"Message-ID": "<raw-utf8@example.edu>"},
        ),
    )

    assert fetched[0].subject == subject
    assert "විභාග අංශය" in fetched[0].sender


def test_malformed_encoded_header_does_not_raise_unicode_decode_error(mock_imap) -> None:
    fetched = _fetch(
        mock_imap,
        _raw_message(Subject="=?unknown-charset?b?4piD?=", From="sender@example.edu"),
    )

    assert isinstance(fetched[0].subject, str)
    assert fetched[0].subject


def test_control_characters_are_stripped_from_headers_and_snippet(mock_imap) -> None:
    # An ESC sequence in a real header would otherwise reach the console.
    fetched = _fetch(
        mock_imap,
        _raw_message(
            Subject="Exam\x1b[2J timetable\x07",
            From="Sender\x1b]0;title\x07 <sender@example.edu>",
        ),
    )

    email = fetched[0]
    assert email.subject == "Exam[2J timetable"
    assert "\x1b" not in email.sender
    assert "\x07" not in email.sender
    assert "\x1b" not in email.snippet


def test_invalid_base64_encoded_word_is_tolerated(mock_imap) -> None:
    fetched = _fetch(
        mock_imap,
        _raw_message(Subject="=?utf-8?b?not-valid-base64!!?=", From="sender@example.edu"),
    )

    assert isinstance(fetched[0].subject, str)


def test_encoded_sinhala_subject_is_usable_by_rule_engine(mock_imap) -> None:
    subject = "විභාග කාලසටහන - Exam Timetable"

    fetched = _fetch(mock_imap, _raw_message(Subject=_b64_header(subject)))

    # The decoded subject must remain real Unicode, not surrogate escapes.
    assert fetched[0].subject.encode("utf-8").decode("utf-8") == subject


# ---------------------------------------------------------------------------
# Bodies: HTML-only and multipart
# ---------------------------------------------------------------------------


def test_html_only_message_removes_markup_and_preserves_readable_text(mock_imap) -> None:
    html = (
        "<html><head><style>.hidden { display:none }</style>"
        "<script>alert('unsafe')</script></head>"
        "<body><p>Exam&nbsp;notice</p><br>"
        "<span>Deadline &amp; venue</span></body></html>"
    )

    fetched = _fetch(mock_imap, _plain_message(body=html, html=True))[0]

    assert "Exam notice" in fetched.snippet
    assert "Deadline & venue" in fetched.snippet
    for removed in (
        "display:none",
        "alert",
        "<script>",
        "<style>",
        "<p>",
        "<br>",
        "&nbsp;",
        "&amp;",
    ):
        assert removed not in fetched.snippet
    assert "\xa0" not in fetched.snippet


def test_html_style_blocks_are_stripped_from_snippet(mock_imap) -> None:
    html = (
        "<html><head>"
        "<meta charset='utf-8'>"
        "<title>Newsletter</title>"
        "<style>body,table, td, th { font-family: Arial; color: #333; }</style>"
        "</head><body>"
        "<p>Course update: lecture moved to Friday.</p>"
        "</body></html>"
    )

    fetched = _fetch(mock_imap, _plain_message(body=html, html=True))[0]

    assert "Course update: lecture moved to Friday." in fetched.snippet
    for leaked in (
        "body,table",
        "font-family",
        "Arial",
        "#333",
        "Newsletter",
        "charset",
    ):
        assert leaked not in fetched.snippet


def test_multipart_alternative_prefers_plain_text(mock_imap) -> None:
    message = EmailMessage()
    message["Subject"] = "Alternative"
    message["From"] = "Lecturer <lecturer@example.edu>"
    message.set_content("Plain exam body")
    message.add_alternative("<p>HTML exam body</p>", subtype="html")

    fetched = _fetch(mock_imap, message.as_bytes())[0]

    assert fetched.snippet == "Plain exam body"


def test_blank_plain_part_falls_back_to_html_alternative(mock_imap) -> None:
    message = EmailMessage()
    message["Subject"] = "Blank plain part"
    message["From"] = "Lecturer <lecturer@example.edu>"
    message.set_content("   ")
    message.add_alternative("<p>Real HTML body</p>", subtype="html")

    fetched = _fetch(mock_imap, message.as_bytes())[0]

    assert fetched.snippet == "Real HTML body"


def test_multipart_pdf_attachment_is_flagged_but_not_in_snippet(mock_imap) -> None:
    message = MIMEMultipart()
    message["Subject"] = "Exam details"
    message["From"] = "Lecturer <lecturer@example.edu>"
    message["Message-ID"] = "<attachment@example.edu>"
    message.attach(MIMEText("The exam is on Friday.", "plain", "utf-8"))

    attachment = MIMEApplication(b"%PDF-1.7\nATTACHMENT_SECRET\x00\xff", _subtype="pdf")
    attachment.add_header(
        "Content-Disposition",
        "attachment",
        filename="timetable.pdf",
    )
    message.attach(attachment)

    fetched = _fetch(mock_imap, message.as_bytes())[0]

    assert fetched.has_attachments is True
    assert fetched.attachments == ["timetable.pdf"]
    assert "The exam is on Friday." in fetched.snippet
    assert "ATTACHMENT_SECRET" not in fetched.snippet
    assert "%PDF" not in fetched.snippet


def test_inline_image_is_excluded_from_attachments_without_leaking_into_text(
    mock_imap,
) -> None:
    message = MIMEMultipart()
    message["Subject"] = "Inline image"
    message["From"] = "Club <club@university.edu>"
    message.attach(MIMEText("Workshop poster attached below.", "plain", "utf-8"))

    image = MIMEImage(PNG_BYTES, _subtype="png")
    image.add_header("Content-Disposition", "inline", filename="poster.png")
    message.attach(image)

    fetched = _fetch(mock_imap, message.as_bytes())[0]

    # Inline embedded images are not real user attachments; they must be
    # excluded while their binary payload never reaches the snippet.
    assert fetched.attachments == []
    assert fetched.has_attachments is False
    assert "Workshop poster attached below." in fetched.snippet
    assert "PNG" not in fetched.snippet


def test_inline_cid_images_are_excluded_but_real_attachments_kept(mock_imap) -> None:
    message = MIMEMultipart("related")
    message["Subject"] = "Newsletter with attachments"
    message["From"] = "Marketing <news@example.com>"
    message.attach(MIMEText("<p>Hello</p><img src='cid:banner'>", "html", "utf-8"))

    tracking_gif = MIMEImage(PNG_BYTES, _subtype="gif")
    tracking_gif.add_header("Content-Disposition", "inline", filename="s1.gif")
    tracking_gif.add_header("Content-ID", "<s1@example.com>")
    message.attach(tracking_gif)

    tracker = MIMEImage(PNG_BYTES, _subtype="gif")
    tracker.add_header("Content-Disposition", "inline", filename="r.gif")
    tracker.add_header("Content-ID", "<r@example.com>")
    message.attach(tracker)

    banner = MIMEImage(PNG_BYTES, _subtype="jpeg")
    banner.add_header("Content-ID", "<banner@example.com>")
    banner.add_header("Content-Disposition", "inline", filename="banner.jpg")
    message.attach(banner)

    pdf = MIMEApplication(b"%PDF-1.7 timetable", _subtype="pdf")
    pdf.add_header("Content-Disposition", "attachment", filename="timetable.pdf")
    message.attach(pdf)

    fetched = _fetch(mock_imap, message.as_bytes())[0]

    assert fetched.attachments == ["timetable.pdf"]
    assert fetched.has_attachments is True
    assert "Hello" in fetched.snippet
    assert "s1.gif" not in fetched.snippet
    assert "banner.jpg" not in fetched.snippet


# ---------------------------------------------------------------------------
# Attachment filenames
# ---------------------------------------------------------------------------


def test_multipart_email_lists_pdf_and_docx_attachment_names(mock_imap) -> None:
    fetched = _fetch(
        mock_imap,
        _message_with_attachments("timetable.pdf", "lab_sheet.docx"),
    )[0]

    assert fetched.attachments == ["timetable.pdf", "lab_sheet.docx"]
    assert fetched.has_attachments is True
    assert fetched.snippet == "Please find the attachments."
    assert "ATTACHMENT_SECRET" not in fetched.snippet
    assert "DOCX_SECRET" not in fetched.snippet


def test_plain_message_has_no_attachment_names(mock_imap) -> None:
    fetched = _fetch(mock_imap, _plain_message())[0]

    assert fetched.attachments == []
    assert fetched.has_attachments is False


def test_rfc2047_encoded_and_path_traversal_names_are_sanitized(mock_imap) -> None:
    sinhala_name = "විභාග.pdf"
    raw = (
        "MIME-Version: 1.0\r\n"
        "Subject: Encoded filenames\r\n"
        "From: sender@example.edu\r\n"
        "Message-ID: <encoded-names@example.edu>\r\n"
        'Content-Type: multipart/mixed; boundary="BOUNDARY"\r\n'
        "\r\n"
        "--BOUNDARY\r\n"
        'Content-Type: text/plain; charset="utf-8"\r\n'
        "\r\n"
        "Body text\r\n"
        "\r\n"
        "--BOUNDARY\r\n"
        "Content-Type: application/pdf\r\n"
        "Content-Transfer-Encoding: base64\r\n"
        f'Content-Disposition: attachment; filename="{_b64_header(sinhala_name)}"\r\n'
        "\r\n"
        "JVBERi0xLjQK\r\n"
        "\r\n"
        "--BOUNDARY\r\n"
        "Content-Type: application/octet-stream\r\n"
        "Content-Transfer-Encoding: base64\r\n"
        'Content-Disposition: attachment; filename="../../evil.exe"\r\n'
        "\r\n"
        "TVqQAAMAAAAEAAAA\r\n"
        "\r\n"
        "--BOUNDARY--\r\n"
    ).encode("ascii")

    fetched = _fetch(mock_imap, raw)[0]

    assert fetched.attachments == [sinhala_name, "evil.exe"]
    assert fetched.has_attachments is True
    assert "Body text" in fetched.snippet


def test_rfc2231_encoded_sinhala_attachment_name_is_decoded(mock_imap) -> None:
    name = "විභාග කාලසටහන.pdf"

    fetched = _fetch(mock_imap, _message_with_attachments(name))[0]

    assert fetched.attachments == [name]


def test_duplicate_attachment_names_are_listed_once(mock_imap) -> None:
    message = EmailMessage()
    message["Subject"] = "Duplicate files"
    message["From"] = "sender@example.edu"
    message.set_content("Two copies.")
    for name in ("timetable.pdf", "TIMETABLE.PDF"):
        message.add_attachment(
            b"%PDF-1.7 duplicate",
            maintype="application",
            subtype="pdf",
            filename=name,
        )

    fetched = _fetch(mock_imap, message.as_bytes())[0]

    # Case-insensitive dedupe keeps the first spelling, matching Windows paths.
    assert fetched.attachments == ["timetable.pdf"]


def test_attachment_name_normalization_strips_paths_and_controls() -> None:
    assert _normalize_attachment_name("..\\..\\evil.exe") == "evil.exe"
    assert _normalize_attachment_name("/tmp/../../etc/passwd") == "passwd"
    assert _normalize_attachment_name("report\x00\x1f.pdf") == "report.pdf"
    assert _normalize_attachment_name("  spaced.pdf  ") == "spaced.pdf"


def test_attachment_payload_is_never_decoded(mock_imap, monkeypatch) -> None:
    decoded: list[str] = []
    original_get_payload = Message.get_payload

    def spy(self, *args, **kwargs):
        if kwargs.get("decode") is True and self.get_content_disposition() == "attachment":
            decoded.append(self.get_filename() or "")
        return original_get_payload(self, *args, **kwargs)

    monkeypatch.setattr(Message, "get_payload", spy)

    fetched = _fetch(
        mock_imap,
        _message_with_attachments("timetable.pdf", "lab_sheet.docx"),
    )[0]

    assert fetched.attachments == ["timetable.pdf", "lab_sheet.docx"]
    assert decoded == []


def test_base64_body_with_utf8_charset_is_decoded(mock_imap) -> None:
    body = "විභාග කාලසටහන"
    raw = (
        "Subject: Encoded body\r\n"
        "From: sender@example.edu\r\n"
        "MIME-Version: 1.0\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "Content-Transfer-Encoding: base64\r\n\r\n"
        f"{base64.b64encode(body.encode('utf-8')).decode('ascii')}\r\n"
    ).encode("ascii")

    fetched = _fetch(mock_imap, raw)[0]

    assert fetched.snippet == body


def test_unknown_body_charset_falls_back_without_raising(mock_imap) -> None:
    raw = (
        "Subject: Bogus charset\r\n"
        "From: sender@example.edu\r\n"
        "Content-Type: text/plain; charset=bogus-charset\r\n\r\n"
        "Hello body\r\n"
    ).encode("ascii")

    fetched = _fetch(mock_imap, raw)[0]

    assert fetched.snippet == "Hello body"


def test_snippet_is_capped_at_250_characters(mock_imap) -> None:
    body = "word " * 100

    fetched = _fetch(mock_imap, _plain_message(body=body))[0]

    assert len(fetched.snippet) == 250
    assert fetched.snippet == " ".join(body.split())[:250]


# ---------------------------------------------------------------------------
# Malformed or missing headers
# ---------------------------------------------------------------------------


def test_missing_headers_fall_back_to_empty_strings(mock_imap) -> None:
    fetched = _fetch(
        mock_imap,
        _plain_message(subject=None, sender=None, message_id=None),
    )[0]

    assert fetched.subject == ""
    assert fetched.sender == ""
    assert fetched.message_id == ""
    assert fetched.date_str


def test_missing_date_header_falls_back_to_empty_string(mock_imap) -> None:
    raw = (
        "Subject: No date\r\n"
        "From: sender@example.edu\r\n"
        "Message-ID: <no-date@example.edu>\r\n\r\n"
        "Body\r\n"
    ).encode("ascii")

    fetched = _fetch(mock_imap, raw)[0]

    assert fetched.date_str == ""
    assert fetched.subject == "No date"


def test_message_without_body_has_empty_snippet(mock_imap) -> None:
    raw = (
        "Subject: Headers only\r\n"
        "From: sender@example.edu\r\n"
        "Message-ID: <headers-only@example.edu>\r\n\r\n"
    ).encode("ascii")

    fetched = _fetch(mock_imap, raw)[0]

    assert fetched.snippet == ""
    assert fetched.has_attachments is False


# ---------------------------------------------------------------------------
# Multiple messages and IMAP error handling
# ---------------------------------------------------------------------------


def test_fetches_every_message_in_search_order(mock_imap) -> None:
    mock_imap.search.return_value = ("OK", [b"1 2"])
    mock_imap.fetch.side_effect = [
        ("OK", [(b"1 (BODY.PEEK[])", _plain_message(subject="First"))]),
        ("OK", [(b"2 (BODY.PEEK[])", _plain_message(subject="Second"))]),
    ]

    fetched = fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)

    assert [email.subject for email in fetched] == ["First", "Second"]
    assert [call.args[0] for call in mock_imap.fetch.call_args_list] == [b"1", b"2"]


def test_empty_search_results_do_not_fetch_anything(mock_imap) -> None:
    mock_imap.search.return_value = ("OK", [b""])

    fetched = fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)

    assert fetched == []
    mock_imap.fetch.assert_not_called()


def test_login_failure_raises_email_fetch_error_and_logs_out(mock_imap) -> None:
    mock_imap.login.side_effect = imaplib.IMAP4.error("invalid credentials")

    with pytest.raises(EmailFetchError, match="authentication failed"):
        fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)

    mock_imap.logout.assert_called_once_with()
    mock_imap.select.assert_not_called()


def test_select_failure_raises_email_fetch_error(mock_imap) -> None:
    mock_imap.select.return_value = ("NO", [b"INBOX unavailable"])

    with pytest.raises(EmailFetchError, match="Could not select INBOX"):
        fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)

    mock_imap.search.assert_not_called()


def test_search_failure_raises_email_fetch_error(mock_imap) -> None:
    mock_imap.search.return_value = ("NO", [b"SEARCH failed"])

    with pytest.raises(EmailFetchError, match="search failed"):
        fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)


def test_fetch_failure_raises_email_fetch_error(mock_imap) -> None:
    mock_imap.fetch.return_value = ("NO", [b"FETCH failed"])

    with pytest.raises(EmailFetchError, match="Could not fetch message"):
        fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)


def test_fetch_without_message_body_raises_email_fetch_error(mock_imap) -> None:
    mock_imap.fetch.return_value = ("OK", [None])

    with pytest.raises(EmailFetchError, match="no message body"):
        fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)


def test_connection_error_retries_every_delay_then_fails(monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("src.fetcher.time.sleep", sleeps.append)

    with patch("imaplib.IMAP4_SSL", side_effect=OSError("network unreachable")) as factory:
        with pytest.raises(EmailFetchError, match="network unreachable"):
            fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)

    assert sleeps == [3, 6, 12, 24]
    assert factory.call_count == 5


def test_transient_dns_error_is_retried_then_succeeds(
    monkeypatch,
    mock_imap,
    imap_factory,
    caplog,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("src.fetcher.time.sleep", sleeps.append)
    imap_factory.side_effect = [
        socket.gaierror(-2, "Name or service not known"),
        mock_imap,
    ]

    caplog.set_level(logging.WARNING, logger="uni_mail_watch")
    fetched = fetch_recent_emails(
        HOST,
        PORT,
        USERNAME,
        PASSWORD,
        LOOKBACK_DAYS,
    )

    assert fetched[0].subject == "Exam timetable"
    assert sleeps == [3]
    assert imap_factory.call_count == 2
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "attempt 1/5" in message
    assert "3 seconds" in message
    assert HOST in message


def test_socket_timeout_is_retried_then_succeeds(
    monkeypatch,
    mock_imap,
    imap_factory,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("src.fetcher.time.sleep", sleeps.append)
    imap_factory.side_effect = [TimeoutError("timed out"), mock_imap]

    fetched = fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)

    assert fetched[0].subject == "Exam timetable"
    assert sleeps == [3]


def test_imap_abort_during_login_is_retried(
    monkeypatch,
    mock_imap,
    caplog,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("src.fetcher.time.sleep", sleeps.append)
    mock_imap.login.side_effect = [
        imaplib.IMAP4.abort("connection reset"),
        ("OK", [b"LOGIN completed"]),
    ]

    caplog.set_level(logging.WARNING, logger="uni_mail_watch")
    fetched = fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)

    assert fetched[0].subject == "Exam timetable"
    assert sleeps == [3]
    assert mock_imap.login.call_count == 2


def test_authentication_failure_is_never_retried(monkeypatch, mock_imap) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("src.fetcher.time.sleep", sleeps.append)
    mock_imap.login.side_effect = imaplib.IMAP4.error(
        "AUTHENTICATIONFAILED Invalid credentials"
    )

    with pytest.raises(EmailFetchError, match="authentication failed"):
        fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)

    assert sleeps == []
    assert mock_imap.login.call_count == 1
    mock_imap.select.assert_not_called()


def test_ssl_error_fails_immediately_without_retry(monkeypatch, imap_factory) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("src.fetcher.time.sleep", sleeps.append)
    imap_factory.side_effect = ssl.SSLError("DH_KEY_TOO_SMALL")

    with pytest.raises(EmailFetchError, match="DH_KEY_TOO_SMALL"):
        fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)

    assert sleeps == []
    assert imap_factory.call_count == 1


def test_non_transient_imap_error_is_not_retried(monkeypatch, mock_imap) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("src.fetcher.time.sleep", sleeps.append)
    mock_imap.fetch.side_effect = imaplib.IMAP4.error("BAD command")

    with pytest.raises(EmailFetchError, match="BAD command"):
        fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)

    assert sleeps == []
    assert mock_imap.login.call_count == 1


def test_abort_after_connect_is_retried_with_a_fresh_connection(
    monkeypatch,
    mock_imap,
    imap_factory,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("src.fetcher.time.sleep", sleeps.append)

    broken = MagicMock()
    broken.login.return_value = ("OK", [b"LOGIN completed"])
    broken.select.side_effect = imaplib.IMAP4.abort("socket closed")
    broken.logout.return_value = ("BYE", [b"LOGOUT completed"])
    imap_factory.side_effect = [broken, mock_imap]

    fetched = fetch_recent_emails(HOST, PORT, USERNAME, PASSWORD, LOOKBACK_DAYS)

    assert fetched[0].subject == "Exam timetable"
    assert sleeps == [3]
    assert imap_factory.call_count == 2
    broken.logout.assert_called_once_with()
    mock_imap.select.assert_called_once_with("INBOX", readonly=True)


def test_logout_errors_do_not_mask_successful_fetch(mock_imap) -> None:
    mock_imap.logout.side_effect = OSError("connection already closed")

    fetched = _fetch(mock_imap, _plain_message(subject="Still works"))

    assert fetched[0].subject == "Still works"
