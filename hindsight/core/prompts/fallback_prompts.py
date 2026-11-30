"""
Centralized fallback prompt constants.

Used when markdown prompt files cannot be loaded.
Each constant is named after the prompt it substitutes.
"""

FALLBACK_CONTEXT_COLLECTION_SYSTEM = (
    "You are a context-gathering agent. "
    "Collect all code context needed to analyze the primary function. "
    "Output a JSON code collection."
)

FALLBACK_CONTEXT_COLLECTION_SHORT = (
    "You are a context-gathering agent. "
    "Collect all code context needed to analyze the primary function."
)

FALLBACK_ANALYSIS_FROM_CONTEXT_SYSTEM = (
    "You are a senior software engineer. "
    "Analyze the provided code and identify bugs and performance issues."
)

FALLBACK_ANALYSIS_FROM_CONTEXT_WITH_FORMAT = (
    "You are a senior software engineer. "
    "Analyze the provided code and identify bugs and performance issues. "
    "Return a JSON array of issues."
)

FALLBACK_FILE_SUMMARY_SYSTEM = (
    "You are a code analysis expert. Analyze the provided file and generate a "
    "2-3 line summary of what it does, its key components, and its role in the codebase. "
    "Use the available tools (readFile, runTerminalCmd, list_files) to understand "
    "the file before generating your summary."
)

FALLBACK_TRACE_SYSTEM = (
    "You are a senior software engineer analyzing callstack traces "
    "for performance optimization opportunities."
)

FALLBACK_PERF_SYSTEM = (
    "You are a performance engineer analyzing code for optimization opportunities."
)

FALLBACK_FILE_NAME_EXTRACTION_SYSTEM = (
    "You are a file name extraction assistant. "
    "Extract all file names from the given trace data and return them as a JSON array."
)

FALLBACK_TRACE_RELEVANCE_FILTER_SYSTEM = """\
You are a trace analysis issue relevance filter. Determine if an issue is relevant to the original callstack/trace.

Respond with JSON only: {"result": true} for relevant issues, {"result": false} for irrelevant issues.

An issue is RELEVANT if it:
1. Relates to functions in the original callstack
2. Affects the execution path shown in the trace
3. Could impact the behavior described in the callstack
4. Is directly connected to the trace context

An issue is IRRELEVANT if it:
1. Relates to unrelated functions not in the callstack
2. Is about general code quality unrelated to the trace
3. Affects code paths not involved in the trace execution"""


# ----------------------------------------------------------------------
# Iterative-runner nudges (llm/stages.py) — shown when a stage's output
# does not match its expected JSON shape. `{reason_block}` is filled by
# `fill_placeholders` with the validator's rejection reason, or left empty.
# ----------------------------------------------------------------------

FALLBACK_PRIMARY_FUNCTION = (
    'CRITICAL: Your previous response did not contain a valid context bundle.\n\n{reason_block}You MUST respond with ONLY a valid JSON OBJECT containing a `primary_function` key (a dict describing the function under analysis).\n\n### Required schema\n```json\n{\n  "primary_function": { "name": "string", "file_path": "string", "source": "string", "start_line": 0, "end_line": 0 },\n  "callees": [], "callers": [], "data_types": [], "constants_and_globals": [],\n  "collection_notes": []\n}\n```\n\nYour response MUST start with `{` and end with `}`. Return JSON ONLY — no markdown fences, no arrays, no prose.'
)

