import imaplib
import logging
import os
import socket
import ssl
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from email.header import decode_header
from email.message import Message
from email.parser import BytesParser

from bs4 import BeautifulSoup


# Use the application logger so retry warnings land in logs/watch.log.
_LOGGER = logging.getLogger("uni_mail_watch")

_SOCKET_TIMEOUT_SECONDS = 15
# One initial attempt plus one retry per configured delay.
_RETRY_DELAYS_SECONDS = (3, 6, 12, 24)

_AUTHENTICATION_ERROR_MARKERS = (
    "authentication",
    "authenticate",
    "auth failed",
    "credentials",
    "invalid password",
    "invalid user",
    "login",
)

# Parts of these types without an attachment disposition are the message body,
# even when a malformed sender puts a filename on them.
_INLINE_BODY_CONTENT_TYPES = frozenset({"text/plain", "text/html"})

# C0/C1 control characters and DEL: removed from untrusted attachment names so
# they cannot inject line breaks into logs, Markdown or toast XML.
_CONTROL_CHARACTERS = dict.fromkeys(
    [*range(0x00, 0x20), 0x7F, *range(0x80, 0xA0)]
)


class EmailFetchError(RuntimeError):
    """Raised when an IMAP operation cannot complete successfully."""


class _AuthenticationError(EmailFetchError):
    """Raised when the server rejects the credentials; never retried."""


@dataclass(frozen=True)
class FetchedEmail:
    message_id: str
    subject: str
    sender: str
    date_str: str
    snippet: str
    attachments: list[str] = field(default_factory=list)

    @property
    def has_attachments(self) -> bool:
        """Backwards-compatible flag; derived from the attachment names."""
        return bool(self.attachments)


_MONTH_ABBREVIATIONS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _decode_mime_header(value: object) -> str:
    """Decode RFC 2047 encoded words in a header value.

    RFC 2231 filenames are already decoded by ``Message.get_filename``; raw
    8-bit values may arrive as surrogate escapes. Either form is normalised to
    real Unicode here so Sinhala and other filenames stay intact.
    """
    if not value:
        return ""

    if isinstance(value, tuple):
        value = "".join(str(part) for part in value)
    elif isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            value = value.encode("utf-8", "surrogateescape").decode(
                "utf-8", "replace"
            )

    decoded: list[str] = []
    for part, charset in decode_header(value):
        if isinstance(part, bytes):
            try:
                decoded.append(part.decode(charset or "utf-8", errors="replace"))
            except LookupError:
                decoded.append(part.decode("utf-8", errors="replace"))
        else:
            decoded.append(part)
    return "".join(decoded)


def _decode_header_value(value: str | None) -> str:
    return _decode_mime_header(value)


def _display_header(value: object) -> str:
    """Decode a header for display, dropping control characters.

    Headers are untrusted: an ESC byte would let a sender rewrite the console
    or inject terminal escape sequences into ``--dry-run`` output.
    """
    return _decode_mime_header(value).translate(_CONTROL_CHARACTERS)


def _is_inline_embedded_image(part: Message) -> bool:
    """Return True for inline CID images embedded in HTML mail bodies.

    Marketing/HTML messages often include tracking pixels and banners (e.g.
    s1.gif, r.gif, banner.jpg) as inline image parts with a Content-ID. These
    are not user-facing attachments and should not be reported.
    """
    content_type = part.get_content_type().lower()
    if not content_type.startswith("image/"):
        return False
    disposition = (part.get_content_disposition() or "").lower()
    if disposition == "inline":
        return True
    return bool((part.get("Content-ID") or "").strip())


def _is_attachment_part(part: Message) -> bool:
    """Return True when a MIME part is an attachment rather than body text.

    A part is an attachment when it declares ``Content-Disposition:
    attachment`` or carries a filename, except for inline ``text/plain`` and
    ``text/html`` body parts and inline embedded HTML images.
    """
    if part.is_multipart():
        return False
    if _is_inline_embedded_image(part):
        return False
    if part.get_content_disposition() == "attachment":
        return True
    if part.get_content_type().lower() in _INLINE_BODY_CONTENT_TYPES:
        return False
    return bool(part.get_filename())


def _normalize_attachment_name(raw_name: str) -> str:
    """Turn an untrusted filename into a safe, display-only label.

    Directory segments are stripped (``../../evil.exe`` becomes ``evil.exe``)
    and control characters are removed. The payload is never decoded just to
    read the name.
    """
    name = _decode_mime_header(raw_name).replace("\\", "/")
    name = os.path.basename(name).translate(_CONTROL_CHARACTERS)
    return name.strip()


