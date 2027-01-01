import imaplib
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values, load_dotenv, set_key

from src.fetcher import build_imap_ssl_context
from src.paths import get_db_path, get_env_path

try:
    import keyring
except Exception:  # pragma: no cover - optional at runtime; fallback to .env
    keyring = None  # type: ignore[assignment]


# Canonical keys written by the Settings UI.
ENV_KEYS = [
    "UNI_IMAP_HOST",
    "UNI_IMAP_PORT",
    "UNI_USERNAME",
    "UNI_PASSWORD",
    "UNI_WEBMAIL_URL",
    "LOOKBACK_DAYS",
    "DB_PATH",
    "RETENTION_DAYS",
]

_INT_KEYS = {"UNI_IMAP_PORT", "LOOKBACK_DAYS", "RETENTION_DAYS"}

KEYRING_SERVICE = "UniMailWatch"


def _env(name: str, default: str = "") -> str:
    """Read UNI_* env vars."""
    value = os.getenv(f"UNI_{name}")
    if value is None:
        return default
    return value


def _keyring_username(username: str) -> str:
    return username.strip()


def _get_password(username: str) -> str | None:
    """Read password from OS credential manager. Never raises; never logs secrets."""
    account = _keyring_username(username)
    if not account or keyring is None:
        return None
    try:
        value = keyring.get_password(KEYRING_SERVICE, account)
    except Exception:
        return None
    if not isinstance(value, str) or not value:
        return None
    return value


def _set_password(username: str, password: str) -> bool:
    """Store password in OS credential manager. Never raises; never logs secrets."""
    account = _keyring_username(username)
    if not account or keyring is None or not password:
        return False
    try:
        keyring.set_password(KEYRING_SERVICE, account, password)
    except Exception:
        return False
    return True


def _delete_password(username: str) -> bool:
    """Delete password from OS credential manager. Never raises; never logs secrets."""
    account = _keyring_username(username)
    if not account or keyring is None:
        return False
    try:
        keyring.delete_password(KEYRING_SERVICE, account)
    except Exception:
        # Missing entry or unavailable backend: treat as non-fatal.
        return False
    return True


def default_webmail_url(imap_host: str) -> str:
    """Derive a webmail URL from the IMAP host when no explicit URL is set."""
    host = (imap_host or "").strip()
    if not host:
        return ""
    if host.startswith(("http://", "https://")):
        return host
    return f"https://{host}"


def resolve_webmail_url(env_path: str | Path | None = None) -> str:
    """Return UNI_WEBMAIL_URL, falling back to https://<UNI_IMAP_HOST>."""
    path = Path(env_path) if env_path is not None else get_env_path()
    load_dotenv(dotenv_path=path)
    configured = _env("WEBMAIL_URL", "").strip()
    if configured:
        return configured
    return default_webmail_url(_env("IMAP_HOST", "mail.university.edu").strip())


@dataclass(frozen=True)
class Config:
    imap_host: str
    imap_port: int
    username: str
    password: str
    webmail_url: str = ""
    lookback_days: int = 2
    db_path: str = ""
    retention_days: int = 30

    @classmethod
    def from_env(cls) -> "Config":
        env_path = get_env_path()
        load_dotenv(dotenv_path=env_path)

        username = _env("USERNAME", "").strip()
        password = _get_password(username) or _env("PASSWORD", "")
        missing = [
            name
            for name, value in (
                ("UNI_USERNAME", username),
                ("UNI_PASSWORD", password),
            )
            if not value
        ]
        if missing:
            names = " and ".join(missing)
            raise ValueError(
                f"{names} must be set and non-empty. Configure UNI_PASSWORD in Windows "
                "Credential Manager (recommended) or in the .env file for dev/fallback."
            )

        imap_host = _env("IMAP_HOST", "mail.university.edu").strip()
        webmail_url = _env("WEBMAIL_URL", "").strip() or default_webmail_url(imap_host)
        return cls(
            imap_host=imap_host,
            imap_port=int(_env("IMAP_PORT", "993")),
            username=username,
            password=password,
            webmail_url=webmail_url,
            lookback_days=int(os.getenv("LOOKBACK_DAYS", "2")),
            db_path=os.getenv("DB_PATH", str(get_db_path())),
            retention_days=int(os.getenv("RETENTION_DAYS", "30")),
        )


