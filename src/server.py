import asyncio
import json
import logging
import secrets
import socket
import sys
from dataclasses import dataclass
from pathlib import Path

import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from .config import load_prompt, resolve_nadir_home
from .errors import NadirError
from .git_inspector import discover_git_root, has_uncommitted_changes
from .locking import (
    is_audit_lock_held,
    remove_control_token,
    write_control_token,
)
from .models import (
    AuditSource,
    ControlStatus,
    ListenRequest,
    ListenResponse,
    NadirConfig,
    NadirErrorCode,
)
from .service import AuditService

logger = logging.getLogger("nadir.server")

CONTROL_LISTEN_PATH = "/control/listen"
CONTROL_STATUS_PATH = "/control/status"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})


@dataclass
class NadirServerState:
    """Mutable in-memory server target state (resets to `None` on every startup)."""

    active_project: Path | None = None


def create_nadir_server(
    config: NadirConfig,
    control_token: str,
    service: AuditService | None = None,
    runtime_dir: Path | None = None,
) -> tuple[MCPServer, NadirServerState, AuditService]:
    """Construct the `MCPServer`, in-memory target state, and `AuditService`."""
    state = NadirServerState(active_project=None)
    audit_service = service or AuditService(config=config, runtime_dir=runtime_dir)

    mcp = MCPServer(
        name="nadir",
        instructions=(
            "Automated uncommitted code-quality gate. If you made changes or "
            "additions to code, call the audit tool before finishing your task."
        ),
    )

    @mcp.tool(
        name=config.server.tool_name,
        description=(
            "Audit uncommitted repository code changes using Nadir. Returns "
            "APPROVED or REJECTED with feedback explaining what must be fixed."
        ),
    )
    async def audit(comments: str | None = None) -> str:
        if state.active_project is None:
            raise ToolError(
                f"ERROR [{NadirErrorCode.NO_ACTIVE_PROJECT.value}]: "
                "No active project is registered on Nadir. Open a terminal "
                "inside your project directory and run `nad listen`."
            )
        try:
            result = await audit_service.run_audit(
                target_path=state.active_project,
                comments=comments,
                source=AuditSource.SERVER,
            )
        except NadirError as err:
            raise ToolError(str(err)) from err
        return result.format_response()

    @mcp.custom_route(CONTROL_STATUS_PATH, methods=["GET"], include_in_schema=False)
    async def control_status(request: Request) -> JSONResponse:
        rejection = _verify_control_request(request, control_token)
        if rejection is not None:
            return rejection

        busy = audit_service.is_busy or await asyncio.to_thread(
            is_audit_lock_held,
            runtime_dir,
        )
        payload = ControlStatus(
            running=True,
            active_project=(
                str(state.active_project) if state.active_project is not None else None
            ),
            audit_in_progress=busy,
            model=config.auditor.model,
            port=config.server.port,
        )
        return JSONResponse(payload.model_dump())

    @mcp.custom_route(CONTROL_LISTEN_PATH, methods=["POST"], include_in_schema=False)
    async def control_listen(request: Request) -> JSONResponse:
        rejection = _verify_control_request(request, control_token)
        if rejection is not None:
            return rejection

        busy = audit_service.is_busy or await asyncio.to_thread(
            is_audit_lock_held,
            runtime_dir,
        )
        if busy:
            return _error_json(
                NadirErrorCode.AUDIT_IN_PROGRESS_CONFLICT,
                "Cannot switch the active project while an audit is running.",
                status_code=409,
            )

        try:
            raw_body = await request.body()
            parsed_body = json.loads(raw_body.decode("utf-8"))
            listen_req = ListenRequest.model_validate(parsed_body)
        except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as err:
            return _error_json(
                NadirErrorCode.INVALID_TARGET_PATH,
                f"Invalid listen request payload: {err}",
                status_code=400,
            )

        requested_dir = Path(listen_req.path)
        try:
            git_root = await asyncio.to_thread(
                discover_git_root,
                requested_dir,
                config.git,
            )
            dirty, _ = await asyncio.to_thread(has_uncommitted_changes, git_root)
        except NadirError as err:
            return _error_json(err.code, err.message, status_code=400)

        state.active_project = git_root
        logger.info("Active target registered: %s", git_root)
        response = ListenResponse(
            requested_path=str(requested_dir.resolve()),
            git_root=str(git_root),
            has_uncommitted_changes=dirty,
        )
        return JSONResponse(response.model_dump())

    return mcp, state, audit_service


