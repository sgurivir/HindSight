"""Tool schemas — single source of truth for tool parameters.

The TOOL_DEFINITIONS dict is preserved verbatim from the legacy
`hindsight.core.llm.tools.tool_definitions` so the JSON-embedded tool protocol
the model already knows continues to work without prompt changes.

A pydantic model is generated per tool from TOOL_DEFINITIONS at import time
(`_build_tool_model`): required/optional fields, primitive types, `enum`
choices, defaults, and parameter aliases (via `AliasChoices`) all come
straight from the definition, so the generated model and the definition can
never drift apart.

Public API:
  TOOL_DEFINITIONS               — the dict
  get_tool_definition(name)      — fetch one
  get_parameter_aliases(name)    — fetch aliases for one tool
  get_tool_model(name)           — the generated pydantic model for one tool
  validate_tool_arguments(...)   — validate + normalize a call's arguments
  get_tool_names()               — list of tool names
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Tuple, Type

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError, create_model

from hindsight.utils.log_util import get_logger

logger = get_logger(__name__)


TOOL_DEFINITIONS: Dict[str, Dict[str, Any]] = {
    "readFile": {
        "description": "Read file contents with automatic pruning for large files. Use this to examine source code files.",
        "parameters": {
            "path": {
                "type": "string",
                "required": True,
                "description": "Path to the file to read (relative to repository root)",
            },
        },
        "aliases": {"filePath": "path", "file_path": "path", "file": "path"},
    },
    "getFileContentByLines": {
        "description": "Read specific line ranges from a file. IMPORTANT: Call checkFileSize first to get the total line count before using this tool - this prevents requesting lines beyond the file's end. The checkFileSize tool returns 'line_count' which tells you the valid range (1 to line_count). Response header also includes total line count for subsequent calls.",
        "parameters": {
            "path": {"type": "string", "required": True, "description": "Path to the file (relative to repository root)"},
            "startLine": {"type": "integer", "required": True, "description": "Starting line number (1-based, inclusive)"},
            "endLine": {"type": "integer", "required": True, "description": "Ending line number (1-based, inclusive)"},
            "reason": {"type": "string", "required": False, "description": "Reason for reading these specific lines"},
        },
        "aliases": {
            "filePath": "path",
            "file": "path",
            "file_path": "path",
            "start_line": "startLine",
            "end_line": "endLine",
        },
    },
    "checkFileSize": {
        "description": "Check if a file exists and get its size and LINE COUNT. ALWAYS use this before getFileContentByLines to know the valid line range (1 to line_count). Returns: file_available, size_bytes, size_characters, line_count. Use the line_count value to ensure your endLine parameter doesn't exceed the file length.",
        "parameters": {
            "path": {"type": "string", "required": True, "description": "Path to the file to check"},
            "reason": {"type": "string", "required": False, "description": "Reason for checking file size"},
        },
        "aliases": {"filePath": "path", "file_path": "path", "file": "path"},
    },
    "runTerminalCmd": {
        "description": "Execute safe terminal commands with validation. Only read-only commands are allowed. For grep: use SINGLE WORD patterns only. DON'T use multi-word patterns, regex (.*), OR patterns (\\|), or wildcard paths (*.swift).",
        "parameters": {
            "command": {
                "type": "string",
                "required": True,
                "description": "Command to execute. For grep: use single distinctive words only, avoid multi-word patterns and regex.",
            },
            "reason": {"type": "string", "required": False, "description": "Reason for executing this command"},
        },
        "aliases": {"cmd": "command"},
    },
    "list_files": {
        "description": "List directory contents with file sizes. Use this to explore the repository structure. Set recursive=true to get a full tree view of nested directories.",
        "parameters": {
            "path": {"type": "string", "required": True, "description": "Path to the directory to list (relative to repository root)"},
            "recursive": {
                "type": "boolean",
                "required": False,
                "description": "If true, list files recursively in a tree format showing nested directories. Default is false (single level only).",
            },
            "reason": {"type": "string", "required": False, "description": "Reason for listing this directory"},
        },
        "aliases": {"directory": "path"},
    },
    "inspectDirectoryHierarchy": {
        "description": "Get directory structure information. Returns a hierarchical view of the directory.",
        "parameters": {
            "path": {
                "type": "string",
                "required": False,
                "description": "Path to the directory to inspect (defaults to repository root)",
            },
            "reason": {"type": "string", "required": False, "description": "Reason for inspecting this directory"},
        },
        "aliases": {"directory_path": "path", "directory": "path"},
    },
    "getImplementation": {
        "description": "Retrieve class or function implementations from the code registry. Use this to get the full implementation of a specific class or function.",
        "parameters": {
            "name": {"type": "string", "required": True, "description": "Name of the class or function to retrieve"},
            "reason": {"type": "string", "required": False, "description": "Reason for retrieving this implementation"},
        },
        "aliases": {"class_name": "name", "function_name": "name"},
    },
    "getSummaryOfFile": {
        "description": "Generate file summary using CodeContextPruner. Returns a pruned version showing signatures and structure.",
        "parameters": {
            "path": {"type": "string", "required": True, "description": "Path to the file to summarize"},
            "reason": {"type": "string", "required": False, "description": "Reason for getting summary"},
        },
        "aliases": {"paths": "path", "file_path": "path"},
    },
    "lookup_knowledge": {
        "description": (
            "Search the persistent knowledge store for prior technical knowledge about this project — "
            "function summaries, file/module roles, cross-cutting invariants (threading, ownership, "
            "lifecycle, ordering rules). Returns a JSON array ranked by relevance (may be empty).\n\n"
            "ALWAYS call this before `readFile`, `getFileContentByLines`, `getImplementation`, or "
            "`getSummaryOfFile` for any function, file, or topic you don't already have context on. "
            "If a fresh matching entry is returned, use its summary and skip the file read.\n\n"
            "One tool, one query — pass a function name, file path, or free-text topic (e.g. "
            "'FooManager threading', 'parseConfig', 'src/Core.swift'). FTS5 ranks across summary, "
            "details, entity_key, function_name, and file_path in one pass."
        ),
        "parameters": {
            "query": {
                "type": "string",
                "required": True,
                "description": (
                    "Function name, file path, or free-text topic. Examples: 'parseConfig', "
                    "'src/Cache.swift', 'main-queue threading FooManager', 'reference counting in dispatch handlers'"
                ),
            },
            "kind": {"type": "string", "required": False, "description": "Optional filter: 'summary' | 'invariant'"},
            "max_results": {"type": "integer", "required": False, "description": "Maximum number of results (default 5)"},
            "reason": {"type": "string", "required": False, "description": "Why you're looking this up"},
        },
        "aliases": {
            "q": "query",
            "topic": "query",
            "function_name": "query",
            "file_path": "query",
            "name": "query",
        },
    },
    "store_knowledge": {
        "description": (
            "Persist what you have learned about a function, file, or cross-cutting rule so future "
            "analyses can recall it without re-reading source.\n\n"
            "ALWAYS call this after you have understood a function's contract for the first time, "
            "OR after you confirm a cross-cutting rule the codebase relies on. Record BEFORE moving "
            "on to the next callee. Skipping this step forces future runs to redo the same work.\n\n"
            "Store only general technical knowledge — NOT bug findings or defects. Defects belong "
            "in your final output JSON.\n\n"
            "Example (function summary with line-anchored behavior):\n"
            "```json\n"
            "{\n"
            "  \"tool\": \"store_knowledge\",\n"
            "  \"kind\": \"summary\",\n"
            "  \"entity_key\": \"src/Cache.swift::Cache.evict\",\n"
            "  \"function_name\": \"Cache.evict\",\n"
            "  \"file_path\": \"src/Cache.swift\",\n"
            "  \"summary\": \"Removes the LRU entry from _entries and returns it; caller owns lifetime.\",\n"
            "  \"behavior\": \"LINE 82: _entries.removeLast() returns the entry without retaining. LINE 87: caller must use the return value before the next evict() call — no strong reference held.\",\n"
            "  \"tags\": [\"cache\", \"lifecycle\"],\n"
            "  \"confidence\": 0.9\n"
            "}\n"
            "```\n"
            "Example (cross-cutting invariant):\n"
            "```json\n"
            "{\n"
            "  \"tool\": \"store_knowledge\",\n"
            "  \"kind\": \"invariant\",\n"
            "  \"entity_key\": \"FooManager-main-queue-only\",\n"
            "  \"summary\": \"All writes to FooManager state must happen on the main queue; read APIs are thread-safe but writes are not.\",\n"
            "  \"tags\": [\"threading\", \"FooManager\"],\n"
            "  \"confidence\": 0.9\n"
            "}\n"
            "```"
        ),
        "parameters": {
            "entity_key": {"type": "string", "required": True, "description": "Identity: 'file::function' for function-level, 'file' for file-level, or free-form for cross-cutting rules (e.g. 'main-queue-only-FooManager')"},
            "summary": {"type": "string", "required": True, "description": "1-2 sentence learning. Describe behavior/contract/invariant — not a defect."},
            "kind": {"type": "string", "required": False, "description": "'summary' (default) | 'invariant'. Use 'invariant' for cross-cutting rules that span call sites."},
            "confidence": {"type": "number", "required": False, "description": "Float in [0.0, 1.0]. Default 0.8 if omitted."},
            "file_path": {"type": "string", "required": False, "description": "Repo-relative file path"},
            "function_name": {"type": "string", "required": False, "description": "Exact function name"},
            "checksum": {"type": "string", "required": False, "description": "Function source checksum — pass when the learning is tied to a specific source revision"},
            "behavior": {"type": "string", "required": False, "description": "Concrete, line-anchored behavior notes (e.g. 'LINE 42: allocates X per call, no pooling'). Merged into `details` for storage."},
            "details": {"type": "string", "required": False, "description": "Longer evidence / reasoning / context. If `behavior` is also provided, both are concatenated."},
            "tags": {"type": "array", "required": False, "description": "Free-form tags for later topic search (e.g. 'threading', 'json', 'lifecycle')", "items": {"type": "string"}},
            "reason": {"type": "string", "required": False, "description": "Why you're recording this"},
        },
        "aliases": {"filePath": "file_path", "name": "function_name"},
    },
}


def get_tool_definition(tool_name: str) -> Optional[Dict[str, Any]]:
    return TOOL_DEFINITIONS.get(tool_name)


def get_parameter_aliases(tool_name: str) -> Dict[str, str]:
    return TOOL_DEFINITIONS.get(tool_name, {}).get("aliases", {})


def get_tool_names() -> List[str]:
    return list(TOOL_DEFINITIONS.keys())


# ----------------------------------------------------------------------
# Pydantic model generation — one model per tool, built from TOOL_DEFINITIONS
# ----------------------------------------------------------------------

_PRIMITIVE_TYPES: Dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
}

# Pydantic error `type` → legacy-style, LLM-readable phrasing. Falls back to
# the raw pydantic message for anything not listed here.
_ERROR_TYPE_MESSAGES: Dict[str, str] = {
    "missing": "Missing required parameter: {loc}",
    "string_type": "Parameter '{loc}' must be a string",
    "int_type": "Parameter '{loc}' must be an integer",
    "int_parsing": "Parameter '{loc}' must be an integer",
    "float_type": "Parameter '{loc}' must be a number",
    "float_parsing": "Parameter '{loc}' must be a number",
    "bool_type": "Parameter '{loc}' must be a boolean",
    "bool_parsing": "Parameter '{loc}' must be a boolean",
    "list_type": "Parameter '{loc}' must be an array",
}


def _field_type(param_def: Dict[str, Any]) -> Any:
    """Map one TOOL_DEFINITIONS parameter entry to a Python/pydantic type."""
    if "enum" in param_def:
        return Literal[tuple(param_def["enum"])]  # type: ignore[valid-type]
    if param_def["type"] == "array":
        item_type = _PRIMITIVE_TYPES.get((param_def.get("items") or {}).get("type", "string"), str)
        return List[item_type]
    return _PRIMITIVE_TYPES.get(param_def["type"], Any)


def _build_tool_model(tool_name: str, tool_def: Dict[str, Any]) -> Type[BaseModel]:
    """Generate a pydantic model for one tool's arguments.

    Required-ness, primitive types, `enum` choices, and `default` values come
    straight from the parameter definition. Aliases (`aliases` in the tool
    definition) become `AliasChoices` on the canonical field so either name
    validates. Unknown keys are ignored (`extra="ignore"`) — `validate_tool_arguments`
    logs them at debug level.
    """
    aliases_by_canonical: Dict[str, List[str]] = {}
    for alias, canonical in tool_def.get("aliases", {}).items():
        aliases_by_canonical.setdefault(canonical, []).append(alias)

    fields: Dict[str, Tuple[Any, Any]] = {}
    for param_name, param_def in tool_def["parameters"].items():
        py_type = _field_type(param_def)
        required = param_def.get("required", False)
        default = ... if required else param_def.get("default", None)
        if not required:
            py_type = Optional[py_type]
        choices = AliasChoices(param_name, *aliases_by_canonical.get(param_name, []))
        fields[param_name] = (
            py_type,
            Field(default=default, validation_alias=choices, description=param_def.get("description", "")),
        )

    model_name = f"{tool_name[0].upper()}{tool_name[1:]}Args"
    return create_model(model_name, __config__=ConfigDict(extra="ignore"), **fields)


_TOOL_MODELS: Dict[str, Type[BaseModel]] = {
    name: _build_tool_model(name, definition) for name, definition in TOOL_DEFINITIONS.items()
}


def get_tool_model(tool_name: str) -> Optional[Type[BaseModel]]:
    """Return the generated pydantic model for `tool_name`, or `None` if unknown."""
    return _TOOL_MODELS.get(tool_name)


def _known_keys(tool_name: str) -> set[str]:
    tool_def = TOOL_DEFINITIONS.get(tool_name, {})
    keys = set(tool_def.get("parameters", {}))
    keys.update(tool_def.get("aliases", {}))
    return keys


def _describe_validation_error(exc: ValidationError) -> str:
    """Render a pydantic `ValidationError` as a short, LLM-readable message."""
    parts: List[str] = []
    for error in exc.errors():
        loc = ".".join(str(p) for p in error["loc"]) or "value"
        template = _ERROR_TYPE_MESSAGES.get(error["type"])
        parts.append(template.format(loc=loc) if template else f"Parameter '{loc}': {error['msg']}")
    return "; ".join(parts) if parts else str(exc)


def validate_tool_arguments(tool_name: str, params: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate and normalize a tool call's arguments against its generated model.

    Returns `(normalized_args, None)` on success — `normalized_args` is keyed
    by canonical parameter name with aliases already resolved and defaults
    applied. Returns `(None, message)` on failure, where `message` is a
    short, readable summary of the pydantic `ValidationError` meant to be fed
    back to the LLM so it can self-correct.

    Unknown keys are dropped by the model (`extra="ignore"`) but logged here
    at debug level so they stay visible without changing behavior.
    """
    model = _TOOL_MODELS.get(tool_name)
    if model is None:
        return None, f"Unknown tool: {tool_name}"

    if isinstance(params, dict):
        unknown = sorted(set(params) - _known_keys(tool_name))
        if unknown:
            logger.debug(f"[{tool_name}] Ignoring unknown parameter(s): {', '.join(unknown)}")

    try:
        instance = model.model_validate(params)
    except ValidationError as exc:
        return None, _describe_validation_error(exc)
    return instance.model_dump(exclude_none=True), None
