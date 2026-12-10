from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DEFAULT_NADIR_PORT = 62347
DEFAULT_AUDITOR_MODEL = "gemini-4-hydrogen-xhigh"
DEFAULT_TIMEOUT_SECONDS = 900
DEFAULT_IGNORED_SCAN_DIRS: tuple[str, ...] = (
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".agents",
    ".git",
    "dist",
    "build",
)


class ExitCode(IntEnum):
    """Process exit codes returned by the `nad` CLI."""

    OK = 0
    ERROR = 1
    REJECTED = 2


class AuditVerdictKind(StrEnum):
    """Valid audit verdict outcomes."""

    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class AuditSource(StrEnum):
    """Origin of an audit execution request."""

    SERVER = "server"
    CLI = "cli"


class NadirErrorCode(StrEnum):
    """Machine-readable error codes across CLI, MCP tool, and control routes."""

    NO_ACTIVE_PROJECT = "NO_ACTIVE_PROJECT"
    INVALID_TARGET_PATH = "INVALID_TARGET_PATH"
    NO_GIT_REPO = "NO_GIT_REPO"
    AMBIGUOUS_GIT_REPO = "AMBIGUOUS_GIT_REPO"
    CLEAN_WORKING_TREE = "CLEAN_WORKING_TREE"
    GIT_COMMAND_FAILED = "GIT_COMMAND_FAILED"
    AUDIT_ALREADY_RUNNING = "AUDIT_ALREADY_RUNNING"
    MISSING_PROMPT = "MISSING_PROMPT"
    INVALID_CONFIG = "INVALID_CONFIG"
    AUDITOR_NOT_FOUND = "AUDITOR_NOT_FOUND"
    AUDITOR_TIMEOUT = "AUDITOR_TIMEOUT"
    AUDITOR_FAILED = "AUDITOR_FAILED"
    INVALID_VERDICT = "INVALID_VERDICT"
    SERVER_ALREADY_RUNNING = "SERVER_ALREADY_RUNNING"
    SERVER_UNREACHABLE = "SERVER_UNREACHABLE"
    AUDIT_IN_PROGRESS_CONFLICT = "AUDIT_IN_PROGRESS_CONFLICT"
    UNAUTHORIZED_CONTROL_REQUEST = "UNAUTHORIZED_CONTROL_REQUEST"


class PermissionAction(StrEnum):
    """Antigravity CLI permission actions supported in settings.json."""

    COMMAND = "command"
    READ_FILE = "read_file"
    WRITE_FILE = "write_file"
    READ_URL = "read_url"
    EXECUTE_URL = "execute_url"
    MCP = "mcp"


class PermissionRule(BaseModel):
    """Typed builder for Antigravity `action(target)` permission strings."""

    model_config = ConfigDict(frozen=True)

    action: PermissionAction
    target: str = Field(min_length=1)

    def render(self) -> str:
        """Render the permission rule into `action(target)` syntax."""
        return f"{self.action.value}({self.target})"

    @classmethod
    def regex_command(cls, pattern: str) -> Self:
        """Build a full-line RE2 regular-expression command permission rule."""
        return cls(action=PermissionAction.COMMAND, target=f"regex:{pattern}")


class ServerConfig(BaseModel):
    """Local HTTP and MCP server configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = "127.0.0.1"
    port: int = Field(default=DEFAULT_NADIR_PORT, ge=1024, le=65535)
    mcp_path: str = "/mcp"
    tool_name: str = Field(default="audit", min_length=1)

    @field_validator("mcp_path")
    @classmethod
    def _validate_mcp_path(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("server.mcp_path must start with '/'.")
        return value


class AuditorConfig(BaseModel):
    """Antigravity CLI auditor configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cli_command: str = Field(default="agy", min_length=1)
    model: str = Field(default=DEFAULT_AUDITOR_MODEL, min_length=1)
    timeout_seconds: int = Field(default=DEFAULT_TIMEOUT_SECONDS, ge=10)
    max_status_lines_in_prompt: int = Field(default=100, ge=10, le=2000)
    max_diff_stat_lines_in_prompt: int = Field(default=100, ge=10, le=2000)


