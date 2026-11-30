#!/usr/bin/env python3
"""
Tests for hindsight.utils.sleep_util.

Covers the Phase 8.1 fix: `caffeinate` is launched with `-w <pid>` so it
exits on its own once the parent process dies, even under SIGKILL where no
`finally` block runs to stop it explicitly.
"""

import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from hindsight.utils.sleep_util import SleepPrevention


class TestBuildCaffeinateArgs:
    """`_build_caffeinate_args` always appends `-w <os.getpid()>`."""

    def test_includes_wait_flag_for_current_pid(self):
        sp = SleepPrevention()
        args = sp._build_caffeinate_args()

        assert "-w" in args
        wait_index = args.index("-w")
        assert args[wait_index + 1] == str(os.getpid())

    def test_wait_flag_present_regardless_of_sleep_flags(self):
        sp = SleepPrevention(
            prevent_display_sleep=False,
            prevent_system_sleep=False,
            prevent_idle_sleep=False,
        )
        args = sp._build_caffeinate_args()

        assert args[0] == "caffeinate"
        assert args[-2:] == ["-w", str(os.getpid())]


class TestStart:
    """`start()` passes the `-w <pid>` argument through to `Popen`."""

    def test_start_passes_wait_pid_to_popen(self):
        sp = SleepPrevention()
        with patch("hindsight.utils.sleep_util.subprocess.Popen") as mock_popen:
            mock_process = MagicMock()
            mock_process.pid = 4242
            mock_popen.return_value = mock_process

            assert sp.start() is True

            called_args = mock_popen.call_args[0][0]
            assert called_args[0] == "caffeinate"
            assert "-w" in called_args
            assert called_args[called_args.index("-w") + 1] == str(os.getpid())


class TestStop:
    """`stop()` terminates gracefully, and kills on a stuck process."""

    def test_stop_terminates_gracefully(self):
        sp = SleepPrevention()
        mock_process = MagicMock()
        mock_process.pid = 1
        mock_process.wait.return_value = 0
        sp.caffeinate_process = mock_process

        assert sp.stop() is True
        mock_process.terminate.assert_called_once()
        mock_process.kill.assert_not_called()
        assert sp.caffeinate_process is None

    def test_stop_kills_after_terminate_times_out(self):
        sp = SleepPrevention()
        mock_process = MagicMock()
        mock_process.pid = 1
        mock_process.wait.side_effect = [
            subprocess.TimeoutExpired(cmd="caffeinate", timeout=5),
            0,
        ]
        sp.caffeinate_process = mock_process

        assert sp.stop() is True
        mock_process.terminate.assert_called_once()
        mock_process.kill.assert_called_once()
        assert sp.caffeinate_process is None


@pytest.mark.skipif(sys.platform != "darwin", reason="caffeinate is macOS-only")
class TestCaffeinateExitsWithParent:
    """End-to-end: a killed parent's `caffeinate -w <pid>` exits on its own."""

    def test_caffeinate_exits_when_parent_process_is_killed(self, tmp_path):
        psutil = pytest.importorskip("psutil")

        repo_root = Path(__file__).resolve().parents[3]
        pid_file = tmp_path / "caffeinate_pid.txt"
        script = tmp_path / "start_prevention.py"
        script.write_text(
            "import sys, time\n"
            f"sys.path.insert(0, {str(repo_root)!r})\n"
            "from hindsight.utils.sleep_util import SleepPrevention\n"
            "sp = SleepPrevention()\n"
            "sp.start()\n"
            f"with open({str(pid_file)!r}, 'w') as f:\n"
            "    f.write(str(sp.caffeinate_process.pid))\n"
            "time.sleep(60)\n"
        )

        child = subprocess.Popen([sys.executable, str(script)])
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not pid_file.exists():
                time.sleep(0.05)
            assert pid_file.exists(), "child process never reported its caffeinate pid"

            caffeinate_pid = int(pid_file.read_text().strip())
            assert psutil.pid_exists(caffeinate_pid)

            # SIGKILL the child — no `finally` runs, so only
            # `caffeinate -w <pid>` watching the dead pid can stop it.
            child.kill()
            child.wait(timeout=5)

            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and psutil.pid_exists(caffeinate_pid):
                time.sleep(0.1)
            assert not psutil.pid_exists(caffeinate_pid), "caffeinate outlived its killed parent"
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
