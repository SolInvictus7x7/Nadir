import os
import tomllib
from pathlib import Path

from pydantic import ValidationError

from .errors import NadirError
from .models import NadirConfig, NadirErrorCode

ENV_NADIR_HOME = "NADIR_HOME"
ENV_NADIR_RUNTIME_DIR = "NADIR_RUNTIME_DIR"
ENV_NADIR_AUDITOR_ACTIVE = "NADIR_AUDITOR_ACTIVE"

CONFIG_FILENAME = "config.toml"
PROMPT_FILENAME = "PROMPT.md"


def resolve_repo_root() -> Path:
    """Locate the Nadir repository root via `NADIR_HOME` or package location."""
    override = os.environ.get(ENV_NADIR_HOME)
    if override and override.strip():
        return Path(override).expanduser().resolve()
    return Path(__file__).resolve().parents[1]


def resolve_src_dir(repo_root: Path | None = None) -> Path:
    """Locate the `src/` directory containing `PROMPT.md`."""
    if repo_root is not None:
        return repo_root / "src"
    if os.environ.get(ENV_NADIR_HOME):
        return resolve_repo_root() / "src"
    return Path(__file__).resolve().parent


def load_config(config_path: Path | None = None) -> NadirConfig:
    """Load and validate `config.toml` into a `NadirConfig` instance."""
    resolved = (config_path or (resolve_repo_root() / CONFIG_FILENAME)).resolve()
    if not resolved.is_file():
        raise NadirError(
            NadirErrorCode.INVALID_CONFIG,
            f"Configuration file not found at '{resolved}'.",
        )
    try:
        raw_text = resolved.read_text(encoding="utf-8")
        parsed = tomllib.loads(raw_text)
        return NadirConfig.model_validate(parsed)
    except tomllib.TOMLDecodeError as err:
        raise NadirError(
            NadirErrorCode.INVALID_CONFIG,
            f"Invalid TOML syntax in '{resolved}': {err}",
        ) from err
    except ValidationError as err:
        raise NadirError(
            NadirErrorCode.INVALID_CONFIG,
            f"Invalid configuration values in '{resolved}': {err}",
        ) from err
    except OSError as err:
        raise NadirError(
            NadirErrorCode.INVALID_CONFIG,
            f"Could not read configuration file '{resolved}': {err}",
        ) from err


def load_prompt(prompt_path: Path | None = None) -> str:
    """Read `src/PROMPT.md` fresh from disk and ensure it is non-empty."""
    resolved = (prompt_path or (resolve_src_dir() / PROMPT_FILENAME)).resolve()
    if not resolved.is_file():
        raise NadirError(
            NadirErrorCode.MISSING_PROMPT,
            f"Auditor prompt file not found at '{resolved}'.",
        )
    try:
        content = resolved.read_text(encoding="utf-8").strip()
    except OSError as err:
        raise NadirError(
            NadirErrorCode.MISSING_PROMPT,
            f"Could not read auditor prompt file '{resolved}': {err}",
        ) from err

    if not content:
        raise NadirError(
            NadirErrorCode.MISSING_PROMPT,
            f"Auditor prompt file '{resolved}' is empty.",
        )
    return content
