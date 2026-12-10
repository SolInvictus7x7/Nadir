import asyncio
import json
import logging
import os
import shutil
import signal
import sys
import tempfile
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .config import ENV_NADIR_AUDITOR_ACTIVE
from .errors import NadirError
from .guardrails import build_session_settings
from .models import (
    AuditVerdict,
    NadirConfig,
    NadirErrorCode,
    TokenUsage,
    verdict_json_schema,
)

logger = logging.getLogger("nadir.runner")

STREAM_BUFFER_LIMIT_BYTES = 16 * 1024 * 1024
PROCESS_TIMEOUT_GRACE_SECONDS = 30


async def run_agy_audit(
    prompt: str,
    git_root: Path,
    config: NadirConfig,
) -> tuple[AuditVerdict, float | None, TokenUsage | None]:
    """Spawn `agy` in headless NDJSON mode and return the validated `AuditVerdict`."""
    cli_executable = _resolve_cli_executable(config.auditor.cli_command)

    with tempfile.TemporaryDirectory(prefix="nadir-session-") as temp_dir:
        temp_path = Path(temp_dir)
        schema_file = temp_path / "verdict_schema.json"
        settings_file = temp_path / "session_settings.json"

        schema_file.write_text(
            json.dumps(verdict_json_schema()),
            encoding="utf-8",
        )
        settings_file.write_text(
            json.dumps(build_session_settings(config)),
            encoding="utf-8",
        )

        cmd = [
            cli_executable,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--json-schema",
            str(schema_file),
            "--settings",
            str(settings_file),
            "--model",
            config.auditor.model,
            "--print-timeout",
            f"{config.auditor.timeout_seconds}s",
            "--disable-slash-commands",
        ]
        env = {**os.environ, ENV_NADIR_AUDITOR_ACTIVE: "1"}

        spawn_kwargs: dict[str, Any] = {}
        if sys.platform != "win32":
            spawn_kwargs["start_new_session"] = True

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(git_root),
                env=env,
                limit=STREAM_BUFFER_LIMIT_BYTES,
                **spawn_kwargs,
            )
        except OSError as err:
            raise NadirError(
                NadirErrorCode.AUDITOR_FAILED,
                f"Failed to launch '{cli_executable}': {err}",
            ) from err

        outer_timeout = (
            config.auditor.timeout_seconds + PROCESS_TIMEOUT_GRACE_SECONDS
        )
        try:
            result_payload, stderr_text = await asyncio.wait_for(
                _communicate_ndjson(proc, prompt),
                timeout=outer_timeout,
            )
        except TimeoutError as err:
            await _terminate_process(proc)
            raise NadirError(
                NadirErrorCode.AUDITOR_TIMEOUT,
                f"Auditor timed out after {config.auditor.timeout_seconds} seconds.",
            ) from err
        except BaseException:
            await _terminate_process(proc)
            raise

    return _parse_terminal_result(
        result_payload=result_payload,
        returncode=proc.returncode,
        stderr_text=stderr_text,
    )


def _resolve_cli_executable(cli_command: str) -> str:
    """Locate the `agy` executable on PATH or as an explicit file path."""
    candidate = Path(cli_command)
    if candidate.is_file():
        return str(candidate.resolve())
    resolved = shutil.which(cli_command)
    if resolved is None:
        raise NadirError(
            NadirErrorCode.AUDITOR_NOT_FOUND,
            f"Antigravity CLI executable '{cli_command}' was not found on PATH.",
        )
    return resolved


