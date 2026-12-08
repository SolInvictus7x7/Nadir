"""Unit tests for `nadir.config` home seeding, validation, and prompt hot-reloading."""

from pathlib import Path

import pytest

from nadir.config import (
    CONFIG_FILENAME,
    DEFAULT_HOME_DIRNAME,
    ENV_NADIR_HOME,
    PROMPT_FILENAME,
    load_config,
    load_prompt,
    resolve_nadir_home,
)
from nadir.errors import NadirError
from nadir.models import (
    DEFAULT_AUDITOR_MODEL,
    DEFAULT_NADIR_PORT,
    DEFAULT_TIMEOUT_SECONDS,
    NadirConfig,
    NadirErrorCode,
)


def test_default_home_auto_seeds_config_and_prompt_without_overwriting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_user_home = tmp_path / "user_home"
    fake_user_home.mkdir()
    monkeypatch.delenv(ENV_NADIR_HOME, raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_user_home))

    expected_home = (fake_user_home / DEFAULT_HOME_DIRNAME).resolve()
    assert resolve_nadir_home() == expected_home
    assert not expected_home.exists()

    cfg = load_config()
    assert cfg == NadirConfig()
    assert cfg.server.port == DEFAULT_NADIR_PORT
    assert cfg.auditor.model == DEFAULT_AUDITOR_MODEL
    assert cfg.auditor.timeout_seconds == DEFAULT_TIMEOUT_SECONDS
    assert (expected_home / CONFIG_FILENAME).is_file()
    assert (expected_home / PROMPT_FILENAME).is_file()

    prompt = load_prompt()
    assert "Uncommitted" in prompt
    assert "as any" in prompt

    # Existing user customizations must never be overwritten on subsequent loads.
    (expected_home / CONFIG_FILENAME).write_text(
        "[server]\nport = 61234\n",
        encoding="utf-8",
    )
    (expected_home / PROMPT_FILENAME).write_text("User custom prompt", encoding="utf-8")
    assert load_config().server.port == 61234
    assert load_prompt() == "User custom prompt"


def test_nadir_home_env_override_hot_reload_and_reseed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom_home = tmp_path / "custom_home"
    custom_home.mkdir()
    (custom_home / CONFIG_FILENAME).write_text(
        "[server]\nport = 62347\n[auditor]\ntimeout_seconds = 1200\n",
        encoding="utf-8",
    )
    (custom_home / PROMPT_FILENAME).write_text("Custom prompt v1", encoding="utf-8")

    monkeypatch.setenv(ENV_NADIR_HOME, str(custom_home))
    assert resolve_nadir_home() == custom_home.resolve()
    assert load_config().auditor.timeout_seconds == 1200
    assert load_prompt() == "Custom prompt v1"

    # Editing PROMPT.md takes effect immediately without reloading config.
    (custom_home / PROMPT_FILENAME).write_text("Custom prompt v2", encoding="utf-8")
    assert load_prompt() == "Custom prompt v2"

    # Deleting PROMPT.md restores the packaged default on next load.
    (custom_home / PROMPT_FILENAME).unlink()
    reseeded_prompt = load_prompt()
    assert "Uncommitted" in reseeded_prompt
    assert (custom_home / PROMPT_FILENAME).is_file()

def test_load_config_rejects_missing_or_invalid_files(tmp_path: Path) -> None:
    missing = tmp_path / "missing.toml"
    with pytest.raises(NadirError) as missing_exc:
        load_config(missing)
    assert missing_exc.value.code == NadirErrorCode.INVALID_CONFIG
    assert not missing.exists()

    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("[server\nport = 123\n", encoding="utf-8")
    with pytest.raises(NadirError) as syntax_exc:
        load_config(bad_toml)
    assert syntax_exc.value.code == NadirErrorCode.INVALID_CONFIG

    bad_port = tmp_path / "bad_port.toml"
    bad_port.write_text("[server]\nport = 70000\n", encoding="utf-8")
    with pytest.raises(NadirError) as port_exc:
        load_config(bad_port)
    assert port_exc.value.code == NadirErrorCode.INVALID_CONFIG


def test_load_prompt_rejects_missing_or_blank_prompt(tmp_path: Path) -> None:
    missing = tmp_path / "PROMPT.md"
    with pytest.raises(NadirError) as missing_exc:
        load_prompt(missing)
    assert missing_exc.value.code == NadirErrorCode.MISSING_PROMPT
    assert not missing.exists()

    empty_prompt = tmp_path / "EMPTY_PROMPT.md"
    empty_prompt.write_text("   \n\t  ", encoding="utf-8")
    with pytest.raises(NadirError) as empty_exc:
        load_prompt(empty_prompt)
    assert empty_exc.value.code == NadirErrorCode.MISSING_PROMPT
