import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest

from nadir.errors import NadirError
from nadir.models import (
    AuditResult,
    AuditSource,
    AuditVerdict,
    AuditVerdictKind,
    GuardrailsConfig,
    NadirConfig,
    NadirErrorCode,
    TokenUsage,
)
from nadir.service import AuditService


def test_service_rejects_concurrent_in_process_audit(
    tmp_path: Path,
    make_git_repo: Callable[..., Path],
) -> None:
    repo = make_git_repo("concurrent_repo")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")

    async def _run_concurrent() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_runner(
            _prompt: str,
            _git_root: Path,
            _cfg: NadirConfig,
        ) -> tuple[AuditVerdict, float | None, TokenUsage | None]:
            entered.set()
            await release.wait()
            return (
                AuditVerdict(verdict=AuditVerdictKind.APPROVED, feedback=""),
                0.5,
                None,
            )

        service = AuditService(
            config=NadirConfig(),
            runtime_dir=tmp_path / "rt",
            runner=slow_runner,
        )
        first_task = asyncio.create_task(
            service.run_audit(repo, source=AuditSource.SERVER)
        )
        await entered.wait()
        assert service.is_busy is True

        with pytest.raises(NadirError) as exc:
            await service.run_audit(repo, source=AuditSource.SERVER)
        assert exc.value.code == NadirErrorCode.AUDIT_ALREADY_RUNNING

        release.set()
        first_result = await first_task
        assert first_result.verdict == AuditVerdictKind.APPROVED
        assert service.is_busy is False

    asyncio.run(_run_concurrent())


def test_service_detects_working_tree_mutation_when_enabled(
    tmp_path: Path,
    make_git_repo: Callable[..., Path],
) -> None:
    repo = make_git_repo("mutated_repo")
    target_file = repo / "app.py"
    target_file.write_text("value = 1\n", encoding="utf-8")

    async def mutating_runner(
        _prompt: str,
        _git_root: Path,
        _cfg: NadirConfig,
    ) -> tuple[AuditVerdict, float | None, TokenUsage | None]:
        target_file.write_text("value = 2\n", encoding="utf-8")
        return (
            AuditVerdict(verdict=AuditVerdictKind.APPROVED, feedback=""),
            0.2,
            None,
        )

    checked_cfg = NadirConfig(
        guardrails=GuardrailsConfig(verify_no_repo_changes_after_audit=True)
    )
    service_checked = AuditService(
        config=checked_cfg,
        runtime_dir=tmp_path / "rt_checked",
        runner=mutating_runner,
    )
    checked_result = asyncio.run(
        service_checked.run_audit(repo, source=AuditSource.CLI)
    )
    assert checked_result.tree_mutated_warning is not None
    formatted = checked_result.format_response()
    assert formatted.startswith("APPROVED\n\n[Warning: ")

    unchecked_cfg = NadirConfig(
        guardrails=GuardrailsConfig(verify_no_repo_changes_after_audit=False)
    )
    service_unchecked = AuditService(
        config=unchecked_cfg,
        runtime_dir=tmp_path / "rt_unchecked",
        runner=mutating_runner,
    )
    unchecked_result = asyncio.run(
        service_unchecked.run_audit(repo, source=AuditSource.CLI)
    )
    assert unchecked_result.tree_mutated_warning is None


def test_audit_result_format_response_includes_warning_when_rejected(
    tmp_path: Path,
) -> None:
    result = AuditResult(
        verdict=AuditVerdictKind.REJECTED,
        feedback="Fix unused import.",
        git_root=tmp_path,
        tree_mutated_warning="Tree changed.",
    )
    assert result.format_response() == (
        "REJECTED\n\nFix unused import.\n\n[Warning: Tree changed.]"
    )