def read_env_settings(env_path: str | Path | None = None) -> dict[str, str]:
    """Read .env settings with defaults; missing file yields defaults only."""
    path = Path(env_path) if env_path is not None else get_env_path()
    file_values = dotenv_values(path) if path.exists() else {}

    def pick(*keys: str, default: str = "") -> str:
        for key in keys:
            if key in file_values and file_values[key] is not None:
                return str(file_values[key])
        for key in keys:
            val = os.getenv(key)
            if val is not None:
                return val
        return default

    username = pick("UNI_USERNAME", default="").strip()
    password = _get_password(username) or pick("UNI_PASSWORD", default="")

    return {
        "UNI_IMAP_HOST": pick("UNI_IMAP_HOST", default="mail.university.edu").strip(),
        "UNI_IMAP_PORT": pick("UNI_IMAP_PORT", default="993").strip(),
        "UNI_USERNAME": username,
        "UNI_PASSWORD": password,
        "UNI_WEBMAIL_URL": pick("UNI_WEBMAIL_URL", default="").strip(),
        "LOOKBACK_DAYS": pick("LOOKBACK_DAYS", default="2").strip(),
        "DB_PATH": pick("DB_PATH", default=str(get_db_path())),
        "RETENTION_DAYS": pick("RETENTION_DAYS", default="30").strip(),
    }


def save_env_settings(
    values: dict[str, str],
    env_path: str | Path | None = None,
    *,
    reload: bool = True,
) -> Path:
    """Validate and persist settings to .env, preserving unrelated keys/comments."""
    path = Path(env_path) if env_path is not None else get_env_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.touch()

    normalized: dict[str, str] = {}
    for key in ENV_KEYS:
        raw = str(values.get(key, "")).strip()
        if key in _INT_KEYS:
            if raw == "":
                raise ValueError(f"{key} must be an integer.")
            try:
                int(raw)
            except ValueError as exc:
                raise ValueError(f"{key} must be an integer.") from exc
        normalized[key] = raw

    # Prefer Windows Credential Manager for the password; fall back to .env for dev/CI.
    password = normalized.get("UNI_PASSWORD", "")
    username = normalized.get("UNI_USERNAME", "")
    password_stored_in_keyring = False
    if password and _set_password(username, password):
        password_stored_in_keyring = True
        normalized["UNI_PASSWORD"] = ""
    elif not password and username:
        # Best-effort cleanup when user explicitly clears the password.
        _delete_password(username)

    for key in ENV_KEYS:
        # quote_mode="never" keeps the file simple and readable; values here are
        # plain hostnames, usernames, numbers, and paths.
        set_key(str(path), key, normalized[key], quote_mode="never")

    if reload:
        # Keep the resolved password available to this process when keyring was used.
        # Avoid writing the secret to .env; only the process env gets the in-memory value.
        if password_stored_in_keyring:
            os.environ["UNI_PASSWORD"] = password
        load_dotenv(dotenv_path=path, override=True)
        if password_stored_in_keyring:
            os.environ["UNI_PASSWORD"] = password
    return path


def test_imap_connection(
    host: str,
    port: int,
    username: str,
    password: str,
    *,
    timeout: float = 10.0,
    ssl_context=None,
) -> None:
    """Read-only IMAP connectivity check (login, read-only inbox select, logout)."""
    client: imaplib.IMAP4_SSL | None = None
    try:
        client = imaplib.IMAP4_SSL(
            host.strip(),
            int(port),
            timeout=timeout,
            ssl_context=ssl_context or build_imap_ssl_context(),
        )
        status, _data = client.login(username.strip(), password)
        if status != "OK":
            raise ValueError(f"IMAP login failed: {status}")
        status, _data = client.select("INBOX", readonly=True)
        if status != "OK":
            raise ValueError(f"IMAP INBOX select failed: {status}")
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                try:
                    client.shutdown()
                except Exception:
                    pass
