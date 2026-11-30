#!/usr/bin/env python3
"""
Tests for the Phase 8.4 subprocess timeout fix across the modules the plan
lists outside `base_diff_analyzer.py` and `git_simple_diff_analyzer.py`:
`repo_util/repository_manager.py`, `utils/diff_enhancement_util.py`,
`core/lang_util/swift_ast_util.py`, `core/lang_util/python_ast_util.py`, and
`core/lang_util/Environment.py`.

Every `subprocess.run` / `subprocess.check_output` call in these modules now
passes a `timeout=`, and `TimeoutExpired` from a git/p4 call is converted to
`GitOperationError` with the original exception chained via `raise ... from`.
"""

from __future__ import annotations

import os
import subprocess

import pytest

import hindsight.core.lang_util.Environment as environment_module
import hindsight.core.lang_util.python_ast_util as python_ast_util_module
import hindsight.core.lang_util.swift_ast_util as swift_ast_util_module
import hindsight.repo_util.repository_manager as repository_manager_module
import hindsight.utils.diff_enhancement_util as diff_enhancement_util_module
from hindsight.core.exceptions import GitOperationError
from hindsight.core.lang_util.python_ast_util import PythonASTUtil
from hindsight.core.lang_util.swift_ast_util import _run as swift_run
from hindsight.repo_util.repository_manager import RepositoryVendorGit, RepositoryVendorPerforce


