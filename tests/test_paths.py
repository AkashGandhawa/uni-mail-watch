from pathlib import Path

import src.paths as paths


def test_dev_mode_uses_repo_root(monkeypatch) -> None:
    # Simulate source/dev mode.
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(paths.sys, "frozen", False, raising=False)

    repo_root = Path(paths.__file__).resolve().parent.parent

    assert paths.is_frozen() is False
    assert paths.get_app_dir() == repo_root
    assert paths.get_data_dir() == repo_root
    assert paths.get_env_path() == repo_root / ".env"
    assert paths.get_rules_path() == repo_root / "rules.json"
    assert paths.get_db_path() == repo_root / "mail_state.db"
    assert paths.get_digests_dir() == repo_root / "digests"
    assert paths.get_digests_dir().is_dir()

    # Lazy exported constants/functions resolve consistently.
    assert paths.ENV_FILE == repo_root / ".env"
    assert paths.RULES_FILE == repo_root / "rules.json"
    assert paths.DB_FILE == repo_root / "mail_state.db"
    assert paths.DIGESTS_DIR == repo_root / "digests"


def test_frozen_mode_uses_localappdata_and_creates_dirs(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    data_dir = tmp_path / "UniMailWatch"

    assert paths.is_frozen() is True
    assert paths.get_app_dir() == Path(paths.sys.executable).resolve().parent
    assert paths.get_data_dir() == data_dir
    assert data_dir.is_dir()

    assert paths.get_env_path() == data_dir / ".env"
    assert paths.get_rules_path() == data_dir / "rules.json"
    assert paths.get_db_path() == data_dir / "mail_state.db"

    digests = paths.get_digests_dir()
    assert digests == data_dir / "digests"
    assert digests.is_dir()

    # Exported constants resolve in frozen mode too.
    assert paths.ENV_FILE == data_dir / ".env"
    assert paths.RULES_FILE == data_dir / "rules.json"
    assert paths.DB_FILE == data_dir / "mail_state.db"
    assert paths.DIGESTS_DIR == data_dir / "digests"


def test_ensure_default_config_copies_bundled_rules_in_frozen_mode(monkeypatch, tmp_path) -> None:
    # Frozen app dir contains bundled template; data dir starts empty.
    app_dir = tmp_path / "app"
    localappdata = tmp_path / "local"
    app_dir.mkdir()
    localappdata.mkdir()
    bundled = app_dir / "rules.example.json"
    bundled.write_text('{"URGENT": {"subject_keywords": ["exam"]}}\n', encoding="utf-8")

    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(localappdata))
    monkeypatch.setattr(paths.sys, "executable", str(app_dir / "UniMailWatch.exe"), raising=False)

    rules_path = paths.get_rules_path()
    assert not rules_path.exists()

    copied = paths.ensure_default_config()
    assert copied == rules_path
    assert rules_path.exists()
    assert rules_path.read_text(encoding="utf-8") == bundled.read_text(encoding="utf-8")

    # Existing user rules are never overwritten.
    rules_path.write_text('{"URGENT": {"subject_keywords": ["custom"]}}\n', encoding="utf-8")
    copied_again = paths.ensure_default_config()
    assert copied_again == rules_path
    assert "custom" in rules_path.read_text(encoding="utf-8")


def test_ensure_default_config_uses_onefile_bundle_dir(monkeypatch, tmp_path) -> None:
    bundle_dir = tmp_path / "_MEIPASS"
    localappdata = tmp_path / "local"
    bundle_dir.mkdir()
    localappdata.mkdir()
    bundled = bundle_dir / "rules.example.json"
    bundled.write_text('{"URGENT": {"subject_keywords": ["bundle"]}}\n', encoding="utf-8")

    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    monkeypatch.setattr(paths.sys, "_MEIPASS", str(bundle_dir), raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(localappdata))
    monkeypatch.setattr(paths.sys, "executable", str(tmp_path / "UniMailWatch.exe"), raising=False)

    copied = paths.ensure_default_config()
    assert copied == localappdata / "UniMailWatch" / "rules.json"
    assert copied.read_text(encoding="utf-8") == bundled.read_text(encoding="utf-8")
