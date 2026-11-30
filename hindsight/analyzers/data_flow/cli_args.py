"""
Command-line arguments of the Data Flow Analyzer (`data_flow_analyzer.py`).
"""

import argparse
import os

from ...core.constants import EXTERNAL_INPUT_DEFAULT_WORKERS


def _non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or greater, got {number}")
    return number


def build_arg_parser() -> argparse.ArgumentParser:
    """Return the argument parser for `python -m hindsight.analyzers.data_flow_analyzer`."""
    parser = argparse.ArgumentParser(
        description="Data Flow Analyzer - Generates call trees from AST call graphs",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
EXAMPLES:
=========
# Basic usage (checks data flows for logic bugs; same as passing --check-data-flows)
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo

# Check source-to-sink flows for security vulnerabilities (Steps 4-7) only
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo --check-vulnerabilities

# Check both data flows and vulnerabilities in one run
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo \\
    --check-data-flows --check-vulnerabilities

# With custom output directory
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo --out-dir ~/my_artifacts

# Force AST regeneration
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo --force-recreate-ast

# Clean run (delete existing artifacts for this repo first, keeps knowledge.db)
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo --clean

# Clean run that also resets the shared knowledge store for this repo
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo --clean-knowledge

# With directory filters
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo \\
    --include-directories src lib --exclude-directories test vendor

# Custom call depth
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo --max-call-depth 30

# Analyze at most 25 new data flows with the LLM in this run (cached results are still reported)
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo \\
    --num-data-flows-to-analyze 25

# Regenerate the data flow HTML report from the previous run's findings (no analysis)
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo \\
    --generate-report-from-existing-issues

# Regenerate the vulnerability HTML report from the previous run's findings (no analysis)
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo --check-vulnerabilities \\
    --generate-report-from-existing-issues
        """
    )
    parser.add_argument(
        "--config", "-c",
        required=True,
        help="Path to configuration file"
    )
    parser.add_argument(
        "--repo", "-r",
        required=True,
        help="Path to repository directory"
    )
    parser.add_argument(
        "--out-dir", "-o",
        default=os.path.expanduser("~/llm_artifacts"),
        help="Output directory (default: ~/llm_artifacts)"
    )
    parser.add_argument(
        "--force-recreate-ast",
        action="store_true",
        help="Force recreation of AST call graphs even if they already exist"
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Delete existing artifacts for this repo (<out-dir>/<repo-name>) and start a clean run. "
             "Keeps knowledge.db (and its -wal/-shm files): the code, diff, and trace analyzers "
             "also use it for this repo. Use --clean-knowledge to reset it too."
    )
    parser.add_argument(
        "--clean-knowledge",
        action="store_true",
        help="Delete the shared knowledge.db (and its -wal/-shm files) for this repo as well as "
             "--clean. Also resets what the code, diff, and trace analyzers learned for this repo."
    )
    parser.add_argument(
        "--exclude-directories",
        nargs="+",
        help="List of directories to exclude from analysis"
    )
    parser.add_argument(
        "--include-directories",
        nargs="+",
        help="List of directories to include in analysis"
    )
    parser.add_argument(
        "--exclude-files",
        nargs="+",
        help="List of files to exclude from analysis"
    )
    parser.add_argument(
        "--max-call-depth",
        type=int,
        default=20,
        help="Maximum depth for call tree generation (default: 20)"
    )
    parser.add_argument(
        "--show-location",
        action="store_true",
        default=True,
        help="Show file locations in text output (default: True)"
    )
    parser.add_argument(
        "--no-show-location",
        action="store_false",
        dest="show_location",
        help="Hide file locations in text output"
    )
    parser.add_argument(
        "--sort-by-depth",
        action="store_true",
        default=True,
        help="Sort branches by depth (longest first, default: True)"
    )
    parser.add_argument(
        "--no-sort-by-depth",
        action="store_false",
        dest="sort_by_depth",
        help="Sort branches alphabetically instead of by depth"
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=EXTERNAL_INPUT_DEFAULT_WORKERS,
        help=f"Number of parallel workers for external input analysis (default: {EXTERNAL_INPUT_DEFAULT_WORKERS})"
    )
    parser.add_argument(
        "--no-cwe-analysis",
        action="store_true",
        default=False,
        help="Disable CWE vulnerability analysis on candidate flows (Step 7)"
    )
    parser.add_argument(
        "--generate-report-from-existing-issues",
        action="store_true",
        default=False,
        help="Generate the HTML report from the findings of a previous run without running any "
             "analysis: from data_flow_analysis/internal_flow_issues.json for --check-data-flows, "
             "from data_flow_analysis/vulnerabilities.json for --check-vulnerabilities"
    )
    parser.add_argument(
        "--check-data-flows",
        action="store_true",
        default=False,
        help="Check how data moves inside the app for logic bugs (nil mismatches, unit and format "
             "disagreements, lost updates, asymmetric encode/decode). This is the default when "
             "--check-vulnerabilities is not given; pass both flags to run both checks"
    )
    parser.add_argument(
        "--check-vulnerabilities",
        action="store_true",
        default=False,
        help="Check source-to-sink flows for security vulnerabilities (Steps 4-7). Without "
             "--check-data-flows, only the vulnerability check runs"
    )
    parser.add_argument(
        "--num-data-flows-to-analyze",
        type=_non_negative_int,
        default=None,
        metavar="N",
        help="Most data flows without a cached result for the LLM to analyze in this run: "
             "units of work with --check-data-flows, candidate flows in Step 7 with "
             "--check-vulnerabilities. "
             "Highest-priority flows go first; results cached by earlier runs are still reported "
             "(default: no limit)"
    )
    return parser
