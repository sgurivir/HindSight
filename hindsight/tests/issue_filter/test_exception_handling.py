"""Phase 8.7 of docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md: final-stop
exception handlers in the issue-filter stages keep the traceback
(`logger.exception` / `exc_info=True`) instead of a bare message.

Each test forces the handler's `except Exception` branch and asserts the
resulting log record carries `exc_info`.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from hindsight.issue_filter.category_filter import CategoryBasedFilter
from hindsight.issue_filter.llm_filter import LLMBasedFilter
from hindsight.issue_filter.non_actionable_issue_filter import NonActionableIssueFilter
from hindsight.issue_filter.response_challenger import LLMResponseChallenger


def _boom(*_a, **_k):
    raise OSError("disk full")


def test_category_filter_directory_setup_failure_keeps_traceback(tmp_path, caplog):
    with patch("os.makedirs", side_effect=_boom):
        with caplog.at_level("ERROR"):
            filt = CategoryBasedFilter(dropped_issues_dir=str(tmp_path / "dropped"))

    assert filt.dropped_issues_dir is None
    assert any(r.exc_info is not None for r in caplog.records)


def test_llm_filter_directory_setup_failure_keeps_traceback(tmp_path, caplog):
    with patch("os.makedirs", side_effect=_boom):
        with caplog.at_level("ERROR"):
            filt = LLMBasedFilter(api_key="dummy-key", config={}, dropped_issues_dir=str(tmp_path / "dropped"))

    assert filt.dropped_issues_dir is None
    assert any(r.exc_info is not None for r in caplog.records)


def test_non_actionable_filter_directory_setup_failure_keeps_traceback(tmp_path, caplog):
    with patch("os.makedirs", side_effect=_boom):
        with caplog.at_level("ERROR"):
            filt = NonActionableIssueFilter(dropped_issues_dir=str(tmp_path / "dropped"))

    assert filt.dropped_issues_dir is None
    assert any(r.exc_info is not None for r in caplog.records)


def test_response_challenger_directory_setup_failure_keeps_traceback(tmp_path, caplog):
    with patch("os.makedirs", side_effect=_boom):
        with caplog.at_level("ERROR"):
            challenger = LLMResponseChallenger(
                api_key="dummy-key", config={}, dropped_issues_dir=str(tmp_path / "dropped")
            )

    assert challenger.dropped_issues_dir is None
    assert any(r.exc_info is not None for r in caplog.records)


def test_llm_filter_save_dropped_issue_failure_keeps_traceback(tmp_path, caplog):
    filt = LLMBasedFilter(api_key="dummy-key", config={}, dropped_issues_dir=str(tmp_path))

    with patch("builtins.open", side_effect=_boom):
        with caplog.at_level("ERROR"):
            filt._save_dropped_issue({"issue": "x"})

    assert any(r.exc_info is not None for r in caplog.records)


def test_response_challenger_tool_registry_failure_keeps_traceback(tmp_path, caplog):
    class _BoomFileContentProvider:
        def get_file_content(self, _path):
            return None

    challenger = LLMResponseChallenger(
        api_key="dummy-key",
        config={},
        dropped_issues_dir=str(tmp_path),
        file_content_provider=_BoomFileContentProvider(),
    )

    with patch("hindsight.llm.tools.build_default_registry", side_effect=_boom):
        with caplog.at_level("WARNING"):
            tools, supported_tools = challenger._build_challenge_tools()

    assert tools is None
    assert supported_tools == []
    assert any(r.exc_info is not None for r in caplog.records)
