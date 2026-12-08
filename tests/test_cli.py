"""CLI contract tests for `nad` (`serve`, `listen`, `status`, `audit`)."""

import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn

from nadir.cli import MISSING_AUDIT_PATH_MESSAGE, main
from nadir.config import (
    CONFIG_FILENAME,
    ENV_NADIR_HOME,
    ENV_NADIR_RUNTIME_DIR,
    PROMPT_FILENAME,
)
from nadir.locking import AuditLock, remove_control_token, write_control_token
from nadir.models import (
    AuditResult,
    AuditSource,
    AuditVerdictKind,
    ExitCode,
    NadirConfig,
    ServerConfig,
)
from nadir.server import build_starlette_app, create_nadir_server


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _setup_temp_nadir_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    port: int,
) -> tuple[Path, Path, NadirConfig]:
    home = tmp_path / "nadir_home"
    home.mkdir(parents=True)
    (home / CONFIG_FILENAME).write_text(
        f"[server]\nport = {port}\n",
        encoding="utf-8",
    )
    (home / PROMPT_FILENAME).write_text("Audit instructions.", encoding="utf-8")

    runtime_dir = tmp_path / "runtime"
    monkeypatch.setenv(ENV_NADIR_HOME, str(home))
    monkeypatch.setenv(ENV_NADIR_RUNTIME_DIR, str(runtime_dir))
    return home.resolve(), runtime_dir, NadirConfig(server=ServerConfig(port=port))


@contextmanager
def _running_background_server(
    cfg: NadirConfig,
    runtime_dir: Path,
) -> Iterator[None]:
    token = write_control_token(cfg.server.port, runtime_dir=runtime_dir)
    mcp, _, _ = create_nadir_server(
        config=cfg,
        control_token=token,
        runtime_dir=runtime_dir,
    )
    app = build_starlette_app(mcp, cfg)
    uv_cfg = uvicorn.Config(
        app,
        host=cfg.server.host,
        port=cfg.server.port,
        log_level="error",
    )
    server = uvicorn.Server(uv_cfg)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5.0
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started is True
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        remove_control_token(cfg.server.port, runtime_dir=runtime_dir)


def test_nad_audit_without_path_prints_path_expected(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(["audit"])
    captured = capsys.readouterr()
    assert code == int(ExitCode.ERROR)
    assert captured.err.strip() == MISSING_AUDIT_PATH_MESSAGE


def test_nad_audit_exit_codes_for_approved_rejected_and_error(
    tmp_path: Path,
    make_git_repo: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = make_git_repo("cli_repo")

    # Clean working tree -> ExitCode.ERROR (1) without spawning an auditor.
    err_code = main(["audit", str(repo)])
    err_out = capsys.readouterr()
    assert err_code == int(ExitCode.ERROR)
    assert "CLEAN_WORKING_TREE" in err_out.err

    # Mock `AuditService.run_audit` to verify CLI exit-code mapping and `here`.
    async def fake_approved(
        self: object,
        target_path: Path,
        **_: object,
    ) -> AuditResult:
        return AuditResult(
            verdict=AuditVerdictKind.APPROVED,
            feedback="",
            git_root=target_path.resolve(),
        )

    monkeypatch.setattr("nadir.cli.AuditService.run_audit", fake_approved)
    monkeypatch.chdir(repo)
    ok_code = main(["audit", "here"])
    ok_out = capsys.readouterr()
    assert ok_code == int(ExitCode.OK)
    assert ok_out.out.strip() == "APPROVED"

    async def fake_rejected(
        self: object,
        target_path: Path,
        **_: object,
    ) -> AuditResult:
        return AuditResult(
            verdict=AuditVerdictKind.REJECTED,
            feedback="Duplicate parser helper found.",
            git_root=target_path.resolve(),
        )

    monkeypatch.setattr("nadir.cli.AuditService.run_audit", fake_rejected)
    rej_code = main(["audit", str(tmp_path), "--comments", "test"])
    rej_out = capsys.readouterr()
    assert rej_code == int(ExitCode.REJECTED)
    assert "REJECTED\n\nDuplicate parser helper found." in rej_out.out


def test_nad_status_and_listen_against_live_local_server(
    tmp_path: Path,
    make_git_repo: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    port = _find_free_port()
    home, runtime_dir, cfg = _setup_temp_nadir_home(tmp_path, monkeypatch, port)
    repo = make_git_repo("listen_repo")

    # Offline -> status exits 1
    offline_code = main(["status"])
    offline_out = capsys.readouterr()
    assert offline_code == int(ExitCode.ERROR)
    assert "SERVER_UNREACHABLE" in offline_out.err

    with _running_background_server(cfg, runtime_dir):
        status_before = main(["status"])
        before_out = capsys.readouterr()
        assert status_before == int(ExitCode.OK)
        assert "None" in before_out.out
        assert str(home) in before_out.out

        monkeypatch.chdir(repo)
        listen_code = main(["listen"])
        listen_out = capsys.readouterr()
        assert listen_code == int(ExitCode.OK)
        assert str(repo) in listen_out.out

        status_after = main(["status"])
        after_out = capsys.readouterr()
        assert status_after == int(ExitCode.OK)
        assert str(repo) in after_out.out

        # Non-git directory -> HTTP 400 propagated as NO_GIT_REPO
        plain_dir = tmp_path / "plain_folder"
        plain_dir.mkdir()
        monkeypatch.chdir(plain_dir)
        no_git_code = main(["listen"])
        no_git_err = capsys.readouterr().err
        assert no_git_code == int(ExitCode.ERROR)
        assert "NO_GIT_REPO" in no_git_err

        # Active audit lock -> HTTP 409 propagated as AUDIT_IN_PROGRESS_CONFLICT
        monkeypatch.chdir(repo)
        with AuditLock(repo, AuditSource.CLI, runtime_dir=runtime_dir):
            busy_code = main(["listen"])
        busy_err = capsys.readouterr().err
        assert busy_code == int(ExitCode.ERROR)
        assert "AUDIT_IN_PROGRESS_CONFLICT" in busy_err
