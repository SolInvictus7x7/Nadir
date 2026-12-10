"""Shared Pytest fixtures creating real temporary Git repositories."""

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from nadir.config import ENV_NADIR_HOME


def init_git_repo(repo_dir: Path, *, with_initial_commit: bool = True) -> Path:
    """Initialize a real Git repository in `repo_dir` with local test identity."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo_dir), "init", "-q"], check=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Nadir Test"],
        check=True,
    )
    if with_initial_commit:
        readme = repo_dir / "README.md"
        readme.write_text("# Sample Project\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo_dir), "add", "README.md"], check=True)
        subprocess.run(
            ["git", "-C", str(repo_dir), "commit", "-q", "-m", "initial commit"],
            check=True,
        )
    return repo_dir.resolve()


@pytest.fixture(autouse=True)
def isolate_nadir_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Keep tests isolated from the real user `~/.nadir` directory."""
    home = tmp_path / ".nadir"
    monkeypatch.setenv(ENV_NADIR_HOME, str(home))
    return home


@pytest.fixture
def make_git_repo(tmp_path: Path) -> Callable[..., Path]:
    """Return a factory creating isolated Git repositories under `tmp_path`."""
    counter = 0

    def _factory(
        name: str | None = None,
        *,
        with_initial_commit: bool = True,
    ) -> Path:
        nonlocal counter
        counter += 1
        folder = tmp_path / (name or f"repo_{counter}")
        return init_git_repo(folder, with_initial_commit=with_initial_commit)

    return _factory
