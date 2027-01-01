"""Tests for .env settings read/write helpers and keyring-backed password storage."""

import src.config as config


class _FakeKeyring:
    def __init__(self):
        self.store: dict[tuple[str, str], str] = {}
        self.set_calls: list[tuple[str, str, str]] = []
        self.get_calls: list[tuple[str, str]] = []
        self.delete_calls: list[tuple[str, str]] = []

    def get_password(self, service: str, username: str):
        self.get_calls.append((service, username))
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str):
        self.set_calls.append((service, username, password))
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str):
        self.delete_calls.append((service, username))
        self.store.pop((service, username), None)


class _BrokenKeyring(_FakeKeyring):
    def get_password(self, service: str, username: str):
        raise RuntimeError("keyring unavailable")

    def set_password(self, service: str, username: str, password: str):
        raise RuntimeError("keyring unavailable")

    def delete_password(self, service: str, username: str):
        raise RuntimeError("keyring unavailable")


def _clear_env(monkeypatch) -> None:
    for k in [
        "UNI_IMAP_HOST", "UNI_IMAP_PORT",
        "UNI_USERNAME", "UNI_PASSWORD", "UNI_WEBMAIL_URL",
        "LOOKBACK_DAYS", "DB_PATH", "RETENTION_DAYS",
    ]:
        monkeypatch.delenv(k, raising=False)