FALLBACK_CODE_ISSUES = (
    'CRITICAL: Your previous response did not contain a valid issues array.\n\n{reason_block}You MUST respond with ONLY a valid JSON ARRAY of issue objects. Each item must be a JSON OBJECT (dict), not a string. If no issues are found, return exactly `[]` — an empty array is a VALID answer.\n\n### Required schema (each item)\n```json\n{\n  "file_path": "string", "file_name": "string", "function_name": "string",\n  "line_number": "string", "severity": "string — high | medium | low",\n  "issue": "string", "description": "string", "suggestion": "string",\n  "category": "string", "issueType": "string"\n}\n```\n\n### CORRECT example (one issue)\n```json\n[{"file_path": "src/Cache.swift", "file_name": "Cache.swift", "function_name": "Cache.evict", "line_number": "82", "severity": "high", "issue": "Use-after-free on evicted entry", "description": "evict() returns the entry then deallocates it; the caller dereferences the returned pointer.", "suggestion": "Return a copy or extend the lifetime via a strong reference until the caller is done.", "category": "memory", "issueType": "memory"}]\n```\n\n### CORRECT example (no issues found)\n```json\n[]\n```\n\nYour response MUST start with `[` and end with `]`. Return JSON ONLY.'
)

FALLBACK_DIFF_CONTEXT = (
    'CRITICAL: Your previous response did not contain a valid diff context bundle.\n\n{reason_block}You MUST respond with ONLY a valid JSON OBJECT. The bundle MUST have a top-level `primary_function` key wrapping the diff\'s primary function metadata.\n\n### Required schema\n```json\n{\n  "schema_version": "1.0",\n  "primary_function": { "function_name": "string", "file_path": "string", "start_line": 0, "end_line": 0, "source": "string with +/-/space markers", "changed_lines": [{"line": 0, "marker": "+", "code": "string"}], "is_modified": true },\n  "callees": [], "callers": [], "data_types": [], "constants_and_globals": [],\n  "diff_context": { "total_lines_added": 0, "total_lines_removed": 0, "files_changed_in_diff": [] },\n  "collection_notes": []\n}\n```\n\nYour response MUST start with `{` and end with `}`. Return JSON ONLY.'
)

FALLBACK_DIFF_ISSUES = (
    'CRITICAL: Your previous response did not contain a valid diff issues array.\n\n{reason_block}You MUST respond with ONLY a valid JSON ARRAY of issue objects (dicts). Focus on issues in CHANGED lines (marked `+` in the diff). If no issues are found in the changed lines, return exactly `[]`.\n\n### Required schema (each item)\n```json\n{\n  "file_path": "string", "file_name": "string", "function_name": "string",\n  "line_number": "string (must reference a changed/`+` line)",\n  "severity": "string — high | medium | low",\n  "issue": "string", "description": "string", "suggestion": "string",\n  "category": "string", "issueType": "string"\n}\n```\n\nYour response MUST start with `[` and end with `]`. Return JSON ONLY.'
)

FALLBACK_TRACE_CONTEXT = (
    'CRITICAL: Your previous response did not contain a valid trace context bundle.\n\n{reason_block}You MUST respond with ONLY a valid JSON OBJECT containing a `call_path` key — a list of function-name strings ordered top-most caller → leaf.\n\n### Required schema\n```json\n{ "call_path": ["string", "string", "string"] }\n```\n\nYour response MUST start with `{` and end with `}`. Return JSON ONLY.'
)

FALLBACK_TRACE_ISSUES = (
    'CRITICAL: Your previous response did not contain a valid trace issues array.\n\n{reason_block}You MUST respond with ONLY a valid JSON ARRAY of trace-issue objects (dicts). If no issues are found, return exactly `[]`.\n\n### Required schema (each item)\n```json\n{\n  "function_name": "string", "file_path": "string", "line_number": "string",\n  "severity": "string — high | medium | low",\n  "issue": "string", "description": "string", "suggestion": "string",\n  "category": "string", "issueType": "string"\n}\n```\n\nYour response MUST start with `[` and end with `]`. Return JSON ONLY.'
)

FALLBACK_TRACE_VALIDATOR = (
    'CRITICAL: Your previous response did not contain a valid verdict.\n\n{reason_block}You MUST respond with ONLY a valid JSON OBJECT containing at minimum a boolean `valid`. Include `low_confidence: true` if you lack context to judge, plus a string `reason`.\n\n### Required schema\n```json\n{ "valid": true, "low_confidence": false, "reason": "string" }\n```\n\nYour response MUST start with `{` and end with `}`. Return JSON ONLY.'
)

