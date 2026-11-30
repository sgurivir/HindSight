"""
Snapshot tests for the sink-classification prompts (Phase 5 of the remediation
plan: `_SINK_CATEGORIES_DESCRIPTION`, `_BATCH_SYSTEM_PROMPT` and
`_SINGLE_SYSTEM_PROMPT_PREFIX` moved from `analyzers/sink_analyzer.py` into
`core/prompts/data_flow/sink*.md`).

The fixtures under `fixtures/sink_*.txt` were captured from the rendered
output of `SinkAnalyzer._build_*_prompt` before the move, for a fixed batch
and a fixed function name. These tests assert the prompt builders in
`analyzers/data_flow/sink_prompts.py` still produce byte-identical text.
"""

from pathlib import Path

from hindsight.analyzers.data_flow import sink_prompts

FIXTURES_DIR = Path(__file__).parent / "fixtures"

_BATCH = [
    {"id": "abc12345", "function_name": "doThing", "body": "int doThing() { return 1; }"},
    {"id": "def67890", "function_name": "writeFile", "body": 'void writeFile(char *p) { fopen(p, "w"); }'},
]
_TOOL_DESCRIPTIONS = "TOOL_DESCRIPTIONS_PLACEHOLDER"
_FUNCTION_NAME = "doThing"


def _fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def test_batch_system_prompt_byte_identical():
    assert sink_prompts.batch_system_prompt() == _fixture("sink_batch_system_prompt.txt")


def test_batch_user_prompt_byte_identical():
    assert sink_prompts.batch_user_prompt(_BATCH) == _fixture("sink_batch_user_prompt.txt")


def test_single_system_prompt_byte_identical():
    assert (
        sink_prompts.single_system_prompt(_TOOL_DESCRIPTIONS)
        == _fixture("sink_single_system_prompt.txt")
    )


def test_single_user_prompt_byte_identical():
    assert sink_prompts.single_user_prompt(_FUNCTION_NAME) == _fixture("sink_single_user_prompt.txt")
