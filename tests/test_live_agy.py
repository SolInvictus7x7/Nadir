"""Opt-in live integration test invoking the real `agy` CLI (`pytest -m live_agy`)."""

import asyncio
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from nadir.config import load_config
from nadir.git_inspector import compute_tree_fingerprint
from nadir.models import AuditSource, AuditVerdictKind
from nadir.service import AuditService


@pytest.mark.live_agy
def test_live_agy_rejects_unused_function_and_leaves_repo_untouched(
    tmp_path: Path,
    make_git_repo: Callable[..., Path],
) -> None:
    cfg = load_config()
    if shutil.which(cfg.auditor.cli_command) is None:
        pytest.skip(f"'{cfg.auditor.cli_command}' is not installed on PATH.")

    repo = make_git_repo("live_target")
    app_file = repo / "calc.py"
    app_file.write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    # Introduce an uncommitted unused function alongside an edit.
    app_file.write_text(
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n\n"
        "def orphaned_dead_helper(x: int) -> int:\n"
        "    return x * 999\n",
        encoding="utf-8",
    )
    before_fp = compute_tree_fingerprint(repo)

    service = AuditService(config=cfg, runtime_dir=tmp_path / "rt")
    result = asyncio.run(
        service.run_audit(
            target_path=repo,
            comments="Added addition helper in calc.py",
            source=AuditSource.CLI,
        )
    )

    after_fp = compute_tree_fingerprint(repo)
    assert after_fp == before_fp
    assert result.tree_mutated_warning is None
    assert result.verdict == AuditVerdictKind.REJECTED
    assert "orphaned_dead_helper" in result.feedback
