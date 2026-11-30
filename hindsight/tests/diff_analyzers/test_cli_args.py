"""Tests for the git_simple_diff_analyzer CLI surface.

Pins the `--max-analysis-workers` default to the same worker count that
`AnalysisContext.from_config` applies when a config omits `max_analysis_workers`,
so the CLI and the config layer never silently disagree.
"""

from __future__ import annotations

from hindsight.core.constants import CODE_ANALYZER_DEFAULT_WORKERS
from hindsight.diff_analyzers.git_simple_diff_analyzer import build_arg_parser
from hindsight.orchestration import AnalysisContext


def _parse_required(parser, extra=()):
    return parser.parse_args(
        [
            "--repo", "/tmp/repo",
            "--config", "/tmp/config.json",
            "--out_dir", "/tmp/out",
            *extra,
        ]
    )


def test_max_analysis_workers_cli_default_matches_config_default():
    args = _parse_required(build_arg_parser())
    ctx = AnalysisContext.from_config(repo_path="/tmp/repo", config={}, output_base_dir="/tmp/out")
    assert args.max_analysis_workers == ctx.max_workers == CODE_ANALYZER_DEFAULT_WORKERS


def test_max_analysis_workers_cli_flag_overrides_default():
    args = _parse_required(build_arg_parser(), extra=["--max-analysis-workers", "7"])
    assert args.max_analysis_workers == 7
