"""Integration tests for `nadir.server` Streamable HTTP MCP and `/control/*` routes."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from nadir.errors import NadirError
from nadir.locking import AuditLock, read_control_token, write_control_token
from nadir.models import (
    AuditSource,
    AuditVerdict,
    AuditVerdictKind,
    NadirConfig,
    NadirErrorCode,
    ServerConfig,
    TokenUsage,
)
from nadir.server import (
    CONTROL_LISTEN_PATH,
    CONTROL_STATUS_PATH,
    _bind_server_socket,
    build_starlette_app,
    create_nadir_server,
    serve_async,
)
from nadir.service import AuditService

TEST_TOKEN = "secret-control-token-for-tests-123456"
BASE_URL = "http://127.0.0.1:62347"


def _call_mcp_audit(
    client: TestClient,
    comments: str | None = None,
) -> dict[str, Any]:
    """Invoke `tools/call` for `audit` over Streamable HTTP and parse JSON-RPC."""
    args: dict[str, Any] = {}
    if comments is not None:
        args["comments"] = comments

    resp = client.post(
        "/mcp",
        headers={
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "audit", "arguments": args},
        },
    )
    assert resp.status_code == 200
    content_type = resp.headers.get("content-type", "")
    if "application/json" in content_type:
        return dict(resp.json()["result"])

    for line in resp.text.splitlines():
        if line.startswith("data:"):
            data = json.loads(line[5:].strip())
            if "result" in data:
                return dict(data["result"])
    raise AssertionError(f"No JSON-RPC result found in MCP stream: {resp.text!r}")


def test_cold_start_has_no_active_project_and_mcp_returns_error(
    tmp_path: Path,
) -> None:
    cfg = NadirConfig()
    service = AuditService(config=cfg, runtime_dir=tmp_path)
    mcp, state, _ = create_nadir_server(
        config=cfg,
        control_token=TEST_TOKEN,
        service=service,
        runtime_dir=tmp_path,
    )
    assert state.active_project is None
    app = build_starlette_app(mcp, cfg)

    with TestClient(app, base_url=BASE_URL) as client:
        status_resp = client.get(
            CONTROL_STATUS_PATH,
            headers={"Authorization": f"Bearer {TEST_TOKEN}"},
        )
        assert status_resp.status_code == 200
        assert status_resp.json()["active_project"] is None

        tool_res = _call_mcp_audit(client)
        assert tool_res["isError"] is True
        assert NadirErrorCode.NO_ACTIVE_PROJECT.value in tool_res["content"][0]["text"]


def test_control_routes_enforce_auth_origin_host_and_lock_conflict(
    tmp_path: Path,
    make_git_repo: Callable[..., Path],
) -> None:
    cfg = NadirConfig()
    runtime_dir = tmp_path / "rt"
    repo = make_git_repo("target")
    service = AuditService(config=cfg, runtime_dir=runtime_dir)
    mcp, _, _ = create_nadir_server(
        config=cfg,
        control_token=TEST_TOKEN,
        service=service,
        runtime_dir=runtime_dir,
    )
    app = build_starlette_app(mcp, cfg)

    with TestClient(app, base_url=BASE_URL) as client:
        # Missing / bad bearer token -> 401
        assert client.get(CONTROL_STATUS_PATH).status_code == 401
        assert (
            client.get(
                CONTROL_STATUS_PATH,
                headers={"Authorization": "Bearer wrong"},
            ).status_code
            == 401
        )

        # Browser Origin header -> 403
        origin_resp = client.post(
            CONTROL_LISTEN_PATH,
            headers={
                "Authorization": f"Bearer {TEST_TOKEN}",
                "Origin": "https://evil.example",
            },
            json={"path": str(repo)},
        )
        assert origin_resp.status_code == 403

        # Non-loopback, empty, or malformed Host header -> 403
        for invalid_host in ("evil.example:62347", "", "[::1"):
            bad_host_resp = client.get(
                CONTROL_STATUS_PATH,
                headers={
                    "Authorization": f"Bearer {TEST_TOKEN}",
                    "Host": invalid_host,
                },
            )
            assert bad_host_resp.status_code == 403

        # Non-git directory -> 400 NO_GIT_REPO
        plain_dir = tmp_path / "not_a_repo"
        plain_dir.mkdir()
        no_git_resp = client.post(
            CONTROL_LISTEN_PATH,
            headers={"Authorization": f"Bearer {TEST_TOKEN}"},
            json={"path": str(plain_dir)},
        )
        assert no_git_resp.status_code == 400
        assert no_git_resp.json()["error_code"] == NadirErrorCode.NO_GIT_REPO.value

        # Active audit lock -> 409 Conflict
        with AuditLock(repo, AuditSource.CLI, runtime_dir=runtime_dir):
            conflict_resp = client.post(
                CONTROL_LISTEN_PATH,
                headers={"Authorization": f"Bearer {TEST_TOKEN}"},
                json={"path": str(repo)},
            )
            assert conflict_resp.status_code == 409
            assert (
                conflict_resp.json()["error_code"]
                == NadirErrorCode.AUDIT_IN_PROGRESS_CONFLICT.value
            )


def test_listen_then_audit_end_to_end_over_streamable_http(
    tmp_path: Path,
    make_git_repo: Callable[..., Path],
) -> None:
    cfg = NadirConfig()
    runtime_dir = tmp_path / "rt"
    repo = make_git_repo("audited_repo")
    seen_prompts: list[str] = []

    async def fake_runner(
        prompt: str,
        git_root: Path,
        _config: NadirConfig,
    ) -> tuple[AuditVerdict, float | None, TokenUsage | None]:
        assert git_root == repo
        seen_prompts.append(prompt)
        return (
            AuditVerdict(
                verdict=AuditVerdictKind.REJECTED,
                feedback="Remove `as any` cast in handler.ts and type the payload.",
            ),
            2.0,
            TokenUsage(total_tokens=42),
        )

    service = AuditService(
        config=cfg,
        runtime_dir=runtime_dir,
        runner=fake_runner,
    )
    mcp, _, _ = create_nadir_server(
        config=cfg,
        control_token=TEST_TOKEN,
        service=service,
        runtime_dir=runtime_dir,
    )
    app = build_starlette_app(mcp, cfg)

    with TestClient(app, base_url=BASE_URL) as client:
        listen_resp = client.post(
            CONTROL_LISTEN_PATH,
            headers={"Authorization": f"Bearer {TEST_TOKEN}"},
            json={"path": str(repo)},
        )
        assert listen_resp.status_code == 200
        assert listen_resp.json()["git_root"] == str(repo)
        assert listen_resp.json()["has_uncommitted_changes"] is False

        # Clean working tree fails pre-flight without calling `fake_runner`.
        clean_res = _call_mcp_audit(client, comments="No changes")
        assert clean_res["isError"] is True
        assert NadirErrorCode.CLEAN_WORKING_TREE.value in clean_res["content"][0]["text"]
        assert seen_prompts == []

        # Introduce uncommitted edit -> auditor runs and returns REJECTED verdict.
        (repo / "handler.ts").write_text("const x = {} as any;\n", encoding="utf-8")
        dirty_res = _call_mcp_audit(client, comments="Added request handler")
        assert dirty_res.get("isError", False) is False
        text = dirty_res["content"][0]["text"]
        assert text.startswith("REJECTED\n\nRemove `as any`")
        assert len(seen_prompts) == 1
        assert "Added request handler" in seen_prompts[0]


def test_serve_async_preserves_existing_token_when_port_is_in_use(
    tmp_path: Path,
) -> None:
    runtime_dir = tmp_path / "rt"
    occupied = _bind_server_socket("127.0.0.1", 0)
    try:
        occupied.listen(1)
        port = int(occupied.getsockname()[1])
        existing_token = write_control_token(port, runtime_dir=runtime_dir)

        cfg = NadirConfig(server=ServerConfig(port=port))
        with pytest.raises(NadirError) as exc:
            asyncio.run(serve_async(cfg, runtime_dir=runtime_dir))
        assert exc.value.code == NadirErrorCode.SERVER_ALREADY_RUNNING
        assert read_control_token(port, runtime_dir=runtime_dir) == existing_token
    finally:
        occupied.close()
