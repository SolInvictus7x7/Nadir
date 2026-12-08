"""Unit tests for `nadir.config` loading, validation, and prompt hot-reloading."""

from pathlib import Path

import pytest

from nadir.config import ENV_NADIR_HOME, load_config, load_prompt, resolve_repo_root
from nadir.errors import NadirError
from nadir.models import (
    DEFAULT_AUDITOR_MODEL,
    DEFAULT_NADIR_PORT,
    DEFAULT_TIMEOUT_SECONDS,
    NadirErrorCode,
)


def test_load_default_repository_config_and_prompt() -> None:
    cfg = load_config()
    assert cfg.server.port == DEFAULT_NADIR_PORT
    assert cfg.auditor.model == DEFAULT_AUDITOR_MODEL
    assert cfg.auditor.timeout_seconds == DEFAULT_TIMEOUT_SECONDS

    prompt = load_prompt()
    assert "Uncommitted" in prompt
    assert "as any" in prompt


def test_nadir_home_env_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "config.toml").write_text(
        '[server]\nport = 62347\n[auditor]\ntimeout_seconds = 1200\n',
        encoding="utf-8",
    )
    (tmp_path / "src" / "PROMPT.md").write_text("Custom prompt v1", encoding="utf-8")

    monkeypatch.setenv(ENV_NADIR_HOME, str(tmp_path))
    assert resolve_repo_root() == tmp_path.resolve()
    assert load_config().auditor.timeout_seconds == 1200
    assert load_prompt() == "Custom prompt v1"

    # Editing PROMPT.md takes effect immediately without reloading config.
    (tmp_path / "src" / "PROMPT.md").write_text("Custom prompt v2", encoding="utf-8")
    assert load_prompt() == "Custom prompt v2"


def test_load_config_rejects_missing_or_invalid_files(tmp_path: Path) -> None:
    with pytest.raises(NadirError) as missing_exc:
        load_config(tmp_path / "missing.toml")
    assert missing_exc.value.code == NadirErrorCode.INVALID_CONFIG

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
    with pytest.raises(NadirError) as missing_exc:
        load_prompt(tmp_path / "PROMPT.md")
    assert missing_exc.value.code == NadirErrorCode.MISSING_PROMPT

    empty_prompt = tmp_path / "EMPTY_PROMPT.md"
    empty_prompt.write_text("   \n\t  ", encoding="utf-8")
    with pytest.raises(NadirError) as empty_exc:
        load_prompt(empty_prompt)
    assert empty_exc.value.code == NadirErrorCode.MISSING_PROMPT
