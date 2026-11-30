"""
Domain-specific exception hierarchy for Hindsight.

This module holds the exception *classes* Hindsight raises and catches;
`hindsight.core.errors` holds `AnalyzerErrorCode` (the stable, user-facing
error codes) and `AnalysisResult` (a return-code-style result object for
analyzer entry points). Code that wants to signal failure with a traceback
and structured context raises an exception from here; code that wants to
report a classified, serializable outcome (e.g. the final result of a CLI
run) uses `AnalysisResult.error(code, ...)` from `core.errors`. Catch an
exception from here and translate it into an `AnalyzerErrorCode` at the
boundary (`main()` / API handler) rather than mixing the two styles deeper
in the call stack.

LLM-stack errors (`hindsight.llm.errors.LLMError` and its subclasses) are
raised by the async LLM client and subclass `HindsightError` so callers can
catch `HindsightError` uniformly; their fields are specific to that stack
and documented alongside the client in `llm/errors.py`.
"""


class HindsightError(Exception):
    """Root exception for all Hindsight errors."""


class ConfigurationError(HindsightError):
    """Configuration-related errors."""


class MissingConfigKeyError(ConfigurationError):
    def __init__(self, key: str):
        self.key = key
        super().__init__(f"Missing required configuration key: '{key}'")


class InvalidConfigValueError(ConfigurationError):
    def __init__(self, key: str, value, reason: str = ""):
        self.key = key
        self.value = value
        self.reason = reason
        msg = f"Invalid value for configuration key '{key}': {value}"
        if reason:
            msg += f" ({reason})"
        super().__init__(msg)


class ValidationError(HindsightError):
    """Base for schema/shape validation failures."""


class ToolArgumentValidationError(ValidationError):
    """A tool call's arguments failed schema validation."""

    def __init__(self, tool_name: str, reason: str = ""):
        self.tool_name = tool_name
        self.reason = reason
        msg = f"Invalid arguments for tool '{tool_name}'"
        if reason:
            msg += f": {reason}"
        super().__init__(msg)


class StageOutputValidationError(ValidationError):
    """An LLM stage's final output failed schema validation."""

    def __init__(self, stage_name: str = "", reason: str = ""):
        self.stage_name = stage_name
        self.reason = reason
        msg = f"Invalid output for stage '{stage_name}'" if stage_name else "Invalid stage output"
        if reason:
            msg += f": {reason}"
        super().__init__(msg)


class FileSystemError(HindsightError):
    """File system operation errors."""


class FileReadError(FileSystemError):
    def __init__(self, file_path: str, reason: str = ""):
        self.file_path = file_path
        self.reason = reason
        msg = f"Failed to read file: {file_path}"
        if reason:
            msg += f" ({reason})"
        super().__init__(msg)


class FileWriteError(FileSystemError):
    def __init__(self, file_path: str, reason: str = ""):
        self.file_path = file_path
        self.reason = reason
        msg = f"Failed to write file: {file_path}"
        if reason:
            msg += f" ({reason})"
        super().__init__(msg)


class JSONParseError(FileSystemError):
    def __init__(self, file_path: str, reason: str = ""):
        self.file_path = file_path
        self.reason = reason
        msg = f"Failed to parse JSON: {file_path}"
        if reason:
            msg += f" ({reason})"
        super().__init__(msg)


class AnalysisError(HindsightError):
    """Analysis operation errors."""


class CodeAnalysisError(AnalysisError):
    def __init__(self, file_path: str = ""):
        self.file_path = file_path
        super().__init__(f"Code analysis failed for: {file_path}" if file_path else "Code analysis failed")


class DiffAnalysisError(AnalysisError):
    def __init__(self, file_path: str = ""):
        self.file_path = file_path
        super().__init__(f"Diff analysis failed for: {file_path}" if file_path else "Diff analysis failed")


class RepositoryError(HindsightError):
    """Repository operation errors."""


class RepositoryNotFoundError(RepositoryError):
    def __init__(self, repo_path: str):
        self.repo_path = repo_path
        super().__init__(f"Repository not found: {repo_path}")


class GitOperationError(RepositoryError):
    def __init__(self, command: str = "", reason: str = ""):
        self.command = command
        self.reason = reason
        msg = "Git operation failed"
        if command:
            msg += f": {command}"
        if reason:
            msg += f" ({reason})"
        super().__init__(msg)


class ToolExecutionError(HindsightError):
    def __init__(self, tool_name: str = "", reason: str = ""):
        self.tool_name = tool_name
        self.reason = reason
        msg = "Tool execution failed"
        if tool_name:
            msg += f": {tool_name}"
        if reason:
            msg += f" ({reason})"
        super().__init__(msg)


class ReportError(HindsightError):
    def __init__(self, reason: str = ""):
        self.reason = reason
        super().__init__(f"Report generation failed: {reason}" if reason else "Report generation failed")
