"""Tests for Phase 8.4 / 8.9 fixes in `git_simple_diff_analyzer.py`:

- `generate_diff`'s `subprocess.run` calls pass a `timeout=`, and
  `subprocess.TimeoutExpired` / `CalledProcessError` are converted to
  `GitOperationError` (with the original exception chained via `raise ... from`).
- `_expand_diff_context_with_ast` cleans up its temp files even when the
  expansion call raises (previously two separate `os.unlink` calls in one
  `try`/`except OSError: pass`, so a failure on the first silently skipped
  the second).

No real `git` subprocess calls are made: `subprocess.run` is monkeypatched,
and the `.git` marker directory needed by `BaseDiffAnalyzer.__init__` is
created directly rather than running `git init`.
"""

from __future__ import annotations

import os
import subprocess

import pytest

from hindsight.core.exceptions import GitOperationError
from hindsight.diff_analyzers.git_simple_diff_analyzer import (
    GIT_COMMAND_TIMEOUT_SECONDS,
    GitSimpleCommitAnalyzer,
)
import hindsight.diff_analyzers.git_simple_diff_analyzer as git_simple_diff_analyzer_module


@pytest.fixture
def analyzer(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    return GitSimpleCommitAnalyzer(
        repo_dir=str(repo),
        config={},
        out_dir=str(tmp_path / "out"),
        c1="aaaaaaa",
        c2="bbbbbbb",
    )


def _fake_completed_process(stdout=""):
    return subprocess.CompletedProcess(args=["git"], returncode=0, stdout=stdout, stderr="")


def test_generate_diff_passes_timeout_to_subprocess_run(monkeypatch, analyzer, tmp_path):
    calls = []

    def fake_run(*args, **kwargs):
        calls.append(kwargs)
        return _fake_completed_process()

    monkeypatch.setattr(git_simple_diff_analyzer_module.subprocess, "run", fake_run)
    analyzer.generate_diff(str(tmp_path / "out.diff"))

    assert len(calls) == 2
    for kwargs in calls:
        assert kwargs["timeout"] == GIT_COMMAND_TIMEOUT_SECONDS


def test_generate_diff_wraps_timeout_expired_as_git_operation_error(monkeypatch, analyzer, tmp_path):
    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="git diff", timeout=GIT_COMMAND_TIMEOUT_SECONDS)

    monkeypatch.setattr(git_simple_diff_analyzer_module.subprocess, "run", fake_run)

    with pytest.raises(GitOperationError) as exc_info:
        analyzer.generate_diff(str(tmp_path / "out.diff"))
    assert isinstance(exc_info.value.__cause__, subprocess.TimeoutExpired)


def test_generate_diff_wraps_called_process_error_as_git_operation_error(monkeypatch, analyzer, tmp_path):
    def fake_run(*args, **kwargs):
        raise subprocess.CalledProcessError(returncode=128, cmd="git diff")

    monkeypatch.setattr(git_simple_diff_analyzer_module.subprocess, "run", fake_run)

    with pytest.raises(GitOperationError) as exc_info:
        analyzer.generate_diff(str(tmp_path / "out.diff"))
    assert isinstance(exc_info.value.__cause__, subprocess.CalledProcessError)


def test_expand_diff_context_removes_temp_files_when_expansion_raises(monkeypatch, analyzer):
    analyzer.context_provider = object()  # truthy: skip the "no AST context" early return
    monkeypatch.setattr(analyzer, "_get_merged_functions_path", lambda: "/tmp/merged_functions.json")
    monkeypatch.setattr(analyzer, "get_file_content_provider", lambda: object())

    captured_temp_dir = {}

    def failing_expand(*, repo_path, file_content_provider, diff_file_path, merged_functions_path, output_file_path):
        captured_temp_dir["path"] = os.path.dirname(diff_file_path)
        assert os.path.exists(diff_file_path)
        raise RuntimeError("expansion blew up")

    monkeypatch.setattr(
        "hindsight.utils.diff_enhancement_util.DiffContextExpander.expand_diff_with_function_context",
        staticmethod(failing_expand),
    )

    result = analyzer._expand_diff_context_with_ast("original diff content")

    # The method is fault-tolerant: it falls back to the original diff content...
    assert result == "original diff content"
    # ...and the temp directory used for the two intermediate files is gone,
    # even though `expand_diff_with_function_context` raised mid-way through.
    assert captured_temp_dir["path"]
    assert not os.path.exists(captured_temp_dir["path"])


def test_expand_diff_context_removes_temp_files_on_success(monkeypatch, analyzer):
    analyzer.context_provider = object()
    monkeypatch.setattr(analyzer, "_get_merged_functions_path", lambda: "/tmp/merged_functions.json")
    monkeypatch.setattr(analyzer, "get_file_content_provider", lambda: object())

    captured_temp_dir = {}

    def successful_expand(*, repo_path, file_content_provider, diff_file_path, merged_functions_path, output_file_path):
        captured_temp_dir["path"] = os.path.dirname(diff_file_path)
        with open(output_file_path, "w", encoding="utf-8") as f:
            f.write("expanded diff")
        return True

    monkeypatch.setattr(
        "hindsight.utils.diff_enhancement_util.DiffContextExpander.expand_diff_with_function_context",
        staticmethod(successful_expand),
    )

    result = analyzer._expand_diff_context_with_ast("original diff content")

    assert result == "expanded diff"
    assert not os.path.exists(captured_temp_dir["path"])
