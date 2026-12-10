"""Unit tests for Git discovery, worktrees, nested repos, and dirty-tree states."""

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from nadir.errors import NadirError
from nadir.git_inspector import (
    compute_tree_fingerprint,
    discover_git_root,
    inspect_repository,
)
from nadir.models import GitDiscoveryConfig, NadirConfig, NadirErrorCode


def test_discover_direct_subdir_and_worktree(
    tmp_path: Path,
    make_git_repo: Callable[..., Path],
) -> None:
    repo = make_git_repo("primary")
    sub = repo / "pkg" / "sub"
    sub.mkdir(parents=True)

    cfg = GitDiscoveryConfig()
    assert discover_git_root(repo, cfg) == repo
    assert discover_git_root(sub, cfg) == repo

    worktree_dir = tmp_path / "wt_branch"
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "worktree",
            "add",
            "-q",
            "-b",
            "wt-test",
            str(worktree_dir),
        ],
        check=True,
    )
    assert (worktree_dir / ".git").is_file()
    assert discover_git_root(worktree_dir, cfg) == worktree_dir.resolve()


def test_discover_nested_single_vs_ambiguous_vs_none(
    tmp_path: Path,
    make_git_repo: Callable[..., Path],
) -> None:
    cfg = GitDiscoveryConfig(max_nested_depth=1)

    empty_ws = tmp_path / "empty_ws"
    empty_ws.mkdir()
    with pytest.raises(NadirError) as no_repo_exc:
        discover_git_root(empty_ws, cfg)
    assert no_repo_exc.value.code == NadirErrorCode.NO_GIT_REPO

    with pytest.raises(NadirError) as bad_path_exc:
        discover_git_root(tmp_path / "does_not_exist", cfg)
    assert bad_path_exc.value.code == NadirErrorCode.INVALID_TARGET_PATH

    single_ws = tmp_path / "single_ws"
    nested_one = make_git_repo("single_ws/app")
    assert discover_git_root(single_ws, cfg) == nested_one

    multi_ws = tmp_path / "multi_ws"
    make_git_repo("multi_ws/frontend")
    make_git_repo("multi_ws/backend")
    with pytest.raises(NadirError) as ambig_exc:
        discover_git_root(multi_ws, cfg)
    assert ambig_exc.value.code == NadirErrorCode.AMBIGUOUS_GIT_REPO
    assert "backend" in ambig_exc.value.message
    assert "frontend" in ambig_exc.value.message


def test_inspect_clean_working_tree_raises_error(
    make_git_repo: Callable[..., Path],
) -> None:
    repo = make_git_repo("clean_repo")
    with pytest.raises(NadirError) as exc:
        inspect_repository(repo, NadirConfig())
    assert exc.value.code == NadirErrorCode.CLEAN_WORKING_TREE


def test_inspect_detects_all_uncommitted_states(
    make_git_repo: Callable[..., Path],
) -> None:
    cfg = NadirConfig()

    # 1. Tracked file edited in working tree (unstaged)
    repo_modified = make_git_repo("modified")
    (repo_modified / "README.md").write_text("# Updated\n", encoding="utf-8")
    ctx_mod = inspect_repository(repo_modified, cfg)
    assert ctx_mod.has_head is True
    assert "README.md" in ctx_mod.status_short
    assert "README.md" in ctx_mod.diff_stat

    # 2. Tracked file staged with `git add`
    repo_staged = make_git_repo("staged")
    (repo_staged / "README.md").write_text("# Staged\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_staged), "add", "README.md"], check=True)
    ctx_staged = inspect_repository(repo_staged, cfg)
    assert "README.md" in ctx_staged.staged_diff_stat

    # 3. Tracked file deleted
    repo_deleted = make_git_repo("deleted")
    (repo_deleted / "README.md").unlink()
    ctx_del = inspect_repository(repo_deleted, cfg)
    assert "README.md" in ctx_del.status_short

    # 4. Brand-new untracked file inside a newly created subfolder
    repo_untracked = make_git_repo("untracked")
    nested_dir = repo_untracked / "src" / "feature"
    nested_dir.mkdir(parents=True)
    (nested_dir / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    ctx_untracked = inspect_repository(repo_untracked, cfg)
    assert "src/feature/module.py" in ctx_untracked.untracked_files

    # 5. Brand-new zero-commit repository (unborn HEAD) — untracked and staged
    repo_unborn = make_git_repo("unborn", with_initial_commit=False)
    (repo_unborn / "first.py").write_text("x = 1\n", encoding="utf-8")
    ctx_unborn = inspect_repository(repo_unborn, cfg)
    assert ctx_unborn.has_head is False
    assert "first.py" in ctx_unborn.untracked_files

    subprocess.run(["git", "-C", str(repo_unborn), "add", "first.py"], check=True)
    ctx_unborn_staged = inspect_repository(repo_unborn, cfg)
    assert ctx_unborn_staged.has_head is False
    assert "first.py" in ctx_unborn_staged.staged_diff_stat


def test_tree_fingerprint_detects_tracked_and_untracked_mutations(
    make_git_repo: Callable[..., Path],
) -> None:
    repo = make_git_repo("fp_repo")
    new_file = repo / "extra.py"
    new_file.write_text("a = 1\n", encoding="utf-8")
    fp1 = compute_tree_fingerprint(repo)

    new_file.write_text("a = 2\n", encoding="utf-8")
    fp2 = compute_tree_fingerprint(repo)
    assert fp1 != fp2

    (repo / "README.md").write_text("# Mutated\n", encoding="utf-8")
    fp3 = compute_tree_fingerprint(repo)
    assert fp2 != fp3
