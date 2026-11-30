"""Byte-identical snapshot tests for prompts moved out of Python code.

Each fixture under `fixtures/` was captured from the pre-move implementation
with fixed inputs. These tests render the same inputs through the current,
`.md`-backed implementation and assert the output has not changed.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from hindsight.core.prompts.prompt_builder import PromptBuilder
from hindsight.core.prompts.prompt_files import render_prompt_file
from hindsight.issue_filter.response_challenger import LLMResponseChallenger
from hindsight.llm import stages
from hindsight.orchestration.pipeline_diff import DiffPipeline

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _read_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def _diff_context_prompt_data() -> dict:
    return {
        "function": "MyClass.doWork",
        "file_path": "Sources/MyClass.swift",
        "code": "func doWork() {\n    print(1)\n}",
        "changed_lines": [10, 11, 12],
        "affected_reason": "modified",
        "data_types_used": ["Widget", "Gadget"],
        "constants_used": {"MAX_RETRIES": "3", "TIMEOUT": "30.0"},
        "invoked_functions": [
            {
                "name": "helper",
                "file": "Sources/Helper.swift",
                "start": 5,
                "end": 9,
                "is_modified": True,
                "code": "func helper() {}",
            },
            {
                "name": "util",
                "file": "Sources/Util.swift",
                "start": 1,
                "end": 3,
                "is_modified": False,
                "code": "",
            },
        ],
        "invoking_functions": [
            {
                "name": "caller",
                "file": "Sources/Caller.swift",
                "start": 20,
                "end": 25,
                "is_modified": False,
                "code": "func caller() { doWork() }",
            },
        ],
        "diff_context": {
            "all_changed_files": ["Sources/MyClass.swift", "Sources/Helper.swift"],
        },
    }


def test_diff_context_user_message_byte_identical():
    bodies_single = [
        {"file": "Sources/Widget.swift", "start_line": 1, "end_line": 5, "code": "struct Widget {}"}
    ]
    bodies_multi = [
        {"file": "Sources/Gadget.swift", "start_line": 1, "end_line": 3, "code": "struct Gadget {}"},
        {"file": "Sources/Gadget2.swift", "start_line": 10, "end_line": 12, "code": None},
    ]

    def fake_lookup(name, merged):
        return bodies_single if name == "Widget" else bodies_multi

    with (
        patch(
            "hindsight.core.prompts.prompt_builder.PromptBuilder._load_merged_data_types_data",
            return_value={},
        ),
        patch(
            "hindsight.core.prompts.prompt_builder.PromptBuilder._lookup_data_type_bodies",
            side_effect=fake_lookup,
        ),
    ):
        rendered = DiffPipeline._build_function_user_message(_diff_context_prompt_data())

    assert rendered == _read_fixture("diff_context_user_message.txt")


def test_diff_analysis_user_message_byte_identical():
    function_name = "MyClass.doWork"
    file_path = "Sources/MyClass.swift"
    bundle = {"primary_function": {"function_name": function_name}, "callees": []}

    rendered = render_prompt_file(
        "diffAnalysisUser.md",
        function_name=function_name,
        file_path=file_path,
        bundle_json=json.dumps(bundle, indent=2, ensure_ascii=False),
    )

    assert rendered == _read_fixture("diff_analysis_user_message.txt")


def test_response_challenger_fallback_user_prompts_byte_identical():
    challenger = LLMResponseChallenger.__new__(LLMResponseChallenger)
    challenger.file_content_provider = None
    challenger.logger = __import__("logging").getLogger("test_prompt_snapshots")

    with patch("hindsight.issue_filter.response_challenger._load_prompt_template", return_value=None):
        with_content = LLMResponseChallenger._build_challenger_user_prompt(
            challenger,
            issue={"issue": "x", "file_path": "a.py", "line_number": "1"},
            function_context="some code",
            trace_context=None,
            supported_tools=[],
        )
        no_content = LLMResponseChallenger._build_challenger_user_prompt(
            challenger,
            issue={"issue": "x", "file_path": "a.py", "line_number": "1"},
            function_context=None,
            trace_context=None,
            supported_tools=["readFile"],
        )

    assert with_content == _read_fixture("response_challenger_fallback_with_content.txt")
    assert no_content == _read_fixture("response_challenger_fallback_no_content.txt")


def test_iteration_nudges_byte_identical():
    final_nudge = _read_fixture("final_iteration_nudge.txt")
    soft_reminder = _read_fixture("soft_reminder_nudge.txt")

    from hindsight.llm import iterate

    assert iterate._FINAL_ITERATION_NUDGE == final_nudge
    assert iterate._SOFT_REMINDER_NUDGE == soft_reminder


def test_stage_fallback_guidance_byte_identical():
    cases = {
        stages._fallback_primary_function: "fallback_primary_function.txt",
        stages._fallback_code_issues: "fallback_code_issues.txt",
        stages._fallback_diff_context: "fallback_diff_context.txt",
        stages._fallback_diff_issues: "fallback_diff_issues.txt",
        stages._fallback_trace_context: "fallback_trace_context.txt",
        stages._fallback_trace_issues: "fallback_trace_issues.txt",
        stages._fallback_validator: "fallback_trace_validator.txt",
        stages._fallback_spindump_context: "fallback_spindump_context.txt",
        stages._fallback_spindump_issues: "fallback_spindump_issues.txt",
        stages._fallback_spindump_validator: "fallback_spindump_validator.txt",
        stages._fallback_perf_context: "fallback_perf_context.txt",
        stages._fallback_perf_issues: "fallback_perf_issues.txt",
        stages._fallback_trivial: "fallback_trivial.txt",
        stages._fallback_response_challenger: "fallback_response_challenger.txt",
        stages._fallback_file_summary: "fallback_file_summary.txt",
        stages._fallback_call_tree_context: "fallback_call_tree_context.txt",
    }
    for fn, fixture_name in cases.items():
        assert fn(None) == _read_fixture(fixture_name), fixture_name


def test_call_tree_analysis_user_message_byte_identical():
    tree_dict = {
        "root": {"function": "main", "file": "src/main.swift"},
        "stats": {"node_count": 5},
    }
    _, user_prompt = PromptBuilder.build_call_tree_prompt(tree_dict)
    assert user_prompt == _read_fixture("call_tree_analysis_user_message.txt")


def test_diff_call_tree_analysis_user_message_byte_identical():
    tree_dict = {
        "root": {"function": "main", "file": "src/main.swift"},
        "stats": {"node_count": 5},
    }
    diff_context = {"all_changed_files": ["a.swift", "b.swift"]}
    _, user_prompt = PromptBuilder.build_diff_call_tree_prompt(tree_dict, diff_context)
    assert user_prompt == _read_fixture("diff_call_tree_analysis_user_message.txt")
