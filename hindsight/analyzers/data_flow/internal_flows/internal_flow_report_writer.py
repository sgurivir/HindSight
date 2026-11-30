"""
Writes the internal-flow HTML report (Phase 9), after Phase 8 or from the
`internal_flow_issues.json` of a previous run with `--generate-report-from-existing-issues`.
"""

import json
import logging
import os
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from ....report.internal_flow_report import generate_internal_flow_html_report
from .artifacts import (
    FILTERED_FINDINGS_FILE,
    INTERNAL_FLOW_ISSUES_FILE,
    LOGIC_CHECK_SKIPPED_UNITS_FILE,
    read_json,
)


def report_file_path(reports_dir: str, project_name: str) -> str:
    """Path of a new report: internal_flow_analysis_<project>_<timestamp>.html in reports_dir."""
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    return os.path.join(reports_dir, f"internal_flow_analysis_{project_name.replace(' ', '_')}_{timestamp}.html")


def write_internal_flow_report(
    issues: List[Dict[str, Any]],
    reports_dir: str,
    project_name: str,
    failed_work_count: int = 0,
    skipped_units_by_type: Optional[Dict[str, int]] = None,
    filtered_by_reason: Optional[Dict[str, int]] = None,
) -> str:
    """Write the HTML report for the issues and return its path."""
    return generate_internal_flow_html_report(
        issues,
        report_file_path(reports_dir, project_name),
        project_name,
        failed_work_count,
        skipped_units_by_type,
        filtered_by_reason,
    )


def count_by(entries: Any, field: str) -> Dict[str, int]:
    """Counts of `entry[field]` over a JSON list of dicts; anything else counts as empty."""
    if not isinstance(entries, list):
        return {}
    return dict(Counter(str(e.get(field, "unknown")) for e in entries if isinstance(e, dict)))


def load_coverage_counts(data_flow_dir: str) -> Tuple[Dict[str, int], Dict[str, int]]:
    """
    Units not checked (over the budget or not reached) by type and filtered findings by reason, from a
    previous run's artifacts (empty when an artifact is missing).
    """
    skipped = read_json(os.path.join(data_flow_dir, LOGIC_CHECK_SKIPPED_UNITS_FILE), [])
    filtered = read_json(os.path.join(data_flow_dir, FILTERED_FINDINGS_FILE), [])
    return count_by(skipped, "unit_type"), count_by(filtered, "filter_reason")


def load_internal_flow_issues(data_flow_dir: str) -> Optional[List[Dict[str, Any]]]:
    """
    Load the issues written by Phase 8 of a previous run.

    Returns None if internal_flow_issues.json does not exist.

    Raises:
        ValueError: The file is not a JSON list of issues.
    """
    path = os.path.join(data_flow_dir, INTERNAL_FLOW_ISSUES_FILE)
    if not os.path.exists(path):
        return None
    with open(path, 'r') as f:
        issues = json.load(f)
    if not isinstance(issues, list):
        raise ValueError(f"{path} does not contain a list of issues")
    return issues


def regenerate_internal_flow_report(
    data_flow_dir: str, reports_dir: str, project_name: str, logger: logging.Logger
) -> bool:
    """
    Write the internal-flow HTML report from a previous run's issues, without running any analysis.

    Returns:
        True if the report was written, False if there are no issues on disk to report.
    """
    logger.info("=== REPORT GENERATION FROM EXISTING INTERNAL FLOW ISSUES ===")
    try:
        issues = load_internal_flow_issues(data_flow_dir)
    except (OSError, ValueError) as e:
        logger.error(f"Failed to load existing internal flow issues: {e}")
        return False
    if issues is None:
        logger.error(f"No {INTERNAL_FLOW_ISSUES_FILE} found in {data_flow_dir}")
        logger.info("Run the data flow analysis with --check-data-flows first.")
        return False

    skipped_units_by_type, filtered_by_reason = load_coverage_counts(data_flow_dir)
    report_path = write_internal_flow_report(
        issues,
        reports_dir,
        project_name,
        skipped_units_by_type=skipped_units_by_type,
        filtered_by_reason=filtered_by_reason,
    )
    logger.info(f"HTML report with {len(issues)} issues saved to: {report_path}")
    return True
