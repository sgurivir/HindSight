#!/usr/bin/env python3
"""
Tests for hindsight.diff_analyzers.base_diff_analyzer.

Covers the Phase 8.4 fix: every git `subprocess.run` call in
`BaseDiffAnalyzer` passes a `timeout=`, and `subprocess.CalledProcessError` /
`subprocess.TimeoutExpired` are converted to `GitOperationError` with the
original exception chained via `raise ... from exc`.
"""

from __future__ import annotations

import os
import subprocess

import pytest

import hindsight.diff_analyzers.base_diff_analyzer as base_diff_analyzer_module
from hindsight.core.exceptions import GitOperationError
from hindsight.diff_analyzers.base_diff_analyzer import (
    DEFAULT_GIT_TIMEOUT_SECONDS,
    BaseDiffAnalyzer,
)


class ConcreteDiffAnalyzer(BaseDiffAnalyzer):
    """Minimal concrete subclass — `run_analysis` is irrelevant to these tests."""

    def run_analysis(self) -> str:
        return ""


def _run_git(args, cwd, env=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env)


def _commit_all(repo, message, env):
    """Commit via plumbing (`write-tree` / `commit-tree`) — the `git commit`
    porcelain is unreliable in this sandbox (hangs on some hook/editor path)."""
    _run_git(["add", "."], repo, env=env)
    tree = subprocess.run(
        ["git", "write-tree"], cwd=repo, capture_output=True, text=True, check=True, env=env
    ).stdout.strip()
    parent_args = []
    head = subprocess.run(
        ["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=repo, capture_output=True, text=True, env=env
    )
    if head.returncode == 0:
        parent_args = ["-p", head.stdout.strip()]
    commit = subprocess.run(
        ["git", "commit-tree", tree, *parent_args, "-m", message],
        cwd=repo, capture_output=True, text=True, check=True, env=env,
    ).stdout.strip()
    _run_git(["update-ref", "refs/heads/main", commit], repo, env=env)
    _run_git(["symbolic-ref", "HEAD", "refs/heads/main"], repo, env=env)
    return commit


@pytest.fixture
def git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    _run_git(["init", "-q"], repo, env=env)
    (repo / "a.txt").write_text("one\n")
    _commit_all(repo, "first", env)
    (repo / "a.txt").write_text("two\n")
    _commit_all(repo, "second", env)
    return repo


@pytest.fixture
def analyzer(git_repo, tmp_path):
    return ConcreteDiffAnalyzer(
        repo_dir=str(git_repo),
        config={},
        out_dir=str(tmp_path / "out"),
    )


def _spy_on_subprocess_run(monkeypatch):
    """Wrap the real `subprocess.run` and record every call's kwargs."""
    calls = []
    original_run = subprocess.run

    def spy(*args, **kwargs):
        calls.append(kwargs)
        return original_run(*args, **kwargs)

    monkeypatch.setattr(base_diff_analyzer_module.subprocess, "run", spy)
    return calls


def test_default_git_timeout_is_used(analyzer):
    assert analyzer._git_timeout_seconds == DEFAULT_GIT_TIMEOUT_SECONDS


def test_custom_git_timeout_is_stored(git_repo, tmp_path):
    analyzer = ConcreteDiffAnalyzer(
        repo_dir=str(git_repo), config={}, out_dir=str(tmp_path / "out"),
        git_timeout_seconds=5,
    )
    assert analyzer._git_timeout_seconds == 5


def test_setup_repository_passes_timeout(analyzer, monkeypatch):
    # Force the subprocess fallback path (used when GitPython is unavailable).
    analyzer.git_repo = None
    calls = _spy_on_subprocess_run(monkeypatch)
    analyzer.setup_repository()
    assert calls, "expected at least one subprocess.run call"
    assert all(c.get("timeout") == DEFAULT_GIT_TIMEOUT_SECONDS for c in calls)


def test_find_parent_commit_passes_timeout(analyzer, monkeypatch):
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=analyzer.repo_checkout_dir,
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    calls = _spy_on_subprocess_run(monkeypatch)
    parent = analyzer.find_parent_commit(head)
    assert parent
    assert calls[-1].get("timeout") == DEFAULT_GIT_TIMEOUT_SECONDS


def test_get_commit_timestamp_passes_timeout(analyzer, monkeypatch):
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=analyzer.repo_checkout_dir,
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    calls = _spy_on_subprocess_run(monkeypatch)
    timestamp = analyzer.get_commit_timestamp(head)
    assert isinstance(timestamp, int)
    assert calls[-1].get("timeout") == DEFAULT_GIT_TIMEOUT_SECONDS


def test_resolve_branch_to_commit_passes_timeout(analyzer, monkeypatch):
    calls = _spy_on_subprocess_run(monkeypatch)
    commit_hash = analyzer.resolve_branch_to_commit("HEAD")
    assert commit_hash
    assert calls[-1].get("timeout") == DEFAULT_GIT_TIMEOUT_SECONDS


def test_get_changed_files_passes_timeout(analyzer, monkeypatch):
    analyzer.old_commit_hash = "HEAD~1"
    analyzer.new_commit_hash = "HEAD"
    calls = _spy_on_subprocess_run(monkeypatch)
    files = analyzer.get_changed_files()
    assert files == ["a.txt"]
    assert calls[-1].get("timeout") == DEFAULT_GIT_TIMEOUT_SECONDS


def test_checkout_commit_passes_timeout(analyzer, monkeypatch):
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=analyzer.repo_checkout_dir,
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    calls = _spy_on_subprocess_run(monkeypatch)
    analyzer.checkout_commit(head)
    assert calls[-1].get("timeout") == DEFAULT_GIT_TIMEOUT_SECONDS


def test_find_parent_commit_wraps_called_process_error(analyzer, monkeypatch):
    original_error = subprocess.CalledProcessError(128, ["git", "rev-parse"], stderr="fatal: bad revision")

    def raise_called_process_error(*_args, **_kwargs):
        raise original_error

    monkeypatch.setattr(base_diff_analyzer_module.subprocess, "run", raise_called_process_error)

    with pytest.raises(GitOperationError) as excinfo:
        analyzer.find_parent_commit("not-a-real-commit")
    assert excinfo.value.__cause__ is original_error


def test_get_changed_files_wraps_timeout_expired(analyzer, monkeypatch):
    analyzer.old_commit_hash = "HEAD~1"
    analyzer.new_commit_hash = "HEAD"
    original_error = subprocess.TimeoutExpired(cmd=["git", "diff"], timeout=DEFAULT_GIT_TIMEOUT_SECONDS)

    def raise_timeout(*_args, **_kwargs):
        raise original_error

    monkeypatch.setattr(base_diff_analyzer_module.subprocess, "run", raise_timeout)

    with pytest.raises(GitOperationError) as excinfo:
        analyzer.get_changed_files()
    assert excinfo.value.__cause__ is original_error


def test_checkout_commit_wraps_called_process_error(analyzer, monkeypatch):
    original_error = subprocess.CalledProcessError(1, ["git", "checkout"], stderr="fatal: bad object")

    def raise_called_process_error(*_args, **_kwargs):
        raise original_error

    monkeypatch.setattr(base_diff_analyzer_module.subprocess, "run", raise_called_process_error)

    with pytest.raises(GitOperationError) as excinfo:
        analyzer.checkout_commit("deadbeef")
    assert excinfo.value.__cause__ is original_error
