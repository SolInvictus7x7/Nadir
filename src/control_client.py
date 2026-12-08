import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .errors import NadirError
from .locking import read_control_token
from .models import (
    ControlStatus,
    ListenRequest,
    ListenResponse,
    NadirConfig,
    NadirErrorCode,
)
from .server import CONTROL_LISTEN_PATH, CONTROL_STATUS_PATH

CONTROL_REQUEST_TIMEOUT_SECONDS = 10


def register_listen_target(
    target_dir: Path,
    config: NadirConfig,
    runtime_dir: Path | None = None,
) -> ListenResponse:
    """Register `target_dir` as the active project on the running `nad serve`."""
    payload = ListenRequest(path=str(target_dir.resolve())).model_dump()
    raw = _send_control_request(
        method="POST",
        path=CONTROL_LISTEN_PATH,
        config=config,
        runtime_dir=runtime_dir,
        body=payload,
    )
    try:
        return ListenResponse.model_validate(raw)
    except ValidationError as err:
        raise NadirError(
            NadirErrorCode.SERVER_UNREACHABLE,
            f"Unexpected response from `nad serve`: {err}",
        ) from err


def fetch_server_status(
    config: NadirConfig,
    runtime_dir: Path | None = None,
) -> ControlStatus:
    """Fetch current target and busy state from the running `nad serve`."""
    raw = _send_control_request(
        method="GET",
        path=CONTROL_STATUS_PATH,
        config=config,
        runtime_dir=runtime_dir,
        body=None,
    )
    try:
        return ControlStatus.model_validate(raw)
    except ValidationError as err:
        raise NadirError(
            NadirErrorCode.SERVER_UNREACHABLE,
            f"Unexpected status payload from `nad serve`: {err}",
        ) from err


def _send_control_request(
    *,
    method: str,
    path: str,
    config: NadirConfig,
    runtime_dir: Path | None,
    body: dict[str, Any] | None,
) -> dict[str, Any]:
    """Send an authenticated loopback HTTP request bypassing any system HTTP proxy."""
    token = read_control_token(config.server.port, runtime_dir=runtime_dir)
    url = f"http://{config.server.host}:{config.server.port}{path}"
    headers = {"Authorization": f"Bearer {token}"}
    encoded_body: bytes | None = None

    if body is not None:
        encoded_body = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=encoded_body, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    try:
        with opener.open(req, timeout=CONTROL_REQUEST_TIMEOUT_SECONDS) as resp:
            resp_bytes = resp.read()
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace")
        raise _parse_http_error(err.code, err_body) from err
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise NadirError(
            NadirErrorCode.SERVER_UNREACHABLE,
            f"Could not connect to `nad serve` at "
            f"http://{config.server.host}:{config.server.port}. "
            "Make sure `nad serve` is running.",
        ) from err

    try:
        parsed = json.loads(resp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise NadirError(
            NadirErrorCode.SERVER_UNREACHABLE,
            f"Malformed JSON returned by `nad serve`: {err}",
        ) from err

    if not isinstance(parsed, dict):
        raise NadirError(
            NadirErrorCode.SERVER_UNREACHABLE,
            "Expected a JSON object from `nad serve`.",
        )
    return parsed


def _parse_http_error(status_code: int, err_body: str) -> NadirError:
    """Convert a JSON error body from `/control/*` back into a `NadirError`."""
    try:
        data = json.loads(err_body)
        if isinstance(data, dict):
            raw_code = str(data.get("error_code", ""))
            message = str(data.get("message") or f"HTTP {status_code}")
            try:
                code = NadirErrorCode(raw_code)
            except ValueError:
                code = NadirErrorCode.SERVER_UNREACHABLE
            return NadirError(code, message)
    except json.JSONDecodeError:
        pass
    return NadirError(
        NadirErrorCode.SERVER_UNREACHABLE,
        f"Server returned HTTP {status_code}: {err_body.strip() or 'unknown error'}",
    )
