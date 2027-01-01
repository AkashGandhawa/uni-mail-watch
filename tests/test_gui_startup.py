from pathlib import Path

from src.ui.app import should_open_settings_on_startup


def test_should_open_settings_on_startup_when_env_missing(tmp_path) -> None:
    env_path = tmp_path / ".env"
    assert should_open_settings_on_startup(env_path) is True


def test_should_open_settings_on_startup_when_env_exists(tmp_path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("UNI_USERNAME=x\n", encoding="utf-8")
    assert should_open_settings_on_startup(env_path) is False
