import importlib.resources
import os
import tomllib
from pathlib import Path

from pydantic import ValidationError

from .errors import NadirError
from .models import NadirConfig, NadirErrorCode

ENV_NADIR_HOME = "NADIR_HOME"
ENV_NADIR_RUNTIME_DIR = "NADIR_RUNTIME_DIR"
ENV_NADIR_AUDITOR_ACTIVE = "NADIR_AUDITOR_ACTIVE"

DEFAULT_HOME_DIRNAME = ".nadir"
CONFIG_FILENAME = "config.toml"
PROMPT_FILENAME = "PROMPT.md"
PACKAGE_NAME = "nadir"

DEFAULT_HOME_FILES: tuple[tuple[str, NadirErrorCode], ...] = (
    (CONFIG_FILENAME, NadirErrorCode.INVALID_CONFIG),
    (PROMPT_FILENAME, NadirErrorCode.MISSING_PROMPT),
)


def resolve_nadir_home() -> Path:
    """Locate the user Nadir home directory via `NADIR_HOME` or `~/.nadir`."""
    override = os.environ.get(ENV_NADIR_HOME)
    if override and override.strip():
        return Path(override).expanduser().resolve()
    return (Path.home() / DEFAULT_HOME_DIRNAME).resolve()


def _read_bundled_default(filename: str) -> str:
    """Read a packaged default file bundled inside the `nadir` package."""
    return (
        importlib.resources.files(PACKAGE_NAME)
        .joinpath(filename)
        .read_text(encoding="utf-8")
    )


def _ensure_home_file(
    home: Path,
    filename: str,
    error_code: NadirErrorCode,
) -> Path:
    """Seed `filename` inside `home` from package defaults if missing."""
    target = home / filename
    if target.is_file():
        return target
    try:
        home.mkdir(parents=True, exist_ok=True)
        with target.open("x", encoding="utf-8") as handle:
            handle.write(_read_bundled_default(filename))
    except FileExistsError:
        pass
    except OSError as err:
        raise NadirError(
            error_code,
            f"Could not initialize default '{filename}' at '{target}': {err}",
        ) from err
    return target


def ensure_nadir_home() -> Path:
    """Ensure the user Nadir home directory and its default files exist."""
    home = resolve_nadir_home()
    for filename, error_code in DEFAULT_HOME_FILES:
        _ensure_home_file(home, filename, error_code)
    return home


def load_config(config_path: Path | None = None) -> NadirConfig:
    """Load and validate `config.toml` into a `NadirConfig` instance."""
    resolved = (
        config_path.resolve()
        if config_path is not None
        else (ensure_nadir_home() / CONFIG_FILENAME)
    )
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
    """Read `PROMPT.md` fresh from disk and ensure it is non-empty."""
    resolved = (
        prompt_path.resolve()
        if prompt_path is not None
        else _ensure_home_file(
            resolve_nadir_home(),
            PROMPT_FILENAME,
            NadirErrorCode.MISSING_PROMPT,
        )
    )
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
