import getpass
import json
import os
import secrets
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType

from .config import ENV_NADIR_RUNTIME_DIR
from .errors import NadirError
from .models import AuditSource, NadirErrorCode

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

AUDIT_LOCK_FILENAME = "audit.lock"
ALREADY_RUNNING_MESSAGE = (
    "Impossible to spawn a Nadir auditor: Nadir is already running an audit "
    "on this machine. Are you yourself Nadir?"
)


def resolve_runtime_dir(runtime_dir: Path | None = None) -> Path:
    """Resolve and ensure the OS-temp runtime directory used for locks and tokens."""
    if runtime_dir is not None:
        target = runtime_dir.resolve()
    else:
        override = os.environ.get(ENV_NADIR_RUNTIME_DIR)
        if override and override.strip():
            target = Path(override).expanduser().resolve()
        else:
            safe_user = "".join(
                ch if ch.isalnum() or ch in ("-", "_") else "_"
                for ch in getpass.getuser()
            )
            target = Path(tempfile.gettempdir()) / f"nadir-runtime-{safe_user}"

    target.mkdir(parents=True, exist_ok=True)
    return target


def _try_lock_fd(fd: int) -> bool:
    """Attempt a non-blocking exclusive lock on byte 0 of `fd`."""
    try:
        if sys.platform == "win32":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock_fd(fd: int) -> None:
    """Release the exclusive lock on byte 0 of `fd`."""
    try:
        if sys.platform == "win32":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


class AuditLock:
    """Non-blocking cross-process OS file lock preventing concurrent or recursive runs."""

    def __init__(
        self,
        target_path: Path,
        source: AuditSource,
        runtime_dir: Path | None = None,
    ) -> None:
        self._target_path = target_path
        self._source = source
        self._lock_path = resolve_runtime_dir(runtime_dir) / AUDIT_LOCK_FILENAME
        self._fd: int | None = None

    def __enter__(self) -> "AuditLock":
        fd = os.open(str(self._lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        if not _try_lock_fd(fd):
            os.close(fd)
            raise NadirError(
                NadirErrorCode.AUDIT_ALREADY_RUNNING,
                ALREADY_RUNNING_MESSAGE,
            )

        self._fd = fd
        metadata = json.dumps(
            {
                "pid": os.getpid(),
                "source": self._source.value,
                "target": str(self._target_path),
                "started_at": datetime.now(UTC).isoformat(),
            }
        ).encode("utf-8")
        try:
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, metadata)
        except OSError:
            pass
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if self._fd is not None:
            fd = self._fd
            self._fd = None
            _unlock_fd(fd)
            try:
                os.close(fd)
            except OSError:
                pass


def is_audit_lock_held(runtime_dir: Path | None = None) -> bool:
    """Check whether another process currently holds the global `audit.lock`."""
    lock_path = resolve_runtime_dir(runtime_dir) / AUDIT_LOCK_FILENAME
    if not lock_path.exists():
        return False
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return True

    try:
        if _try_lock_fd(fd):
            _unlock_fd(fd)
            return False
        return True
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def token_file_path(port: int, runtime_dir: Path | None = None) -> Path:
    """Return the path to the ephemeral control-plane bearer token file for `port`."""
    return resolve_runtime_dir(runtime_dir) / f"control-{port}.token"


def write_control_token(port: int, runtime_dir: Path | None = None) -> str:
    """Generate and persist a secret bearer token for local `/control/*` calls."""
    token = secrets.token_urlsafe(32)
    path = token_file_path(port, runtime_dir)
    fd = os.open(str(path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        os.write(fd, token.encode("utf-8"))
    finally:
        os.close(fd)
    return token


def read_control_token(port: int, runtime_dir: Path | None = None) -> str:
    """Read the control-plane bearer token written by a running `nad serve`."""
    path = token_file_path(port, runtime_dir)
    if not path.is_file():
        raise NadirError(
            NadirErrorCode.SERVER_UNREACHABLE,
            f"No running `nad serve` instance detected on port {port}. "
            "Start the server first with `nad serve`.",
        )
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as err:
        raise NadirError(
            NadirErrorCode.SERVER_UNREACHABLE,
            f"Could not read local server token at '{path}': {err}",
        ) from err

    if not token:
        raise NadirError(
            NadirErrorCode.SERVER_UNREACHABLE,
            f"Local server token file at '{path}' is empty. Restart `nad serve`.",
        )
    return token


def remove_control_token(
    port: int,
    runtime_dir: Path | None = None,
    *,
    expected_token: str | None = None,
) -> None:
    """Delete the ephemeral control-plane token file on server shutdown."""
    path = token_file_path(port, runtime_dir)
    try:
        if expected_token is not None and path.is_file():
            current = path.read_text(encoding="utf-8").strip()
            if not secrets.compare_digest(current, expected_token):
                return
        path.unlink(missing_ok=True)
    except OSError:
        pass
