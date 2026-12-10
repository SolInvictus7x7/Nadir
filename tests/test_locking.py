"""Unit tests for cross-process `AuditLock` and control-token persistence."""

import subprocess
import sys
from pathlib import Path

import pytest

from nadir.errors import NadirError
from nadir.locking import (
    AuditLock,
    is_audit_lock_held,
    read_control_token,
    remove_control_token,
    write_control_token,
)
from nadir.models import AuditSource, NadirErrorCode


def test_cross_process_audit_lock_blocks_and_releases(tmp_path: Path) -> None:
    runtime_dir = tmp_path / "runtime"
    assert is_audit_lock_held(runtime_dir) is False

    child_code = (
        "import pathlib, sys\n"
        "from nadir.locking import AuditLock\n"
        "from nadir.models import AuditSource\n"
        "rt = pathlib.Path(sys.argv[1])\n"
        "with AuditLock(rt, AuditSource.CLI, runtime_dir=rt):\n"
        "    sys.stdout.write('LOCKED\\n')\n"
        "    sys.stdout.flush()\n"
        "    sys.stdin.readline()\n"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", child_code, str(runtime_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None
        ready = child.stdout.readline().strip()
        assert ready == "LOCKED"
        assert is_audit_lock_held(runtime_dir) is True

        with (
            pytest.raises(NadirError) as exc,
            AuditLock(tmp_path, AuditSource.SERVER, runtime_dir=runtime_dir),
        ):
            pass
        assert exc.value.code == NadirErrorCode.AUDIT_ALREADY_RUNNING
    finally:
        if child.stdin is not None:
            child.stdin.write("\n")
            child.stdin.close()
        child.wait(timeout=10)

    assert is_audit_lock_held(runtime_dir) is False
    with AuditLock(tmp_path, AuditSource.SERVER, runtime_dir=runtime_dir):
        assert is_audit_lock_held(runtime_dir) is True
    assert is_audit_lock_held(runtime_dir) is False


def test_control_token_lifecycle(tmp_path: Path) -> None:
    runtime_dir = tmp_path / "rt"
    with pytest.raises(NadirError) as missing_exc:
        read_control_token(62347, runtime_dir=runtime_dir)
    assert missing_exc.value.code == NadirErrorCode.SERVER_UNREACHABLE

    written = write_control_token(62347, runtime_dir=runtime_dir)
    assert len(written) >= 32
    assert read_control_token(62347, runtime_dir=runtime_dir) == written

    # Mismatched expected_token must leave the active server's token untouched.
    remove_control_token(62347, runtime_dir=runtime_dir, expected_token="wrong-token")
    assert read_control_token(62347, runtime_dir=runtime_dir) == written

    remove_control_token(62347, runtime_dir=runtime_dir, expected_token=written)
    with pytest.raises(NadirError) as after_exc:
        read_control_token(62347, runtime_dir=runtime_dir)
    assert after_exc.value.code == NadirErrorCode.SERVER_UNREACHABLE