async def _communicate_ndjson(
    proc: asyncio.subprocess.Process,
    prompt: str,
) -> tuple[dict[str, Any] | None, str]:
    """Send the single-turn prompt over stdin and stream NDJSON events from stdout."""
    assert proc.stdin is not None
    assert proc.stdout is not None
    assert proc.stderr is not None

    user_event = json.dumps(
        {"event": "user", "message": {"content": prompt}},
        ensure_ascii=False,
    )
    proc.stdin.write((user_event + "\n").encode("utf-8"))
    await proc.stdin.drain()
    proc.stdin.close()
    try:
        await proc.stdin.wait_closed()
    except OSError:
        pass

    stderr_task = asyncio.create_task(proc.stderr.read())
    result_payload: dict[str, Any] | None = None

    try:
        while raw_line := await proc.stdout.readline():
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                logger.debug("Skipping non-JSON stdout line from agy: %s", line[:200])
                continue

            event_type = event.get("event")
            if event_type == "step_update":
                _log_step_progress(event.get("step_update"))
            elif event_type == "result":
                payload = event.get("result")
                if isinstance(payload, dict):
                    result_payload = payload
    except BaseException:
        await _terminate_process(proc)
        stderr_task.cancel()
        await asyncio.gather(stderr_task, return_exceptions=True)
        raise

    stderr_bytes = await stderr_task
    await proc.wait()

    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
    return result_payload, stderr_text


def _log_step_progress(step_update: Any) -> None:
    """Log concise auditor tool activity while the audit runs."""
    if not isinstance(step_update, dict):
        return
    if step_update.get("step_type") == "tool" and step_update.get("state") == "DONE":
        tool_name = step_update.get("tool_name", "unknown")
        duration = step_update.get("duration_seconds")
        if isinstance(duration, int | float):
            logger.info("Auditor completed tool '%s' in %.2fs", tool_name, duration)
        else:
            logger.info("Auditor completed tool '%s'", tool_name)


async def _terminate_process(proc: asyncio.subprocess.Process) -> None:
    """Kill a running child process tree cleanly if it is still alive."""
    if proc.returncode is not None:
        return
    killed_tree = False
    if sys.platform == "win32":
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            killed_tree = (await killer.wait()) == 0
        except OSError:
            pass
    elif hasattr(os, "killpg"):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            killed_tree = True
        except ProcessLookupError:
            return
        except OSError:
            pass

    if not killed_tree:
        try:
            proc.kill()
        except OSError:
            return
    try:
        await proc.wait()
    except OSError:
        pass


def _parse_terminal_result(
    result_payload: dict[str, Any] | None,
    returncode: int | None,
    stderr_text: str,
) -> tuple[AuditVerdict, float | None, TokenUsage | None]:
    """Validate exit code, CLI status, and structured verdict output."""
    if result_payload is None:
        detail = stderr_text or f"process exited with code {returncode}"
        raise NadirError(
            NadirErrorCode.AUDITOR_FAILED,
            f"Auditor exited without producing a result event ({detail}).",
        )

    status = result_payload.get("status")
    if returncode != 0 or status != "SUCCESS":
        err_msg = result_payload.get("error") or stderr_text or f"status={status}"
        raise NadirError(
            NadirErrorCode.AUDITOR_FAILED,
            f"Auditor execution failed (exit={returncode}, status={status}): {err_msg}",
        )

    raw_structured = result_payload.get("structured_output")
    if raw_structured is None:
        denied = result_payload.get("denied_actions")
        if denied:
            raise NadirError(
                NadirErrorCode.AUDITOR_FAILED,
                f"Auditor stopped after an unapproved tool request: {denied}",
            )
        response_text = str(result_payload.get("response") or "").strip()
        if not response_text:
            detail = f" ({stderr_text})" if stderr_text else ""
            raise NadirError(
                NadirErrorCode.INVALID_VERDICT,
                f"Auditor returned an empty response with no structured verdict{detail}.",
            )
        try:
            raw_structured = json.loads(response_text)
        except json.JSONDecodeError as err:
            raise NadirError(
                NadirErrorCode.INVALID_VERDICT,
                f"Auditor response did not match JSON schema: {err}",
            ) from err

    try:
        verdict = AuditVerdict.model_validate(raw_structured)
    except ValidationError as err:
        raise NadirError(
            NadirErrorCode.INVALID_VERDICT,
            f"Auditor verdict failed schema validation: {err}",
        ) from err

    raw_duration = result_payload.get("duration_seconds")
    duration = float(raw_duration) if isinstance(raw_duration, int | float) else None

    raw_usage = result_payload.get("usage")
    usage = (
        TokenUsage.model_validate(raw_usage) if isinstance(raw_usage, dict) else None
    )
    return verdict, duration, usage