def _extract_attachments(message: Message) -> list[str]:
    """Collect attachment filenames without decoding their payloads."""
    attachments: list[str] = []
    seen: set[str] = set()
    for part in message.walk():
        if not _is_attachment_part(part):
            continue
        raw_name = part.get_filename()
        if not raw_name:
            continue
        name = _normalize_attachment_name(raw_name)
        if not name or name in {".", ".."}:
            continue
        # Windows treats names case-insensitively, so dedupe on casefold.
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        attachments.append(name)
    return attachments


def _decode_part(part: Message) -> str:
    payload = part.get_payload(decode=True)
    charset = part.get_content_charset() or "utf-8"
    if payload is None:
        raw_payload = part.get_payload()
        if isinstance(raw_payload, str):
            return raw_payload
        if isinstance(raw_payload, bytes):
            payload = raw_payload
        else:
            return ""

    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _clean_html(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for element in soup(["style", "script", "head", "title", "meta", "noscript"]):
        element.decompose()
    return soup.get_text(separator=" ", strip=True)


def _message_text(message: Message) -> str:
    plain_text: list[str] = []
    html_text: list[str] = []

    for part in message.walk():
        if part.is_multipart() or _is_attachment_part(part):
            continue

        content_type = part.get_content_type().lower()
        if content_type == "text/plain":
            text = _decode_part(part)
            if text.strip():
                plain_text.append(text)
        elif content_type == "text/html":
            text = _clean_html(_decode_part(part))
            if text.strip():
                html_text.append(text)

    text = "\n".join(plain_text if plain_text else html_text)
    return " ".join(text.split())


def _to_fetched_email(raw_message: bytes) -> FetchedEmail:
    message = BytesParser().parsebytes(raw_message)
    text = _message_text(message)
    return FetchedEmail(
        message_id=_decode_header_value(message.get("Message-ID")),
        subject=_display_header(message.get("Subject")),
        sender=_display_header(message.get("From")),
        date_str=_display_header(message.get("Date")),
        snippet=text.translate(_CONTROL_CHARACTERS)[:250],
        attachments=_extract_attachments(message),
    )


def _since_date(lookback_days: int) -> str:
    since = date.today() - timedelta(days=lookback_days)
    month = _MONTH_ABBREVIATIONS[since.month - 1]
    return f"{since.day:02d}-{month}-{since.year:04d}"


def _is_authentication_failure(exc: BaseException) -> bool:
    if isinstance(exc, _AuthenticationError):
        return True
    if isinstance(exc, imaplib.IMAP4.abort):
        return False
    if not isinstance(exc, imaplib.IMAP4.error):
        return False
    message = str(exc).lower()
    return any(marker in message for marker in _AUTHENTICATION_ERROR_MARKERS)


def build_imap_ssl_context() -> ssl.SSLContext:
    """Build an SSL context for IMAP connections.

    Uses the system defaults (certificate verification enabled) but lowers the
    security level to SECLEVEL=1 so OpenSSL accepts legacy Diffie-Hellman key
    sizes used by some campus IMAP servers. This is scoped to the IMAP
    connection only.
    """
    context = ssl.create_default_context()
    context.set_ciphers("DEFAULT@SECLEVEL=1")
    return context


def _build_ssl_context() -> ssl.SSLContext:
    # Backwards-compatible internal name.
    return build_imap_ssl_context()


def _is_transient_error(exc: BaseException | None) -> bool:
    """Return True only for errors that may clear up once Wi-Fi reconnects."""
    if exc is None:
        return False
    # TLS/certificate errors will not resolve on retry (e.g. bad cert, DH config).
    if isinstance(exc, ssl.SSLError):
        return False
    if isinstance(exc, imaplib.IMAP4.abort):
        return True
    if isinstance(exc, imaplib.IMAP4.error):
        # Other protocol errors, including rejected credentials, are final.
        return False
    return isinstance(
        exc,
        (socket.gaierror, TimeoutError, ConnectionError, OSError, EOFError),
    )


def _fetch_once(
    host: str,
    port: int,
    username: str,
    password: str,
    lookback_days: int,
) -> list[FetchedEmail]:
    client: imaplib.IMAP4_SSL | None = None
    try:
        client = imaplib.IMAP4_SSL(
            host,
            port,
            ssl_context=_build_ssl_context(),
            timeout=_SOCKET_TIMEOUT_SECONDS,
        )
        try:
            client.login(username, password)
        except imaplib.IMAP4.abort as exc:
            # Connection dropped mid-login: safe to retry, no verdict on the
            # credentials was reached.
            raise EmailFetchError(
                f"IMAP connection dropped while logging in to {host}: {exc}"
            ) from exc
        except imaplib.IMAP4.error as exc:
            if _is_authentication_failure(exc):
                # Never retry bad credentials: repeated logins can lock out
                # the Uni account.
                raise _AuthenticationError(
                    f"IMAP authentication failed for {host}: {exc}"
                ) from exc
            raise EmailFetchError(f"IMAP login was rejected for {host}: {exc}") from exc
        except (OSError, EOFError) as exc:
            raise EmailFetchError(
                f"IMAP connection failed while logging in to {host}: {exc}"
            ) from exc

        status, _ = client.select("INBOX", readonly=True)
        if status != "OK":
            raise EmailFetchError(f"Could not select INBOX on {host}: {status}")

        since = _since_date(lookback_days)
        status, search_data = client.search(None, f'(SINCE "{since}")')
        if status != "OK":
            raise EmailFetchError(f"IMAP search failed on {host}: {status}")

        sequence_numbers = search_data[0].split() if search_data and search_data[0] else []
        emails: list[FetchedEmail] = []
        for sequence_number in sequence_numbers:
            status, fetch_data = client.fetch(sequence_number, "(BODY.PEEK[])")
            if status != "OK":
                raise EmailFetchError(
                    f"Could not fetch message {sequence_number.decode(errors='replace')} "
                    f"from {host}: {status}"
                )

            raw_message = next(
                (
                    item[1]
                    for item in fetch_data or []
                    if isinstance(item, tuple)
                    and len(item) > 1
                    and isinstance(item[1], bytes)
                ),
                None,
            )
            if raw_message is None:
                raise EmailFetchError(
                    f"IMAP returned no message body for sequence "
                    f"{sequence_number.decode(errors='replace')} from {host}"
                )
            emails.append(_to_fetched_email(raw_message))
        return emails
    except EmailFetchError:
        raise
    except (imaplib.IMAP4.error, OSError, EOFError) as exc:
        raise EmailFetchError(f"IMAP connection or fetch failed for {host}: {exc}") from exc
    finally:
        if client is not None:
            try:
                client.logout()
            except (imaplib.IMAP4.error, OSError, EOFError):
                pass


def fetch_recent_emails(
    host: str,
    port: int,
    username: str,
    password: str,
    lookback_days: int,
) -> list[FetchedEmail]:
    """Fetch recent mail, retrying transient failures after sleep/wake.

    Task Scheduler can start this immediately after the laptop wakes, while
    Wi-Fi is still reconnecting. The first attempt usually fails with DNS or
    connection errors, so retry with exponential backoff. Authentication
    failures and SSL/TLS errors are never retried.
    """
    max_attempts = len(_RETRY_DELAYS_SECONDS) + 1
    last_error: EmailFetchError | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            return _fetch_once(host, port, username, password, lookback_days)
        except _AuthenticationError:
            raise
        except EmailFetchError as exc:
            if not _is_transient_error(exc.__cause__):
                raise
            last_error = exc
        except (imaplib.IMAP4.abort, OSError, EOFError) as exc:
            # _fetch_once normally wraps these; stay defensive and wrap them
            # here so callers always receive EmailFetchError.
            wrapped = EmailFetchError(
                f"IMAP connection or fetch failed for {host}: {exc}"
            )
            if not _is_transient_error(exc):
                raise wrapped from exc
            last_error = wrapped

        if attempt == max_attempts:
            break

        delay = _RETRY_DELAYS_SECONDS[attempt - 1]
        _LOGGER.warning(
            "IMAP connection attempt %d/%d to %s failed: %s. "
            "Retrying in %d seconds.",
            attempt,
            max_attempts,
            host,
            last_error,
            delay,
        )
        time.sleep(delay)

    cause = (last_error.__cause__ if last_error is not None else None) or last_error
    raise EmailFetchError(
        f"IMAP connection or fetch failed for {host} "
        f"after {max_attempts} attempts: {cause}"
    ) from cause