"""Subprocess contract tests for `nadir.agy_runner` using a local fake `agy` script."""

import asyncio
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from nadir.agy_runner import run_agy_audit
from nadir.errors import NadirError
from nadir.models import (
    AuditorConfig,
    AuditVerdictKind,
    NadirConfig,
    NadirErrorCode,
)


def _create_fake_agy(tmp_path: Path, python_body: str) -> Path:
    """Create an executable cross-platform wrapper launching `python_body`."""
    script_py = tmp_path / "fake_agy_impl.py"
    script_py.write_text(python_body, encoding="utf-8")

    if sys.platform == "win32":
        wrapper = tmp_path / "fake_agy.cmd"
        wrapper.write_text(
            f'@echo off\r\n"{sys.executable}" "{script_py}" %*\r\n',
            encoding="utf-8",
        )
        return wrapper

    wrapper = tmp_path / "fake_agy"
    wrapper.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "{script_py}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    return wrapper


def _cfg_with_cli(cli_path: Path, *, timeout_seconds: int = 30) -> NadirConfig:
    return NadirConfig(
        auditor=AuditorConfig(
            cli_command=str(cli_path),
            timeout_seconds=timeout_seconds,
        )
    )


def test_runner_parses_structured_verdict_and_cleans_temp_files(
    tmp_path: Path,
) -> None:
    record_file = tmp_path / "observed.json"
    fake = _create_fake_agy(
        tmp_path,
        f"""
import json, os, pathlib, sys

args = sys.argv[1:]
schema_idx = args.index("--json-schema") + 1
settings_idx = args.index("--settings") + 1
schema_path = pathlib.Path(args[schema_idx])
settings_path = pathlib.Path(args[settings_idx])
stdin_line = sys.stdin.readline()

observed = {{
    "env_active": os.environ.get("NADIR_AUDITOR_ACTIVE"),
    "schema_exists": schema_path.is_file(),
    "settings_exists": settings_path.is_file(),
    "schema_path": str(schema_path),
    "settings_path": str(settings_path),
    "stdin_event": json.loads(stdin_line)["event"],
}}
pathlib.Path({str(record_file)!r}).write_text(json.dumps(observed), encoding="utf-8")

print(json.dumps({{"event": "init", "init": {{"cwd": os.getcwd()}}}}), flush=True)
print(
    json.dumps(
        {{
            "event": "result",
            "result": {{
                "status": "SUCCESS",
                "response": "",
                "duration_seconds": 1.25,
                "structured_output": {{
                    "verdict": "REJECTED",
                    "feedback": "Found unused helper foo() in app.py.",
                }},
                "usage": {{
                    "input_tokens": 100,
                    "output_tokens": 25,
                    "total_tokens": 125,
                }},
            }},
        }}
    ),
    flush=True,
)
""",
    )

    verdict, duration, usage = asyncio.run(
        run_agy_audit("Audit this repo", tmp_path, _cfg_with_cli(fake))
    )
    assert verdict.verdict == AuditVerdictKind.REJECTED
    assert "unused helper foo()" in verdict.feedback
    assert duration == 1.25
    assert usage is not None
    assert usage.total_tokens == 125

    observed = json.loads(record_file.read_text(encoding="utf-8"))
    assert observed["env_active"] == "1"
    assert observed["schema_exists"] is True
    assert observed["settings_exists"] is True
    assert observed["stdin_event"] == "user"
    assert not Path(observed["schema_path"]).exists()
    assert not Path(observed["settings_path"]).exists()


def test_runner_rejects_empty_feedback_on_rejected_verdict(tmp_path: Path) -> None:
    fake = _create_fake_agy(
        tmp_path,
        """
import json, sys
sys.stdin.read()
print(
    json.dumps(
        {
            "event": "result",
            "result": {
                "status": "SUCCESS",
                "structured_output": {"verdict": "REJECTED", "feedback": "   "},
            },
        }
    ),
    flush=True,
)
""",
    )
    with pytest.raises(NadirError) as exc:
        asyncio.run(run_agy_audit("Audit", tmp_path, _cfg_with_cli(fake)))
    assert exc.value.code == NadirErrorCode.INVALID_VERDICT