def _spy_run(monkeypatch, module):
    calls = []
    original_run = subprocess.run

    def spy(*args, **kwargs):
        calls.append(kwargs)
        return original_run(*args, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", spy)
    return calls


# ----------------------------------------------------------------------
# repo_util/repository_manager.py
# ----------------------------------------------------------------------


def test_git_vendor_files_changed_passes_timeout(monkeypatch, tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    calls = _spy_run(monkeypatch, repository_manager_module)
    vendor = RepositoryVendorGit()

    # HEAD doesn't exist yet in the empty repo, so this fails — but the call
    # must still have carried a timeout before failing.
    with pytest.raises(GitOperationError):
        vendor.files_changed(str(tmp_path), "HEAD", "HEAD")

    assert calls
    assert all(c.get("timeout") == repository_manager_module.DEFAULT_VCS_TIMEOUT_SECONDS for c in calls)


def test_git_vendor_files_changed_wraps_timeout_expired(monkeypatch, tmp_path):
    original_error = subprocess.TimeoutExpired(cmd=["git", "diff"], timeout=1)

    def raise_timeout(*_args, **_kwargs):
        raise original_error

    monkeypatch.setattr(repository_manager_module.subprocess, "run", raise_timeout)
    vendor = RepositoryVendorGit()

    with pytest.raises(GitOperationError) as excinfo:
        vendor.files_changed(str(tmp_path), "a", "b")
    assert excinfo.value.__cause__ is original_error


def test_perforce_vendor_files_changed_passes_timeout(monkeypatch, tmp_path):
    original_error = subprocess.CalledProcessError(1, ["p4", "files"], stderr="no such changelist")

    def raise_called_process_error(*_args, **kwargs):
        assert kwargs.get("timeout") == repository_manager_module.DEFAULT_VCS_TIMEOUT_SECONDS
        raise original_error

    monkeypatch.setattr(repository_manager_module.subprocess, "run", raise_called_process_error)
    vendor = RepositoryVendorPerforce()

    with pytest.raises(GitOperationError) as excinfo:
        vendor.files_changed(str(tmp_path), "1", "2")
    assert excinfo.value.__cause__ is original_error


# ----------------------------------------------------------------------
# utils/diff_enhancement_util.py
# ----------------------------------------------------------------------


def test_generate_diff_passes_timeout(monkeypatch, tmp_path):
    env = {
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    full_env = {**os.environ, **env}
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    tree = subprocess.run(["git", "write-tree"], cwd=tmp_path, capture_output=True, text=True, check=True, env=full_env).stdout.strip()
    commit1 = subprocess.run(["git", "commit-tree", tree, "-m", "one"], cwd=tmp_path, capture_output=True, text=True, check=True, env=full_env).stdout.strip()
    (tmp_path / "a.py").write_text("x = 2\n")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    tree2 = subprocess.run(["git", "write-tree"], cwd=tmp_path, capture_output=True, text=True, check=True, env=full_env).stdout.strip()
    commit2 = subprocess.run(["git", "commit-tree", tree2, "-p", commit1, "-m", "two"], cwd=tmp_path, capture_output=True, text=True, check=True, env=full_env).stdout.strip()

    calls = _spy_run(monkeypatch, diff_enhancement_util_module)
    output_file = tmp_path / "out.diff"
    result = diff_enhancement_util_module.DiffContextExpander.generate_diff(
        str(tmp_path), commit1, commit2, str(output_file)
    )
    assert result is True
    assert calls
    assert any(c.get("timeout") == diff_enhancement_util_module.DEFAULT_GIT_TIMEOUT_SECONDS for c in calls)


# ----------------------------------------------------------------------
# core/lang_util/swift_ast_util.py
# ----------------------------------------------------------------------


def test_swift_run_passes_default_timeout(monkeypatch):
    calls = _spy_run(monkeypatch, swift_ast_util_module)
    swift_run(["echo", "hi"])
    assert calls
    assert calls[0].get("timeout") == swift_ast_util_module.DEFAULT_SWIFT_AST_TIMEOUT_SECONDS


def test_swift_run_wraps_timeout_expired(monkeypatch):
    def raise_timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=["sourcekitten"], timeout=1)

    monkeypatch.setattr(swift_ast_util_module.subprocess, "run", raise_timeout)
    with pytest.raises(RuntimeError, match="timed out"):
        swift_run(["sourcekitten", "structure", "--file", "x.swift"])


# ----------------------------------------------------------------------
# core/lang_util/python_ast_util.py
# ----------------------------------------------------------------------


def test_run_ast_grep_passes_timeout(monkeypatch, tmp_path):
    calls = _spy_run(monkeypatch, python_ast_util_module)

    def fake_run(*args, **kwargs):
        assert kwargs.get("timeout") == python_ast_util_module.DEFAULT_AST_GREP_TIMEOUT_SECONDS
        raise FileNotFoundError("ast-grep not installed")

    monkeypatch.setattr(python_ast_util_module.subprocess, "run", fake_run)
    with pytest.raises(FileNotFoundError):
        PythonASTUtil.run_ast_grep("class $NAME", tmp_path)


def test_run_ast_grep_returns_empty_list_on_timeout(monkeypatch, tmp_path):
    def raise_timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=["ast-grep"], timeout=1)

    monkeypatch.setattr(python_ast_util_module.subprocess, "run", raise_timeout)
    assert PythonASTUtil.run_ast_grep("class $NAME", tmp_path) == []


# ----------------------------------------------------------------------
# core/lang_util/Environment.py
# ----------------------------------------------------------------------


def test_get_libclang_path_passes_timeout_to_brew_lookup(monkeypatch):
    captured = {}

    def fake_check_output(*args, **kwargs):
        captured.update(kwargs)
        raise FileNotFoundError("brew not installed")

    monkeypatch.setattr(environment_module.subprocess, "check_output", fake_check_output)
    environment_module.Environment.get_libclang_path_from_platform()

    assert captured.get("timeout") == environment_module.DEFAULT_BREW_LOOKUP_TIMEOUT_SECONDS


def test_get_libclang_path_handles_brew_timeout(monkeypatch):
    def raise_timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=["brew"], timeout=1)

    monkeypatch.setattr(environment_module.subprocess, "check_output", raise_timeout)
    # Should not raise — falls through to the platform-specific default/None.
    environment_module.Environment.get_libclang_path_from_platform()
