import re
from dataclasses import dataclass
from typing import Any

from .models import NadirConfig, PermissionAction, PermissionRule

ALLOWED_GIT_READ_SUBCOMMANDS: tuple[str, ...] = (
    "status",
    "diff",
    "log",
    "show",
    "rev-parse",
    "ls-files",
    "merge-base",
    "shortlog",
    "describe",
    "blame",
)

ALLOWED_GIT_BRANCH_FLAGS: tuple[str, ...] = (
    "--show-current",
    "-a",
    "-r",
    "--list",
)

DENIED_GIT_MUTATING_SUBCOMMANDS: tuple[str, ...] = (
    "add",
    "am",
    "apply",
    "bisect",
    "checkout",
    "cherry-pick",
    "clean",
    "clone",
    "commit",
    "config",
    "fetch",
    "filter-branch",
    "format-patch",
    "gc",
    "init",
    "merge",
    "mv",
    "notes",
    "prune",
    "pull",
    "push",
    "rebase",
    "reflog",
    "remote",
    "replace",
    "reset",
    "restore",
    "revert",
    "rm",
    "stash",
    "submodule",
    "switch",
    "tag",
    "worktree",
)

DENIED_GIT_FLAGS: tuple[str, ...] = (
    "-c",
    "-C",
    "--config-env",
    "--exec-path",
    "--git-dir",
    "--work-tree",
    "--output",
    "--ext-diff",
    "--textconv",
)


@dataclass(frozen=True)
class GitCommandPolicy:
    """Structured specification of allowed and denied terminal commands."""

    allowed_read_subcommands: tuple[str, ...] = ALLOWED_GIT_READ_SUBCOMMANDS
    allowed_branch_flags: tuple[str, ...] = ALLOWED_GIT_BRANCH_FLAGS
    denied_mutating_subcommands: tuple[str, ...] = DENIED_GIT_MUTATING_SUBCOMMANDS
    denied_git_flags: tuple[str, ...] = DENIED_GIT_FLAGS

    def allow_command_regexes(self) -> tuple[str, ...]:
        """Return RE2-compatible full-line regex patterns for read-only git commands."""
        read_alts = "|".join(re.escape(cmd) for cmd in self.allowed_read_subcommands)
        branch_alts = "|".join(re.escape(flag) for flag in self.allowed_branch_flags)
        return (
            f"git ({read_alts})( .*)?",
            f"git branch( ({branch_alts}))?",
        )

    def deny_command_regexes(self) -> tuple[str, ...]:
        """Return RE2-compatible full-line regex patterns blocking unsafe commands."""
        mutating_alts = "|".join(
            re.escape(cmd) for cmd in self.denied_mutating_subcommands
        )
        flag_alts = "|".join(re.escape(flag) for flag in self.denied_git_flags)
        return (
            # Hard-deny every command that is not `git` or `git <args>` using pure RE2
            # (avoiding negative lookaheads unsupported by Go's RE2 engine).
            r"(?s:[^g].*|g|gi|g[^i].*|gi[^t].*|git[^ ].*)",
            # Block shell chaining, piping, redirection, subshells, and newlines.
            r"(?s:.*[;&|><`$\r\n].*)",
            # Block mutating git subcommands.
            f"git ({mutating_alts})( .*)?",
            # Block `git branch` mutations (delete, rename, copy, or new branch name).
            r"git branch (-(d|D|m|M|c|C)|[^-]).*",
            # Block git flags that can execute helpers, override config, or write files.
            f"git (.* )?({flag_alts})([ =].*)?",
        )

    def allow_rules(self) -> tuple[PermissionRule, ...]:
        """Build `PermissionRule` entries for `permissions.allow`."""
        return (
            PermissionRule(action=PermissionAction.READ_FILE, target="*"),
            *(
                PermissionRule.regex_command(pattern)
                for pattern in self.allow_command_regexes()
            ),
        )

    def deny_rules(self) -> tuple[PermissionRule, ...]:
        """Build `PermissionRule` entries for `permissions.deny`."""
        return (
            PermissionRule(action=PermissionAction.WRITE_FILE, target="*"),
            PermissionRule(action=PermissionAction.MCP, target="*"),
            PermissionRule(action=PermissionAction.READ_URL, target="*"),
            PermissionRule(action=PermissionAction.EXECUTE_URL, target="*"),
            *(
                PermissionRule.regex_command(pattern)
                for pattern in self.deny_command_regexes()
            ),
        )


def is_command_allowed_by_policy(
    command_line: str,
    policy: GitCommandPolicy | None = None,
) -> bool:
    """Evaluate `command_line` with `Deny > Ask > Allow` precedence."""
    if not command_line:
        return False
    active_policy = policy or GitCommandPolicy()
    for deny_pattern in active_policy.deny_command_regexes():
        if re.fullmatch(deny_pattern, command_line):
            return False
    return any(
        re.fullmatch(allow_pattern, command_line)
        for allow_pattern in active_policy.allow_command_regexes()
    )


def build_session_settings(
    config: NadirConfig,
    policy: GitCommandPolicy | None = None,
) -> dict[str, Any]:
    """Build the session-only `--settings` JSON object passed to `agy`."""
    active_policy = policy or GitCommandPolicy()
    return {
        "agentMode": "",
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "disableSlashCommands": True,
        "enableTerminalSandbox": config.guardrails.enable_terminal_sandbox,
        "permissions": {
            "allow": [rule.render() for rule in active_policy.allow_rules()],
            "deny": [rule.render() for rule in active_policy.deny_rules()],
        },
    }