def test_runner_surfaces_cli_errors_and_denied_actions(tmp_path: Path) -> None:
    err_cli = _create_fake_agy(
        tmp_path,
        """
import json, sys
sys.stdin.read()
print(
    json.dumps(
        {"event": "result", "result": {"status": "ERROR", "error": "quota reached"}}
    ),
    flush=True,
)
sys.exit(1)
""",
    )
    with pytest.raises(NadirError) as err_exc:
        asyncio.run(run_agy_audit("Audit", tmp_path, _cfg_with_cli(err_cli)))
    assert err_exc.value.code == NadirErrorCode.AUDITOR_FAILED
    assert "quota reached" in err_exc.value.message

    denied_dir = tmp_path / "denied_case"
    denied_dir.mkdir()
    denied_cli = _create_fake_agy(
        denied_dir,
        """
import json, sys
sys.stdin.read()
print(
    json.dumps(
        {
            "event": "result",
            "result": {
                "status": "SUCCESS",
                "response": "",
                "denied_actions": [{"action": "command"}],
            },
        }
    ),
    flush=True,
)
""",
    )
    with pytest.raises(NadirError) as denied_exc:
        asyncio.run(run_agy_audit("Audit", tmp_path, _cfg_with_cli(denied_cli)))
    assert denied_exc.value.code == NadirErrorCode.AUDITOR_FAILED


def test_runner_missing_executable_and_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing_cfg = NadirConfig(
        auditor=AuditorConfig(cli_command="definitely_not_a_real_agy_binary_xyz")
    )
    with pytest.raises(NadirError) as missing_exc:
        asyncio.run(run_agy_audit("Audit", tmp_path, missing_cfg))
    assert missing_exc.value.code == NadirErrorCode.AUDITOR_NOT_FOUND

    monkeypatch.setattr("nadir.agy_runner.PROCESS_TIMEOUT_GRACE_SECONDS", 0)
    slow_cli = _create_fake_agy(
        tmp_path,
        "import time\ntime.sleep(30)\n",
    )
    # Bypass `ge=10` via model_construct to keep timeout test fast (~1s).
    fast_auditor = AuditorConfig.model_construct(
        cli_command=str(slow_cli),
        model="gemini-4-hydrogen-xhigh",
        timeout_seconds=1,
        max_status_lines_in_prompt=100,
        max_diff_stat_lines_in_prompt=100,
    )
    fast_cfg = NadirConfig.model_construct(
        server=NadirConfig().server,
        auditor=fast_auditor,
        git=NadirConfig().git,
        guardrails=NadirConfig().guardrails,
    )
    with pytest.raises(NadirError) as timeout_exc:
        asyncio.run(run_agy_audit("Audit", tmp_path, fast_cfg))
    assert timeout_exc.value.code == NadirErrorCode.AUDITOR_TIMEOUT
    assert os.path.isdir(tmp_path)


def test_runner_fallback_response_json_and_missing_result_event(
    tmp_path: Path,
) -> None:
    fallback_dir = tmp_path / "fallback_ok"
    fallback_dir.mkdir()
    fallback_cli = _create_fake_agy(
        fallback_dir,
        """
import json, sys
sys.stdin.read()
print(
    json.dumps(
        {
            "event": "result",
            "result": {
                "status": "SUCCESS",
                "response": json.dumps({"verdict": "APPROVED", "feedback": ""}),
            },
        }
    ),
    flush=True,
)
""",
    )
    verdict, _, _ = asyncio.run(
        run_agy_audit("Audit", fallback_dir, _cfg_with_cli(fallback_cli))
    )
    assert verdict.verdict == AuditVerdictKind.APPROVED

    bad_json_dir = tmp_path / "bad_json"
    bad_json_dir.mkdir()
    bad_json_cli = _create_fake_agy(
        bad_json_dir,
        """
import json, sys
sys.stdin.read()
print(
    json.dumps(
        {
            "event": "result",
            "result": {"status": "SUCCESS", "response": "Not valid JSON"},
        }
    ),
    flush=True,
)
""",
    )
    with pytest.raises(NadirError) as bad_json_exc:
        asyncio.run(run_agy_audit("Audit", bad_json_dir, _cfg_with_cli(bad_json_cli)))
    assert bad_json_exc.value.code == NadirErrorCode.INVALID_VERDICT

    no_result_dir = tmp_path / "no_result"
    no_result_dir.mkdir()
    no_result_cli = _create_fake_agy(
        no_result_dir,
        """
import json, sys
sys.stdin.read()
print(json.dumps({"event": "init", "init": {}}), flush=True)
""",
    )
    with pytest.raises(NadirError) as no_res_exc:
        asyncio.run(
            run_agy_audit("Audit", no_result_dir, _cfg_with_cli(no_result_cli))
        )
    assert no_res_exc.value.code == NadirErrorCode.AUDITOR_FAILED