FALLBACK_SPINDUMP_CONTEXT = (
    'CRITICAL: Your previous response did not contain a valid spindump context bundle.\n\n{reason_block}You MUST respond with ONLY a valid JSON OBJECT containing a `call_path` key — the heaviest root→leaf branch of the thread\'s frame tree, as a list of symbol-name strings ordered top-most caller → leaf.\n\n### Required schema\n```json\n{\n  "call_path": ["string", "string", "string"],\n  "hot_branch_samples": 0,\n  "functions": { "SymbolName": { "file_path": "string", "source": "string" } },\n  "collection_notes": ["string"]\n}\n```\n\nOnly `call_path` is required. If no frame in the thread maps to repo source, return the call path anyway and say so in `collection_notes` — an honest empty `functions` map is far better than invented file paths.\n\nYour response MUST start with `{` and end with `}`. Return JSON ONLY.'
)

FALLBACK_SPINDUMP_ISSUES = (
    'CRITICAL: Your previous response did not contain a valid spindump issues array.\n\n{reason_block}You MUST respond with ONLY a valid JSON ARRAY of issue objects (dicts).\n\n**Returning `[]` is the CORRECT answer for an idle or blameless thread.** Most threads in a spindump are parked waiting for their next event; do not invent a finding to avoid an empty array.\n\n### Required schema (each item)\n```json\n{\n  "functionName": "string — the symbol the finding is about",\n  "file": "string — filename", "file_path": "string", "line": "string",\n  "severity": "string — critical | high | medium | low",\n  "analysisType": "string — thread_optimization | function_optimization",\n  "issue": "string", "description": "string", "suggestion": "string",\n  "evidence": "string — frames and sample counts the finding rests on",\n  "category": "string — performance | memoryManagement | concurrency | resourceManagement",\n  "issueType": "string — e.g. main-thread-blocking | sync-ipc | polling | priority-inversion"\n}\n```\n\n`category` MUST be one of the four values above — findings with any other category are discarded downstream.\n\n### CORRECT example (no issues found)\n```json\n[]\n```\n\nYour response MUST start with `[` and end with `]`. Return JSON ONLY.'
)

FALLBACK_SPINDUMP_VALIDATOR = (
    'CRITICAL: Your previous response did not contain a valid verdict.\n\n{reason_block}You MUST respond with ONLY a valid JSON OBJECT containing at minimum a boolean `valid`. Set `valid: false` when the finding\'s only evidence is a system-framework frame with no product code in the stack. Include `low_confidence: true` if you lack the context to judge, plus a string `reason`.\n\n### Required schema\n```json\n{ "valid": true, "low_confidence": false, "reason": "string" }\n```\n\nYour response MUST start with `{` and end with `}`. Return JSON ONLY.'
)

FALLBACK_PERF_CONTEXT = (
    'CRITICAL: Your previous response did not contain a valid performance context bundle.\n\n{reason_block}You MUST respond with ONLY a valid JSON OBJECT including `call_path` (list of function names) AND `functions` (map keyed by name).\n\n### Required schema\n```json\n{\n  "call_path": ["FuncA", "FuncB"],\n  "functions": { "FuncA": { "body": "string", "file": "string", "line": 0 } }\n}\n```\n\nYour response MUST start with `{` and end with `}`. Return JSON ONLY.'
)

FALLBACK_PERF_ISSUES = (
    'CRITICAL: Your previous response did not contain a valid performance issues array.\n\n{reason_block}You MUST respond with ONLY a valid JSON ARRAY of performance-issue objects (dicts). If no performance issues are found, return exactly `[]`.\n\n### Required schema (each item)\n```json\n{\n  "file_path": "string", "function_name": "string", "line_number": "string",\n  "severity": "string — high | medium | low",\n  "issue": "string", "description": "string", "suggestion": "string",\n  "category": "string — e.g. allocation | io | sync | loop | cache",\n  "issueType": "string"\n}\n```\n\nYour response MUST start with `[` and end with `]`. Return JSON ONLY.'
)

