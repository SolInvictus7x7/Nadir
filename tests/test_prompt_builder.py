"""Unit tests for auditor prompt assembly in `nadir.prompt_builder`."""

from pathlib import Path

from nadir.models import GitContext
from nadir.prompt_builder import build_audit_prompt


def _sample_context(*, has_head: bool = True) -> GitContext:
    return GitContext(
        requested_path=Path("/repo"),
        git_root=Path("/repo"),
        has_head=has_head,
        status_short=" M app.py\n?? helper.py",
        diff_stat=" app.py | 4 ++--",
        staged_diff_stat=" staged.py | 2 +-",
        untracked_files=("helper.py",),
        fingerprint="abc123",
    )


def test_prompt_includes_identity_header_snapshot_and_comments() -> None:
    prompt = build_audit_prompt(
        prompt_markdown="## Step 1\nCheck code quality.",
        git_context=_sample_context(has_head=True),
        comments="Extracted validation helper",
    )
    assert "You are Nadir, a read-only code-quality auditor." in prompt
    assert "never call Nadir" in prompt
    assert "## Step 1\nCheck code quality." in prompt
    assert "existing `HEAD` commit" in prompt
    assert "app.py | 4 ++--" in prompt
    assert "staged.py | 2 +-" in prompt
    assert "- helper.py" in prompt
    assert "<main_agent_summary>\nExtracted validation helper\n</main_agent_summary>" in (
        prompt
    )


def test_prompt_omits_summary_when_comments_blank_and_flags_unborn_head() -> None:
    prompt = build_audit_prompt(
        prompt_markdown="Audit criteria.",
        git_context=_sample_context(has_head=False),
        comments="   ",
    )
    assert "<main_agent_summary>" not in prompt
    assert "zero commits yet (no `HEAD`)" in prompt