def test_read_env_settings_defaults_when_missing(tmp_path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(config, "get_env_path", lambda: env_path)
    monkeypatch.setattr(config, "get_db_path", lambda: tmp_path / "mail_state.db")
    monkeypatch.setattr(config, "keyring", _FakeKeyring())
    _clear_env(monkeypatch)

    values = config.read_env_settings(env_path)

    assert not env_path.exists()
    assert values["UNI_IMAP_HOST"] == "mail.university.edu"
    assert values["UNI_IMAP_PORT"] == "993"
    assert values["UNI_USERNAME"] == ""
    assert values["UNI_PASSWORD"] == ""
    assert values["UNI_WEBMAIL_URL"] == ""
    assert values["LOOKBACK_DAYS"] == "2"
    assert values["DB_PATH"] == str(tmp_path / "mail_state.db")
    assert values["RETENTION_DAYS"] == "30"


def test_save_env_settings_stores_password_in_keyring_and_blanks_env(tmp_path, monkeypatch) -> None:
    env_path = tmp_path / "data" / ".env"
    fake = _FakeKeyring()
    monkeypatch.setattr(config, "get_db_path", lambda: tmp_path / "mail_state.db")
    monkeypatch.setattr(config, "keyring", fake)
    _clear_env(monkeypatch)

    saved = config.save_env_settings(
        {
            "UNI_IMAP_HOST": "mail.example.edu",
            "UNI_IMAP_PORT": "993",
            "UNI_USERNAME": "user@example.edu",
            "UNI_PASSWORD": "secret",
            "UNI_WEBMAIL_URL": "https://webmail.example.edu",
            "LOOKBACK_DAYS": "5",
            "DB_PATH": "C:/tmp/mail.db",
            "RETENTION_DAYS": "45",
        },
        env_path,
        reload=True,
    )

    assert saved == env_path
    assert env_path.exists()
    text = env_path.read_text(encoding="utf-8")
    assert "UNI_IMAP_HOST='mail.example.edu'" in text or "UNI_IMAP_HOST=mail.example.edu" in text
    assert "UNI_USERNAME='user@example.edu'" in text or "UNI_USERNAME=user@example.edu" in text
    # Password must NOT be stored in plaintext in .env when keyring succeeds.
    assert "secret" not in text
    assert "UNI_PASSWORD=''" in text or "UNI_PASSWORD=" in text
    # But it is stored in keyring.
    assert fake.store[(config.KEYRING_SERVICE, "user@example.edu")] == "secret"

    # Reloaded into process env for this session.
    import os
    assert os.environ["UNI_IMAP_HOST"] == "mail.example.edu"
    assert os.environ["UNI_USERNAME"] == "user@example.edu"
    assert os.environ["UNI_WEBMAIL_URL"] == "https://webmail.example.edu"
    assert os.environ["LOOKBACK_DAYS"] == "5"
    assert os.environ["UNI_PASSWORD"] == "secret"

    # Round-trip via reader prefers keyring.
    values = config.read_env_settings(env_path)
    assert values["UNI_IMAP_HOST"] == "mail.example.edu"
    assert values["UNI_PASSWORD"] == "secret"
    assert values["UNI_WEBMAIL_URL"] == "https://webmail.example.edu"
    assert values["RETENTION_DAYS"] == "45"


def test_read_env_settings_prefers_keyring_over_env_file(tmp_path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("UNI_USERNAME=user@example.edu\nUNI_PASSWORD=from-env\n", encoding="utf-8")
    fake = _FakeKeyring()
    fake.store[(config.KEYRING_SERVICE, "user@example.edu")] = "from-keyring"
    monkeypatch.setattr(config, "keyring", fake)
    _clear_env(monkeypatch)

    values = config.read_env_settings(env_path)

    assert values["UNI_USERNAME"] == "user@example.edu"
    assert values["UNI_PASSWORD"] == "from-keyring"


def test_read_env_settings_falls_back_to_env_when_keyring_missing(tmp_path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("UNI_USERNAME=user@example.edu\nUNI_PASSWORD=from-env\n", encoding="utf-8")
    monkeypatch.setattr(config, "keyring", _FakeKeyring())  # empty keyring
    _clear_env(monkeypatch)

    values = config.read_env_settings(env_path)

    assert values["UNI_PASSWORD"] == "from-env"


def test_read_env_settings_falls_back_to_env_when_keyring_errors(tmp_path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("UNI_USERNAME=user@example.edu\nUNI_PASSWORD=from-env\n", encoding="utf-8")
    monkeypatch.setattr(config, "keyring", _BrokenKeyring())
    _clear_env(monkeypatch)

    values = config.read_env_settings(env_path)

    assert values["UNI_PASSWORD"] == "from-env"


def test_save_env_settings_falls_back_to_env_when_keyring_unavailable(tmp_path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    monkeypatch.setattr(config, "get_db_path", lambda: tmp_path / "mail_state.db")
    monkeypatch.setattr(config, "keyring", _BrokenKeyring())
    _clear_env(monkeypatch)

    config.save_env_settings(
        {
            "UNI_IMAP_HOST": "mail.example.edu",
            "UNI_IMAP_PORT": "993",
            "UNI_USERNAME": "user@example.edu",
            "UNI_PASSWORD": "secret",
            "UNI_WEBMAIL_URL": "",
            "LOOKBACK_DAYS": "2",
            "DB_PATH": "mail_state.db",
            "RETENTION_DAYS": "30",
        },
        env_path,
        reload=False,
    )

    text = env_path.read_text(encoding="utf-8")
    # Fallback keeps dev/CI workflow working.
    assert "UNI_PASSWORD='secret'" in text or "UNI_PASSWORD=secret" in text


def test_save_env_settings_preserves_unrelated_keys_and_comments(tmp_path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "# keep this comment\nUNI_USERNAME=old@example.com\nCUSTOM_NOTE=keepme\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "get_db_path", lambda: tmp_path / "mail_state.db")
    monkeypatch.setattr(config, "keyring", _FakeKeyring())
    _clear_env(monkeypatch)

    config.save_env_settings(
        {
            "UNI_IMAP_HOST": "mail.university.edu",
            "UNI_IMAP_PORT": "993",
            "UNI_USERNAME": "new@example.com",
            "UNI_PASSWORD": "pw",
            "UNI_WEBMAIL_URL": "",
            "LOOKBACK_DAYS": "2",
            "DB_PATH": "mail_state.db",
            "RETENTION_DAYS": "30",
        },
        env_path,
        reload=False,
    )

    text = env_path.read_text(encoding="utf-8")
    assert "# keep this comment" in text
    assert "CUSTOM_NOTE=keepme" in text
    assert "new@example.com" in text
    assert "old@example.com" not in text
    # Password should be in keyring, not in .env.
    assert "pw" not in text


def test_save_env_settings_validates_integers(tmp_path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    monkeypatch.setattr(config, "get_db_path", lambda: tmp_path / "mail_state.db")
    monkeypatch.setattr(config, "keyring", _FakeKeyring())

    try:
        config.save_env_settings(
            {
                "UNI_IMAP_HOST": "mail.example.edu",
                "UNI_IMAP_PORT": "not-a-port",
                "UNI_USERNAME": "u",
                "UNI_PASSWORD": "p",
                "UNI_WEBMAIL_URL": "",
                "LOOKBACK_DAYS": "2",
                "DB_PATH": "mail_state.db",
                "RETENTION_DAYS": "30",
            },
            env_path,
            reload=False,
        )
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "UNI_IMAP_PORT" in str(exc)
    assert not env_path.exists() or "not-a-port" not in env_path.read_text(encoding="utf-8")
