"""Unit tests for `--settings` guardrails and RE2 command permission matching."""

import pytest

from nadir.guardrails import build_session_settings, is_command_allowed_by_policy
from nadir.models import NadirConfig


def test_session_settings_enforces_core_restrictions() -> None:
    settings = build_session_settings(NadirConfig())
    assert settings["agentMode"] == ""
    assert settings["toolPermission"] == "request-review"
    assert settings["allowNonWorkspaceAccess"] is False
    assert settings["disableSlashCommands"] is True

    deny_rules = settings["permissions"]["deny"]
    assert "write_file(*)" in deny_rules
    assert "mcp(*)" in deny_rules
    assert "read_url(*)" in deny_rules
    assert "execute_url(*)" in deny_rules
    assert "read_file(*)" in settings["permissions"]["allow"]


@pytest.mark.parametrize(
    "safe_command",
    [
        "git status",
        "git status --short",
        "git status --porcelain=v1 --untracked-files=all",
        "git diff",
        "git diff --stat",
        "git diff --cached -- src/models.py",
        "git log -n 5 --oneline",
        "git show HEAD:README.md",
        "git rev-parse --show-toplevel",
        "git ls-files",
        "git merge-base HEAD main",
        "git blame src/cli.py",
        "git branch",
        "git branch --show-current",
        "git branch -a",
    ],
)
def test_policy_allows_read_only_git_commands(safe_command: str) -> None:
    assert is_command_allowed_by_policy(safe_command) is True


@pytest.mark.parametrize(
    "unsafe_command",
    [
        "",
        "echo hello",
        "python -c \"import os\"",
        "powershell -Command Get-ChildItem",
        "rm -rf .",
        "gitk",
        "git add .",
        "git commit -m \"sneaky\"",
        "git push origin main",
        "git reset --hard",
        "git checkout -b new-branch",
        "git switch main",
        "git restore README.md",
        "git clean -fd",
        "git stash",
        "git tag v1.0",
        "git config user.name hacker",
        "git branch -D main",
        "git branch -m old new",
        "git branch created-branch",
        "git -c core.pager=sh log",
        "git -C /tmp/other status",
        "git log -c core.pager=sh",
        "git diff --output=leaked.patch",
        "git diff --ext-diff",
        "git --git-dir=/tmp/other status",
        "git --work-tree=/tmp/other status",
        "git status; rm -rf /",
        "git status && echo pwned",
        "git status || echo pwned",
        "git log | cat",
        "git diff > out.txt",
        "git status < in.txt",
        "git log `whoami`",
        "git log $(whoami)",
        "git status\necho second_line",
    ],
)
def test_policy_denies_mutating_injected_and_non_git_commands(
    unsafe_command: str,
) -> None:
    assert is_command_allowed_by_policy(unsafe_command) is False
