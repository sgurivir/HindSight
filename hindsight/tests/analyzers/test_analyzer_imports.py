"""
Import smoke tests for the analyzers that share code with the data flow analyzer.

Each analyzer module must import, and its command line must build and print
`--help`. The code, trace and diff analyzers build their parsers inside
`main()`, so `--help` runs in a subprocess (with HOME and the working directory
in `tmp_path`, so nothing is written to the repository or the real home).
"""

import importlib
import os
import subprocess
import sys

import pytest

ANALYZER_MODULES = [
    "hindsight.analyzers.code_analyzer",
    "hindsight.analyzers.trace_analyzer",
    "hindsight.diff_analyzers.git_simple_diff_analyzer",
    "hindsight.analyzers.data_flow_analyzer",
]

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


@pytest.mark.parametrize("module_name", ANALYZER_MODULES)
def test_analyzer_module_imports(module_name):
    module = importlib.import_module(module_name)
    assert callable(getattr(module, "main", None))


@pytest.mark.parametrize("module_name", ANALYZER_MODULES)
def test_analyzer_help_builds_parser(module_name, tmp_path):
    env = {**os.environ, "HOME": str(tmp_path), "PYTHONPATH": REPO_ROOT}
    result = subprocess.run(
        [sys.executable, "-m", module_name, "--help"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "--config" in result.stdout and "--repo" in result.stdout


def test_data_flow_parser_accepts_minimal_arguments():
    from hindsight.analyzers.data_flow.cli_args import build_arg_parser

    args = build_arg_parser().parse_args(["--config", "c.json", "--repo", "/tmp/repo"])
    assert args.config == "c.json" and args.repo == "/tmp/repo"
