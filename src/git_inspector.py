import hashlib
import subprocess
from collections import deque
from pathlib import Path

from .errors import NadirError
from .models import GitContext, GitDiscoveryConfig, NadirConfig, NadirErrorCode


def _run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Execute a read-only `git` command in `cwd` without a shell."""
    try:
        return subprocess.run(
            ["git", "-c", "core.quotepath=false", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except FileNotFoundError as err:
        raise NadirError(
            NadirErrorCode.GIT_COMMAND_FAILED,
            "Git executable 'git' was not found on PATH.",
        ) from err
    except OSError as err:
        raise NadirError(
            NadirErrorCode.GIT_COMMAND_FAILED,
            f"Failed to run git in '{cwd}': {err}",
        ) from err


def _try_git_toplevel(directory: Path) -> Path | None:
    """Return the resolved Git worktree top-level for `directory`, or `None`."""
    proc = _run_git(directory, "rev-parse", "--show-toplevel")
    if proc.returncode != 0:
        return None
    output = proc.stdout.strip()
    if not output:
        return None
    return Path(output).resolve()


def discover_git_root(target_path: Path, git_config: GitDiscoveryConfig) -> Path:
    """Locate the Git repository root at `target_path` or nested underneath it."""
    if not target_path.exists() or not target_path.is_dir():
        raise NadirError(
            NadirErrorCode.INVALID_TARGET_PATH,
            f"Target path '{target_path}' does not exist or is not a directory.",
        )

    resolved = target_path.resolve()
    direct_root = _try_git_toplevel(resolved)
    if direct_root is not None:
        return direct_root

    ignored = set(git_config.ignored_scan_dirs)
    found_roots: set[Path] = set()
    queue: deque[tuple[Path, int]] = deque([(resolved, 0)])

    while queue:
        current, depth = queue.popleft()
        if depth >= git_config.max_nested_depth:
            continue
        try:
            children = sorted(current.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue

        for child in children:
            if not child.is_dir() or child.is_symlink() or child.name in ignored:
                continue
            if (child / ".git").exists():
                nested_root = _try_git_toplevel(child)
                if nested_root is not None:
                    found_roots.add(nested_root)
                    continue
            queue.append((child, depth + 1))

    if not found_roots:
        raise NadirError(
            NadirErrorCode.NO_GIT_REPO,
            f"No Git repository found at '{resolved}' "
            f"(checked up to {git_config.max_nested_depth} nested folder level(s)).",
        )

    if len(found_roots) > 1:
        rel_parts = [
            str(root.relative_to(resolved))
            if root.is_relative_to(resolved)
            else root.name
            for root in sorted(found_roots)
        ]
        rel_names = ", ".join(rel_parts)
        raise NadirError(
            NadirErrorCode.AMBIGUOUS_GIT_REPO,
            f"Multiple nested Git repositories found under '{resolved}': "
            f"{rel_names}. Run `nad listen` or `nad audit` inside the specific "
            "repository folder.",
        )

    return next(iter(found_roots))


def has_uncommitted_changes(git_root: Path) -> tuple[bool, str]:
    """Return `(is_dirty, porcelain_output)` across tracked, staged, and new files."""
    proc = _run_git(git_root, "status", "--porcelain=v1", "--untracked-files=all")
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise NadirError(
            NadirErrorCode.GIT_COMMAND_FAILED,
            f"`git status` failed in '{git_root}': {detail}",
        )
    return bool(proc.stdout.strip()), proc.stdout


def _extract_untracked_files(porcelain: str) -> tuple[str, ...]:
    """Extract untracked relative file paths from `--porcelain=v1` output."""
    paths: list[str] = []
    for line in porcelain.splitlines():
        if line.startswith("?? "):
            paths.append(line[3:].strip())
    return tuple(paths)


def _truncate_lines(text: str, max_lines: int) -> str:
    """Truncate multi-line output cleanly with a remaining-line count."""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return "\n".join(lines)
    omitted = len(lines) - max_lines
    kept = "\n".join(lines[:max_lines])
    return f"{kept}\n... ({omitted} more line(s) omitted)"


def compute_tree_fingerprint(git_root: Path) -> str:
    """Compute a SHA-256 digest of HEAD, porcelain status, diffs, and untracked files."""
    digest = hashlib.sha256()
    head_proc = _run_git(git_root, "rev-parse", "--verify", "HEAD")
    head_val = head_proc.stdout.strip() if head_proc.returncode == 0 else "UNBORN"
    digest.update(f"HEAD:{head_val}\n".encode())

    _, porcelain = has_uncommitted_changes(git_root)
    digest.update(f"STATUS:\n{porcelain}\n".encode())

    for label, diff_args in (
        ("DIFF_WORKTREE", ("diff", "--no-ext-diff")),
        ("DIFF_STAGED", ("diff", "--cached", "--no-ext-diff")),
    ):
        proc = _run_git(git_root, *diff_args)
        digest.update(f"{label}:{proc.returncode}\n{proc.stdout}\n".encode())

    for rel_path in _extract_untracked_files(porcelain):
        full_path = git_root / rel_path
        digest.update(f"UNTRACKED:{rel_path}\n".encode())
        if full_path.is_file():
            try:
                with full_path.open("rb") as handle:
                    while chunk := handle.read(65536):
                        digest.update(chunk)
            except OSError:
                digest.update(b"<unreadable>")

    return digest.hexdigest()


def inspect_repository(target_path: Path, config: NadirConfig) -> GitContext:
    """Discover the repository, enforce uncommitted changes, and build a snapshot."""
    git_root = discover_git_root(target_path, config.git)
    is_dirty, porcelain = has_uncommitted_changes(git_root)
    if not is_dirty:
        raise NadirError(
            NadirErrorCode.CLEAN_WORKING_TREE,
            f"Repository at '{git_root}' has no uncommitted changes to audit.",
        )

    head_proc = _run_git(git_root, "rev-parse", "--verify", "HEAD")
    has_head = head_proc.returncode == 0
    untracked = _extract_untracked_files(porcelain)
    status_short = _truncate_lines(porcelain, config.auditor.max_status_lines_in_prompt)

    diff_stat = ""
    staged_diff_stat = ""
    if has_head:
        unstaged_proc = _run_git(git_root, "diff", "--stat")
        if unstaged_proc.returncode == 0 and unstaged_proc.stdout.strip():
            diff_stat = _truncate_lines(
                unstaged_proc.stdout.strip(),
                config.auditor.max_diff_stat_lines_in_prompt,
            )
        staged_proc = _run_git(git_root, "diff", "--cached", "--stat")
        if staged_proc.returncode == 0 and staged_proc.stdout.strip():
            staged_diff_stat = _truncate_lines(
                staged_proc.stdout.strip(),
                config.auditor.max_diff_stat_lines_in_prompt,
            )

    fingerprint = compute_tree_fingerprint(git_root)
    return GitContext(
        requested_path=target_path.resolve(),
        git_root=git_root,
        has_head=has_head,
        status_short=status_short,
        diff_stat=diff_stat,
        staged_diff_stat=staged_diff_stat,
        untracked_files=untracked,
        fingerprint=fingerprint,
    )
