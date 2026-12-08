import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

from .agy_runner import run_agy_audit
from .config import load_prompt
from .errors import NadirError
from .git_inspector import compute_tree_fingerprint, inspect_repository
from .locking import ALREADY_RUNNING_MESSAGE, AuditLock
from .models import (
    AuditResult,
    AuditSource,
    AuditVerdict,
    NadirConfig,
    NadirErrorCode,
    TokenUsage,
)
from .prompt_builder import build_audit_prompt

type AuditorRunner = Callable[
    [str, Path, NadirConfig],
    Awaitable[tuple[AuditVerdict, float | None, TokenUsage | None]],
]


class AuditService:
    def __init__(
        self,
        config: NadirConfig,
        runtime_dir: Path | None = None,
        prompt_path: Path | None = None,
        runner: AuditorRunner = run_agy_audit,
    ) -> None:
        self._config = config
        self._runtime_dir = runtime_dir
        self._prompt_path = prompt_path
        self._runner = runner
        self._in_process_lock = asyncio.Lock()

    @property
    def is_busy(self) -> bool:
        """Return `True` while an audit is actively executing in this process."""
        return self._in_process_lock.locked()

    async def run_audit(
        self,
        target_path: Path,
        comments: str | None = None,
        source: AuditSource = AuditSource.SERVER,
    ) -> AuditResult:
        """Execute the full pre-flight and auditor pipeline against `target_path`."""
        if self._in_process_lock.locked():
            raise NadirError(
                NadirErrorCode.AUDIT_ALREADY_RUNNING,
                ALREADY_RUNNING_MESSAGE,
            )

        async with self._in_process_lock:
            with AuditLock(
                target_path=target_path,
                source=source,
                runtime_dir=self._runtime_dir,
            ):
                git_context = await asyncio.to_thread(
                    inspect_repository,
                    target_path,
                    self._config,
                )
                prompt_markdown = await asyncio.to_thread(
                    load_prompt,
                    self._prompt_path,
                )
                composed_prompt = build_audit_prompt(
                    prompt_markdown=prompt_markdown,
                    git_context=git_context,
                    comments=comments,
                )
                verdict, duration, usage = await self._runner(
                    composed_prompt,
                    git_context.git_root,
                    self._config,
                )

                tree_warning: str | None = None
                if self._config.guardrails.verify_no_repo_changes_after_audit:
                    after_fp = await asyncio.to_thread(
                        compute_tree_fingerprint,
                        git_context.git_root,
                    )
                    if after_fp != git_context.fingerprint:
                        tree_warning = (
                            "Repository working tree changed while the audit was "
                            "running. Verify `git status` before continuing."
                        )

                return AuditResult(
                    verdict=verdict.verdict,
                    feedback=verdict.feedback,
                    git_root=git_context.git_root,
                    duration_seconds=duration,
                    usage=usage,
                    tree_mutated_warning=tree_warning,
                )
