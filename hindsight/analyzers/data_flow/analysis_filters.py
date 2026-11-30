"""
Directory and file filters of the Data Flow Analyzer.

The filters come from the `--config` JSON (`include_directories`,
`exclude_directories`, `exclude_files`) merged with the matching command-line
options. Every step uses them:

- AST generation and directory classification read them from the config.
- The LLM steps call `should_analyze_node` for each function.
- `filters_changed` / `save_filters` record the filters a run's AST, call tree
  and candidate flows were built with, so a later run with other filters
  rebuilds them instead of reusing artifacts that cover other directories.
"""

import os
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from ...utils.filtered_file_finder import FilteredFileFinder
from .internal_flows.artifacts import read_json, write_json_atomic

ANALYSIS_FILTERS_FILE = "analysis_filters.json"


def _union(*lists: Optional[List[str]]) -> List[str]:
    return sorted({entry for entries in lists if entries for entry in entries if entry})


@dataclass
class AnalysisFilters:
    """The user's filters: config file entries plus command-line options."""

    include_directories: List[str] = field(default_factory=list)
    exclude_directories: List[str] = field(default_factory=list)
    exclude_files: List[str] = field(default_factory=list)

    @classmethod
    def from_config_and_args(
        cls,
        config: Dict[str, Any],
        include_directories: Optional[List[str]] = None,
        exclude_directories: Optional[List[str]] = None,
        exclude_files: Optional[List[str]] = None,
    ) -> "AnalysisFilters":
        return cls(
            include_directories=_union(config.get("include_directories"), include_directories),
            exclude_directories=_union(config.get("exclude_directories"), exclude_directories),
            exclude_files=_union(config.get("exclude_files"), exclude_files),
        )


def should_analyze_node(node: Dict[str, Any], config: Dict[str, Any]) -> bool:
    """
    True if a call tree node passes the config's include_directories,
    exclude_directories and exclude_files filters.

    A node passes if any of its locations passes. A node with no location
    (a function the call graph knows only by name) passes. Uses the partial path
    matching of the code analyzer (`FilteredFileFinder`).
    """
    include_directories = config.get("include_directories", [])
    exclude_directories = config.get("exclude_directories", [])
    exclude_files = config.get("exclude_files", [])

    if not include_directories and not exclude_directories and not exclude_files:
        return True

    locations = node.get("location", [])
    if not locations:
        return True

    for loc in locations:
        file_path = loc.get("file_path", "")
        if not file_path:
            continue
        normalized = file_path[2:] if file_path.startswith("./") else file_path
        if FilteredFileFinder.should_analyze_by_directory_filters(
            normalized, include_directories, exclude_directories, exclude_files
        ):
            return True

    return False


def filters_changed(data_flow_dir: str, filters: AnalysisFilters) -> bool:
    """
    True if the artifacts in `data_flow_dir` were built with other filters, or
    with filters that were not recorded (artifacts from before filters were recorded).
    """
    return read_json(os.path.join(data_flow_dir, ANALYSIS_FILTERS_FILE)) != asdict(filters)


def save_filters(data_flow_dir: str, filters: AnalysisFilters) -> None:
    """Record the filters the artifacts in `data_flow_dir` were built with."""
    write_json_atomic(os.path.join(data_flow_dir, ANALYSIS_FILTERS_FILE), asdict(filters))