class GitDiscoveryConfig(BaseModel):
    """Git repository discovery configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_nested_depth: int = Field(default=1, ge=0, le=5)
    ignored_scan_dirs: tuple[str, ...] = DEFAULT_IGNORED_SCAN_DIRS


class GuardrailsConfig(BaseModel):
    """Auditor containment configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enable_terminal_sandbox: bool = False
    verify_no_repo_changes_after_audit: bool = True


class NadirConfig(BaseModel):
    """Root Nadir configuration loaded from config.toml."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    server: ServerConfig = Field(default_factory=ServerConfig)
    auditor: AuditorConfig = Field(default_factory=AuditorConfig)
    git: GitDiscoveryConfig = Field(default_factory=GitDiscoveryConfig)
    guardrails: GuardrailsConfig = Field(default_factory=GuardrailsConfig)


class GitContext(BaseModel):
    """Pre-flight Git repository snapshot prepared before launching the auditor."""

    model_config = ConfigDict(frozen=True)

    requested_path: Path
    git_root: Path
    has_head: bool
    status_short: str
    diff_stat: str
    staged_diff_stat: str
    untracked_files: tuple[str, ...]
    fingerprint: str


class TokenUsage(BaseModel):
    """Token consumption metrics reported by Antigravity CLI."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    cache_read_tokens: int = 0
    total_tokens: int = 0


class AuditVerdict(BaseModel):
    """Structured verdict payload enforced via `agy --json-schema`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: AuditVerdictKind
    feedback: str = ""

    @model_validator(mode="after")
    def _require_feedback_when_rejected(self) -> Self:
        if self.verdict == AuditVerdictKind.REJECTED and not self.feedback.strip():
            raise ValueError("REJECTED verdict must include non-empty feedback.")
        return self


def verdict_json_schema() -> dict[str, Any]:
    """Return a flat JSON Schema matching `AuditVerdict` without `$ref` definitions."""
    return {
        "type": "object",
        "properties": {
            "verdict": {
                "type": "string",
                "enum": [member.value for member in AuditVerdictKind],
            },
            "feedback": {
                "type": "string",
                "description": (
                    "Empty string when APPROVED. When REJECTED, 1 to 2 concise "
                    "paragraphs explaining the specific issues in uncommitted code "
                    "that must be fixed."
                ),
            },
        },
        "required": ["verdict", "feedback"],
        "additionalProperties": False,
    }


class AuditResult(BaseModel):
    """Completed audit result returned by `AuditService`."""

    model_config = ConfigDict(frozen=True)

    verdict: AuditVerdictKind
    feedback: str
    git_root: Path
    duration_seconds: float | None = None
    usage: TokenUsage | None = None
    tree_mutated_warning: str | None = None

    def format_response(self) -> str:
        """Render the MCP / CLI text output for the verdict."""
        if self.verdict == AuditVerdictKind.APPROVED:
            body = AuditVerdictKind.APPROVED.value
        else:
            body = f"{AuditVerdictKind.REJECTED.value}\n\n{self.feedback.strip()}"

        if self.tree_mutated_warning:
            return f"{body}\n\n[Warning: {self.tree_mutated_warning}]"
        return body


class ListenRequest(BaseModel):
    """Payload sent by `nad listen` to `/control/listen`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(min_length=1)


class ListenResponse(BaseModel):
    """Response returned by `/control/listen`."""

    model_config = ConfigDict(frozen=True)

    requested_path: str
    git_root: str
    has_uncommitted_changes: bool


class ControlStatus(BaseModel):
    """Response returned by `/control/status`."""

    model_config = ConfigDict(frozen=True)

    running: bool = True
    active_project: str | None
    audit_in_progress: bool
    model: str
    port: int