def build_starlette_app(mcp: MCPServer, config: NadirConfig) -> Starlette:
    """Create the stateless Streamable HTTP Starlette app for `MCPServer`."""
    return mcp.streamable_http_app(
        streamable_http_path=config.server.mcp_path,
        stateless_http=True,
        host=config.server.host,
    )


def _bind_server_socket(host: str, port: int) -> socket.socket:
    """Bind the listening TCP socket exclusively before publishing a control token."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    if sys.platform == "win32":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError as err:
        sock.close()
        raise NadirError(
            NadirErrorCode.SERVER_ALREADY_RUNNING,
            f"Port {port} on {host} is already in use ({err}). "
            "Check if `nad serve` is already running.",
        ) from err
    return sock

async def serve_async(
    config: NadirConfig,
    runtime_dir: Path | None = None,
    prompt_path: Path | None = None,
) -> None:
    """Validate prompt availability, bind the port, publish control token, and run Uvicorn."""
    load_prompt(prompt_path)
    bound_socket = _bind_server_socket(config.server.host, config.server.port)
    token = write_control_token(config.server.port, runtime_dir=runtime_dir)
    try:
        service = AuditService(
            config=config,
            runtime_dir=runtime_dir,
            prompt_path=prompt_path,
        )
        mcp, _, _ = create_nadir_server(
            config=config,
            control_token=token,
            service=service,
            runtime_dir=runtime_dir,
        )
        app = build_starlette_app(mcp, config)

        endpoint = (
            f"http://{config.server.host}:{config.server.port}{config.server.mcp_path}"
        )
        logger.info("Starting Nadir MCP server at %s", endpoint)
        logger.info("Nadir home: %s", resolve_nadir_home())
        logger.info(
            "Active project: None (run `nad listen` inside your project directory)"
        )

        uvicorn_config = uvicorn.Config(
            app,
            host=config.server.host,
            port=config.server.port,
            log_level="info",
        )
        server = uvicorn.Server(uvicorn_config)
        await server.serve(sockets=[bound_socket])
    finally:
        bound_socket.close()
        remove_control_token(
            config.server.port,
            runtime_dir=runtime_dir,
            expected_token=token,
        )


def _verify_control_request(
    request: Request,
    expected_token: str,
) -> JSONResponse | None:
    """Block browser cross-origin calls, non-loopback hosts, and missing tokens."""
    if "origin" in request.headers:
        return _error_json(
            NadirErrorCode.UNAUTHORIZED_CONTROL_REQUEST,
            "Browser cross-origin requests are not permitted.",
            status_code=403,
        )

    host_header = request.headers.get("host", "").strip()
    if host_header.startswith("["):
        host_part, sep, _ = host_header.partition("]")
        hostname = (host_part + sep).lower() if sep else ""
    else:
        hostname = host_header.partition(":")[0].strip().lower()
    if hostname not in LOOPBACK_HOSTS:
        return _error_json(
            NadirErrorCode.UNAUTHORIZED_CONTROL_REQUEST,
            f"Unexpected non-loopback Host header '{host_header}'.",
            status_code=403,
        )

    auth_header = request.headers.get("authorization", "")
    prefix = "Bearer "
    provided = (
        auth_header[len(prefix) :].strip()
        if auth_header.startswith(prefix)
        else ""
    )
    if not provided or not secrets.compare_digest(provided, expected_token):
        return _error_json(
            NadirErrorCode.UNAUTHORIZED_CONTROL_REQUEST,
            "Missing or invalid local Nadir control token.",
            status_code=401,
        )
    return None


def _error_json(
    code: NadirErrorCode,
    message: str,
    status_code: int,
) -> JSONResponse:
    """Build a uniform JSON error payload for `/control/*` endpoints."""
    return JSONResponse(
        {"error_code": code.value, "message": message},
        status_code=status_code,
    )
