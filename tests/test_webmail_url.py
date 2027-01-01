"""Tests for configurable UNI_WEBMAIL_URL and the 'Open Webmail' toast action."""

import tempfile
from pathlib import Path
from unittest.mock import patch

import src.config as config
from src.fetcher import FetchedEmail
from src.notifier import notify_new_emails
from src.rules import RuleMatch


def _email() -> FetchedEmail:
    return FetchedEmail(
        message_id="<msg-1@example.edu>",
        subject="Hello",
        sender="sender@example.edu",
        date_str="",
        snippet="Body",
        attachments=[],
    )


def _isolated_env(monkeypatch, env_path: Path) -> None:
    monkeypatch.setattr(config, "get_env_path", lambda: env_path)
    monkeypatch.setenv("UNI_IMAP_HOST", "mail.example.edu")
    monkeypatch.setenv("UNI_IMAP_PORT", "993")
    monkeypatch.setenv("UNI_USERNAME", "user@example.edu")
    monkeypatch.setenv("UNI_PASSWORD", "secret")


def test_config_defaults_webmail_url_to_https_imap_host(tmp_path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    _isolated_env(monkeypatch, env_path)
    monkeypatch.delenv("UNI_WEBMAIL_URL", raising=False)

    cfg = config.Config.from_env()
    assert cfg.webmail_url == "https://mail.example.edu"
    assert config.resolve_webmail_url(env_path) == "https://mail.example.edu"


def test_config_webmail_url_override_and_env_round_trip(tmp_path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    _isolated_env(monkeypatch, env_path)

    config.save_env_settings(
        {
            "UNI_IMAP_HOST": "mail.example.edu",
            "UNI_IMAP_PORT": "993",
            "UNI_USERNAME": "user@example.edu",
            "UNI_PASSWORD": "secret",
            "UNI_WEBMAIL_URL": "https://webmail.example.edu/roundcube",
            "LOOKBACK_DAYS": "2",
            "DB_PATH": str(tmp_path / "mail_state.db"),
            "RETENTION_DAYS": "30",
        },
        env_path,
        reload=True,
    )

    assert config.read_env_settings(env_path)["UNI_WEBMAIL_URL"] == "https://webmail.example.edu/roundcube"
    assert config.Config.from_env().webmail_url == "https://webmail.example.edu/roundcube"
    assert config.resolve_webmail_url(env_path) == "https://webmail.example.edu/roundcube"


def test_notification_uses_configured_webmail_url() -> None:
    with tempfile.TemporaryDirectory() as directory:
        with patch("src.notifier.Notification") as notification:
            notify_new_emails(
                [(_email(), RuleMatch())],
                directory,
                webmail_url="https://webmail.example.edu",
            )

    actions = [call.kwargs for call in notification.return_value.add_actions.call_args_list]
    assert {"label": "Open Webmail", "launch": "https://webmail.example.edu"} in actions
    assert any(item["label"] == "Open Digest" for item in actions)


def test_notification_falls_back_to_configured_env_url() -> None:
    with tempfile.TemporaryDirectory() as directory:
        with patch("src.notifier.Notification") as notification, patch(
            "src.notifier.resolve_webmail_url", return_value="https://mail.example.edu"
        ):
            notify_new_emails([(_email(), RuleMatch())], directory)

    launches = [call.kwargs.get("launch") for call in notification.return_value.add_actions.call_args_list]
    assert "https://mail.example.edu" in launches


def test_notification_rejects_non_http_webmail_url() -> None:
    with tempfile.TemporaryDirectory() as directory:
        with patch("src.notifier.Notification") as notification:
            notify_new_emails(
                [(_email(), RuleMatch())],
                directory,
                webmail_url="javascript:alert(1)",
            )

    labels = [call.kwargs.get("label") for call in notification.return_value.add_actions.call_args_list]
    assert "Open Webmail" not in labels
    assert "Open Digest" in labels


def test_no_hardcoded_webmail_placeholder_remains() -> None:
    root = Path(__file__).resolve().parent.parent
    files = list((root / "src").rglob("*.py")) + [
        root / "main.py",
        root / ".env.example",
    ] + list((root / "tests").rglob("*.py"))
    placeholder = "webmail" + ".university.edu"
    for path in files:
        assert placeholder not in path.read_text(encoding="utf-8"), path
