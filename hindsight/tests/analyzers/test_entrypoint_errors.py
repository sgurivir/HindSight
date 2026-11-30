"""Tests for Phase 8.5: analyzer entry-point library methods raise typed
exceptions instead of calling `sys.exit()`.

`CodeAnalysisRunner.run`, `_run_generate_from_text_file`,
`TraceAnalysisRunner.run`, and `DataFlowAnalysisRunner.run` used to call
`sys.exit(1)` directly on user-facing errors. That bypasses `except Exception`
handlers and would kill a worker outright in a future service context. They
now raise a `HindsightError` subclass; only the corresponding `main()`
converts it into a process exit code. See
docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md, Phase 8.5.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from hindsight.analyzers.code_analyzer import (
    CodeAnalysisRunner,
    _run_generate_from_text_file,
    main as code_analyzer_main,
)
from hindsight.analyzers.data_flow_analyzer import DataFlowAnalysisRunner
from hindsight.analyzers.entrypoint_errors import AnalyzerResultError
from hindsight.analyzers.trace_analyzer import TraceAnalysisRunner
from hindsight.core.exceptions import (
    AnalysisError,
    ConfigurationError,
    FileReadError,
    HindsightError,
    JSONParseError,
)

# ---------------------------------------------------------------------------
# CodeAnalysisRunner.run
# ---------------------------------------------------------------------------


def test_run_raises_configuration_error_when_function_filter_missing():
    runner = CodeAnalysisRunner()
    with pytest.raises(ConfigurationError):
        runner.run(
            config_dict={},
            repo_path="/tmp/repo",
            out_dir="/tmp/out",
            analysys_type="recently_modified_files",
            function_filter=None,
        )


def test_run_raises_file_read_error_when_function_filter_file_missing(tmp_path):
    runner = CodeAnalysisRunner()
    missing = tmp_path / "does_not_exist.json"
    with pytest.raises(FileReadError):
        runner.run(
            config_dict={},
            repo_path="/tmp/repo",
            out_dir="/tmp/out",
            analysys_type="recently_modified_files",
            function_filter=str(missing),
        )


def test_run_raises_configuration_error_for_invalid_json_structure(tmp_path):
    runner = CodeAnalysisRunner()
    filter_path = tmp_path / "filter.json"
    filter_path.write_text(json.dumps({"not_functions_modified": {}}))
    with pytest.raises(ConfigurationError):
        runner.run(
            config_dict={},
            repo_path="/tmp/repo",
            out_dir="/tmp/out",
            analysys_type="recently_modified_files",
            function_filter=str(filter_path),
        )


def test_run_raises_json_parse_error_for_malformed_json(tmp_path):
    runner = CodeAnalysisRunner()
    filter_path = tmp_path / "filter.json"
    filter_path.write_text("{not valid json")
    with pytest.raises(JSONParseError):
        runner.run(
            config_dict={},
            repo_path="/tmp/repo",
            out_dir="/tmp/out",
            analysys_type="recently_modified_files",
            function_filter=str(filter_path),
        )


def test_run_wraps_unexpected_internal_error_instead_of_exiting(monkeypatch):
    runner = CodeAnalysisRunner()
    monkeypatch.setattr(
        runner, "_start_sleep_prevention",
        lambda: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    with pytest.raises(AnalyzerResultError) as exc_info:
        runner.run(config_dict={}, repo_path="/tmp/repo", out_dir="/tmp/out")
    assert "boom" in str(exc_info.value)


# ---------------------------------------------------------------------------
# _run_generate_from_text_file
# ---------------------------------------------------------------------------


class _Args:
    def __init__(self, **kwargs):
        self.generate_report_from_existing_issues = False
        self.generate_from_text_file = None
        self.text_file_project_name = None
        self.text_file_output = None
        self.repo = "/tmp/repo"
        self.__dict__.update(kwargs)


def test_generate_from_text_file_raises_configuration_error_for_mutually_exclusive_flags():
    args = _Args(generate_report_from_existing_issues=True, generate_from_text_file="x.txt")
    with pytest.raises(ConfigurationError):
        _run_generate_from_text_file(args)


def test_generate_from_text_file_raises_file_read_error_for_missing_file(tmp_path):
    args = _Args(generate_from_text_file=str(tmp_path / "missing.txt"))
    with pytest.raises(FileReadError):
        _run_generate_from_text_file(args)


def test_generate_from_text_file_raises_analysis_error_when_no_issues_found(tmp_path):
    empty_file = tmp_path / "empty.txt"
    empty_file.write_text("")
    args = _Args(generate_from_text_file=str(empty_file))
    with pytest.raises(AnalysisError):
        _run_generate_from_text_file(args)


# ---------------------------------------------------------------------------
# main() maps the typed exceptions to the historical exit code (1)
# ---------------------------------------------------------------------------


def test_code_analyzer_main_exits_1_on_missing_text_file(monkeypatch, tmp_path):
    missing = tmp_path / "missing.txt"
    monkeypatch.setattr(
        "sys.argv",
        ["code_analyzer", "--repo", str(tmp_path), "--generate-from-text-file", str(missing)],
    )
    with pytest.raises(SystemExit) as exc_info:
        code_analyzer_main()
    assert exc_info.value.code == 1


# ---------------------------------------------------------------------------
# TraceAnalysisRunner.run / DataFlowAnalysisRunner.run: unexpected errors
# raise instead of calling sys.exit().
# ---------------------------------------------------------------------------


def test_trace_runner_run_raises_instead_of_exiting(monkeypatch):
    runner = TraceAnalysisRunner()
    monkeypatch.setattr(
        runner, "_start_sleep_prevention",
        lambda: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    with pytest.raises(AnalyzerResultError) as exc_info:
        runner.run(config_file="c.json", repo_path="/tmp/repo", hotspot_file="h.json", out_dir="/tmp/out")
    assert "boom" in str(exc_info.value)


def test_data_flow_runner_run_raises_instead_of_exiting(monkeypatch):
    runner = DataFlowAnalysisRunner()
    monkeypatch.setattr(
        runner, "_start_sleep_prevention",
        lambda: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    with pytest.raises(AnalysisError) as exc_info:
        runner.run(config_dict={}, repo_path="/tmp/repo", out_dir="/tmp/out")
    assert "boom" in str(exc_info.value)


# ---------------------------------------------------------------------------
# AST guard: no `sys.exit()` call outside a function named `main` in the
# analyzer entry-point modules touched by Phase 8.5.
# ---------------------------------------------------------------------------

ENTRYPOINT_MODULES = [
    "hindsight/analyzers/code_analyzer.py",
    "hindsight/analyzers/trace_analyzer.py",
    "hindsight/analyzers/data_flow_analyzer.py",
    "hindsight/diff_analyzers/git_simple_diff_analyzer.py",
]

REPO_ROOT = Path(__file__).resolve().parents[3]


def _sys_exit_calls_outside_main(path: Path):
    tree = ast.parse(path.read_text(), filename=str(path))
    offenders = []

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.stack = []

        def visit_FunctionDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            is_sys_exit = (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "exit"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "sys"
            )
            if is_sys_exit and (not self.stack or self.stack[-1] != "main"):
                offenders.append(node.lineno)
            self.generic_visit(node)

    Visitor().visit(tree)
    return offenders


@pytest.mark.parametrize("relative_path", ENTRYPOINT_MODULES)
def test_no_sys_exit_outside_main(relative_path):
    path = REPO_ROOT / relative_path
    offenders = _sys_exit_calls_outside_main(path)
    assert offenders == [], f"sys.exit() outside main() in {relative_path} at lines {offenders}"