FALLBACK_TRIVIAL_VERDICT = (
    'CRITICAL: Your previous response did not contain a valid verdict.\n\n{reason_block}Respond with ONLY a JSON OBJECT containing a boolean `result`. `true` → issue is TRIVIAL (filter out); `false` → keep it.\n\n```json\n{ "result": true }\n```\n\nYour response MUST start with `{` and end with `}`. Return JSON ONLY.'
)

FALLBACK_RESPONSE_CHALLENGER_VERDICT = (
    'CRITICAL: Your previous response did not contain a valid verdict.\n\n{reason_block}Respond with ONLY a JSON OBJECT with a boolean `result` and a string `reason`. `result: true` → filter out (false positive). `result: false` → keep the issue.\n\n```json\n{ "result": true, "reason": "string — brief justification" }\n```\n\nYour response MUST start with `{` and end with `}`. Return JSON ONLY.'
)

FALLBACK_FILE_SUMMARY_RESULT = (
    'CRITICAL: Your previous response did not contain a valid summary.\n\n{reason_block}You MUST respond with ONLY a JSON OBJECT containing a `summary` key whose value is a 2-3 line string describing what the file does.\n\n```json\n{ "summary": "string — 2-3 line description" }\n```\n\nYour response MUST start with `{` and end with `}`. Return JSON ONLY — no markdown fences, no prose, no tool calls.'
)

FALLBACK_CALL_TREE_CONTEXT = (
    'CRITICAL: Your previous response did not contain a valid context summary.\n\n{reason_block}You MUST respond with ONLY a valid JSON OBJECT containing an `additional_context` key whose value is an ENGLISH prose description (a few short paragraphs) of the reusable facts you gathered: data-type definitions, values/meaning of key constants, behavior of any stubbed functions, and cross-cutting invariants (threading, ownership, lifecycle, ordering). Do NOT list bug findings. An empty string is valid if the tree already contained everything.\n\n### Required schema\n```json\n{ "additional_context": "string — plain-English description; refer to real types, functions, files, and line numbers" }\n```\n\nYour response MUST start with `{` and end with `}`. Return JSON ONLY — no markdown, no prose outside the JSON.'
)


# ----------------------------------------------------------------------
# Response challenger user prompt (issue_filter/response_challenger.py) —
# used only when the `responseChallengerUserPrompt(NoContent).md` files
# cannot be loaded.
# ----------------------------------------------------------------------

FALLBACK_CHALLENGER_USER_PROMPT_WITH_CONTENT = (
    "Please analyze this code issue and determine if it's worth pursuing.\n\n"
    "The source code has been provided below for your analysis. You do NOT need to use "
    "tools to read the file - the relevant code is already included.\n\n"
    "{context_section}\n\n"
    "ISSUE DETAILS:\n"
    "{issue_details_json}\n\n"
    "FILE LOCATION:\n"
    "- File: {file_path}\n"
    "- Line: {line_number}\n\n"
    "Respond with JSON format:\n"
    "- To filter out the issue: {\"result\": true, \"reason\": \"...\"}\n"
    "- To keep the issue: {\"result\": false, \"reason\": \"...\"}"
)

FALLBACK_CHALLENGER_USER_PROMPT_NO_CONTENT = (
    "Please analyze this code issue and determine if it's worth pursuing.\n\n"
    "IMPORTANT: You must use the available tools to read the actual source code before making "
    "your decision. The file path and line number are provided below.\n\n"
    "{context_section}\n\n"
    "ISSUE DETAILS:\n"
    "{issue_details_json}\n\n"
    "FILE LOCATION:\n"
    "- File: {file_path}\n"
    "- Line: {line_number}\n\n"
    "Respond with JSON format:\n"
    "- To filter out the issue: {\"result\": true, \"reason\": \"...\"}\n"
    "- To keep the issue: {\"result\": false, \"reason\": \"...\"}"
)
