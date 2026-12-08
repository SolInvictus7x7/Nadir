import argparse
import asyncio
import logging
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from .config import load_config, resolve_nadir_home
from .control_client import fetch_server_status, register_listen_target
from .errors import NadirError
from .models import AuditSource, AuditVerdictKind, ExitCode, NadirConfig
from .server import serve_async
from .service import AuditService

HERE_KEYWORD = "here"
MISSING_AUDIT_PATH_MESSAGE = "path expected"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nad",
        description="Nadir — Automated uncommitted code-quality gate via Antigravity CLI.",
    )
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser(
        "serve",
        help="Start the local Nadir MCP server with no active target project.",
    )
    subparsers.add_parser(
        "listen",
        help="Register the current directory as the active audit target on `nad serve`.",
    )
    subparsers.add_parser(
        "status",
        help="Show which project `nad serve` is currently listening on.",
    )

    audit_parser = subparsers.add_parser(
        "audit",
        help="Run a direct audit against <path> or `here` (current directory).",
    )
    audit_parser.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Target directory path, or `here` for the current directory.",
    )
    audit_parser.add_argument(
        "--comments",
        default=None,
        help="Optional summary of the changes being audited.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Execute the `nad` CLI and return a process exit code."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command is None:
        parser.print_help()
        return int(ExitCode.ERROR)

    if args.command == "audit" and not args.target:
        print(MISSING_AUDIT_PATH_MESSAGE, file=sys.stderr)
        return int(ExitCode.ERROR)

    try:
        config = load_config()
        if args.command == "serve":
            return _cmd_serve(config)
        if args.command == "listen":
            return _cmd_listen(config)
        if args.command == "status":
            return _cmd_status(config)
        if args.command == "audit":
            return _cmd_audit(config, str(args.target), args.comments)
    except NadirError as err:
        print(str(err), file=sys.stderr)
        return int(ExitCode.ERROR)
    except KeyboardInterrupt:
        return int(ExitCode.OK)

    parser.print_help()
    return int(ExitCode.ERROR)


def _cmd_serve(config: NadirConfig) -> int:
    """Run `nad serve` until interrupted."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    if shutil.which(config.auditor.cli_command) is None:
        logging.getLogger("nadir.cli").warning(
            "Antigravity CLI '%s' was not found on PATH. Audits will fail until "
            "it is installed.",
            config.auditor.cli_command,
        )
    asyncio.run(serve_async(config))
    return int(ExitCode.OK)


def _cmd_listen(config: NadirConfig) -> int:
    """Register `Path.cwd()` on the running `nad serve` instance."""
    resp = register_listen_target(Path.cwd(), config)
    state_note = (
        "uncommitted changes detected"
        if resp.has_uncommitted_changes
        else "working tree is currently clean"
    )
    print(f"Nadir is now listening on: {resp.git_root} ({state_note})")
    return int(ExitCode.OK)


def _cmd_status(config: NadirConfig) -> int:
    """Print the current status of the running `nad serve` instance."""
    status = fetch_server_status(config)
    active = status.active_project or "None (run `nad listen` in a project directory)"
    busy = "running" if status.audit_in_progress else "idle"
    print(f"Server:  http://{config.server.host}:{status.port}{config.server.mcp_path}")
    print(f"Project: {active}")
    print(f"Audit:   {busy}")
    print(f"Model:   {status.model}")
    print(f"Home:    {resolve_nadir_home()}")
    return int(ExitCode.OK)


def _cmd_audit(config: NadirConfig, raw_target: str, comments: str | None) -> int:
    """Run a direct audit from the CLI against `raw_target` or `here`."""
    target_path = (
        Path.cwd()
        if raw_target == HERE_KEYWORD
        else Path(raw_target).expanduser()
    )
    service = AuditService(config=config)
    result = asyncio.run(
        service.run_audit(
            target_path=target_path,
            comments=comments,
            source=AuditSource.CLI,
        )
    )
    print(result.format_response())
    if result.verdict == AuditVerdictKind.APPROVED:
        return int(ExitCode.OK)
    return int(ExitCode.REJECTED)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
