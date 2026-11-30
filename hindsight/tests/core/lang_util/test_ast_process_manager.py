#!/usr/bin/env python3
"""
Tests for hindsight.core.lang_util.ast_process_manager.

Covers the Phase 8.3 fix: `_execute_ast_subprocess` enforces a real deadline
(the old `process.wait(timeout=...)` only ran after the child closed stdout,
so a hung worker never hit the timeout), uses `with Popen(...)`, kills the
child in `finally` so `KeyboardInterrupt` cannot orphan it, and narrows the
bare `except: pass` around process cleanup to `except OSError`.
"""

from __future__ import annotations

import logging
import subprocess
import time
from pathlib import Path

import pytest

import hindsight.core.lang_util.ast_process_manager as ast_process_manager_module
from hindsight.core.lang_util.ast_process_manager import ASTProcessManager


class _FakeTime:
    """Stand-in for the `time` module binding inside `ast_process_manager`.

    Raises `KeyboardInterrupt` on a chosen call to `monotonic()` so tests can
    simulate Ctrl-C landing mid-read without touching the real `time` module
    used by the rest of the process (pytest included).
    """

    def __init__(self, raise_on_call: int | None = None):
        self._real_monotonic = time.monotonic
        self._calls = 0
        self._raise_on_call = raise_on_call

    def monotonic(self) -> float:
        self._calls += 1
        if self._raise_on_call is not None and self._calls == self._raise_on_call:
            raise KeyboardInterrupt()
        return self._real_monotonic()


def _point_worker_script_at(monkeypatch, fake_worker_dir: Path) -> None:
    """Redirect `Path(__file__).parent / "ast_worker.py"` to a fake worker."""
    monkeypatch.setattr(
        ast_process_manager_module, "__file__", str(fake_worker_dir / "ast_process_manager.py")
    )


def _spy_on_popen(monkeypatch) -> list:
    """Record every `subprocess.Popen` instance `_execute_ast_subprocess` creates."""
    created = []
    original_popen = subprocess.Popen

    def spy(*args, **kwargs):
        process = original_popen(*args, **kwargs)
        created.append(process)
        return process

    monkeypatch.setattr(ast_process_manager_module.subprocess, "Popen", spy)
    return created


def test_hung_worker_hits_the_configured_timeout_and_is_reaped(tmp_path, monkeypatch):
    worker_dir = tmp_path / "pkg"
    worker_dir.mkdir()
    (worker_dir / "ast_worker.py").write_text("import time\ntime.sleep(3600)\n")
    _point_worker_script_at(monkeypatch, worker_dir)
    created_processes = _spy_on_popen(monkeypatch)

    manager = ASTProcessManager(subprocess_timeout_seconds=0.5)
    start = time.monotonic()
    result = manager._execute_ast_subprocess(str(tmp_path / "config.json"))
    elapsed = time.monotonic() - start

    assert result is False
    # Comfortably less than the worker's 3600s sleep — proves the deadline,
    # not the worker exiting on its own, ended the call.
    assert elapsed < 5
    assert len(created_processes) == 1
    assert created_processes[0].poll() is not None


def test_keyboard_interrupt_mid_read_kills_and_reaps_child(tmp_path, monkeypatch):
    worker_dir = tmp_path / "pkg"
    worker_dir.mkdir()
    (worker_dir / "ast_worker.py").write_text("import time\ntime.sleep(10)\n")
    _point_worker_script_at(monkeypatch, worker_dir)
    created_processes = _spy_on_popen(monkeypatch)

    # Raise on the loop's second `time.monotonic()` call (the first computes
    # the deadline before the loop starts).
    monkeypatch.setattr(ast_process_manager_module, "time", _FakeTime(raise_on_call=2))

    manager = ASTProcessManager(subprocess_timeout_seconds=30)
    with pytest.raises(KeyboardInterrupt):
        manager._execute_ast_subprocess(str(tmp_path / "config.json"))

    assert len(created_processes) == 1
    assert created_processes[0].poll() is not None


def test_nonzero_exit_returns_false_and_logs_output(tmp_path, monkeypatch, caplog):
    worker_dir = tmp_path / "pkg"
    worker_dir.mkdir()
    (worker_dir / "ast_worker.py").write_text(
        "import sys\nprint('worker failure detail')\nsys.exit(1)\n"
    )
    _point_worker_script_at(monkeypatch, worker_dir)

    manager = ASTProcessManager(subprocess_timeout_seconds=30)
    with caplog.at_level(logging.INFO, logger=ast_process_manager_module.__name__):
        result = manager._execute_ast_subprocess(str(tmp_path / "config.json"))

    assert result is False
    assert "worker failure detail" in caplog.text
    assert "failed with return code 1" in caplog.text


def test_successful_worker_returns_true(tmp_path, monkeypatch):
    worker_dir = tmp_path / "pkg"
    worker_dir.mkdir()
    (worker_dir / "ast_worker.py").write_text("print('all good')\n")
    _point_worker_script_at(monkeypatch, worker_dir)

    manager = ASTProcessManager(subprocess_timeout_seconds=30)
    assert manager._execute_ast_subprocess(str(tmp_path / "config.json")) is True


def test_missing_worker_interpreter_returns_false_without_raising(tmp_path, monkeypatch):
    """`Popen` raising `OSError` on spawn (e.g. a bad executable) is handled,
    not left to propagate as an unhandled exception."""
    worker_dir = tmp_path / "pkg"
    worker_dir.mkdir()
    (worker_dir / "ast_worker.py").write_text("print('unreachable')\n")
    _point_worker_script_at(monkeypatch, worker_dir)
    monkeypatch.setattr(ast_process_manager_module, "sys", type("Sys", (), {"executable": "/no/such/interpreter"})())

    manager = ASTProcessManager(subprocess_timeout_seconds=30)
    assert manager._execute_ast_subprocess(str(tmp_path / "config.json")) is False
