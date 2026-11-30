"""
Builds the internal-flow HTML report (Phase 9 of `--check-data-flows`).

The page markup and report-specific CSS and JavaScript live in `template.html`;
the shared look, directory sidebar, tile grid and pagination come from
`shared_assets/`. This module turns Phase 8 issues into report entries, computes
the summary counts, the category filter buttons and the directory sidebar, and
fills the template placeholders. The JavaScript in the template HTML-escapes
every issue field.
"""

import html
import os
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..report_generator import calculate_stats, generate_sidebar_items
from ..shared_assets import apply_shared_assets, script_safe_json

_TEMPLATE_PATH = os.path.join(os.path.dirname(__file__), "template.html")


def _to_report_entry(issue: Dict[str, Any]) -> Dict[str, Any]:
    try:
        confidence = float(issue.get("confidence", 0))
    except (TypeError, ValueError):
        confidence = 0.0
    evidence = issue.get("evidence") if isinstance(issue.get("evidence"), list) else []
    steps = issue.get("reproduction_steps")
    locations = issue.get("locations")
    if not isinstance(locations, list) or not locations:
        locations = [{"file": issue.get("file", ""), "line": issue.get("line", 0)}]

    return {
        "category": str(issue.get("category", "unknown")),
        "data_item": str(issue.get("data_item", "unknown")),
        "file": str(issue.get("file", "")),
        "line": issue.get("line", ""),
        "summary": str(issue.get("summary", "")),
        "failure_scenario": str(issue.get("failure_scenario", "")),
        "evidence": evidence,
        "reproduction_steps": steps if isinstance(steps, list) else [],
        "confidence": confidence,
        "needs_review": bool(issue.get("needs_review", False)),
        "verdict": str(issue.get("verdict", "")),
        "locations": locations,
        "merged_count": int(issue.get("merged_count", 1) or 1),
    }


def _sort_key(entry: Dict[str, Any]):
    """Highest confidence first."""
    return -entry["confidence"]


def _category_filter_buttons(entries: List[Dict[str, Any]]) -> str:
    """One filter button per category, most issues first."""
    counts = Counter(e["category"] for e in entries)
    buttons = []
    for category, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        label = html.escape(category.replace("_", " ").title())
        buttons.append(
            f'<button class="filter-btn" data-category="{html.escape(category)}" '
            f'data-label="{label}">{label} ({count})</button>'
        )
    return "\n                    ".join(buttons)


_FILTER_REASON_LABELS = {
    "refuted": "refuted by verification",
    "below_min_confidence": "below the reporting confidence floor",
    "out_of_scope": "in files excluded by the directory/file filters",
}


def _count_phrase(counts: Dict[str, int], labels: Optional[Dict[str, str]] = None) -> str:
    """'3 hop, 1 pair' from {'hop': 3, 'pair': 1}, largest count first."""
    parts = []
    for key, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        label = (labels or {}).get(key, key.replace("_", " "))
        parts.append(f"{count} {label}")
    return html.escape(", ".join(parts))


def _coverage_notices(
    failed_work_count: int,
    skipped_units_by_type: Optional[Dict[str, int]],
    filtered_by_reason: Optional[Dict[str, int]],
) -> str:
    """
    Notices for the work this run did not check and the findings it did not
    report, so an area without issues can be told apart from one that was
    skipped or filtered.
    """
    notices = []
    if failed_work_count:
        notices.append(
            f'<div class="notice">{failed_work_count} unit'
            f'{"" if failed_work_count == 1 else "s"} of work could not be checked in this run '
            f'and will be checked again on the next run.</div>'
        )
    skipped_total = sum((skipped_units_by_type or {}).values())
    if skipped_total:
        notices.append(
            f'<div class="notice">{skipped_total} unit{"" if skipped_total == 1 else "s"} of work '
            f'were not checked (over the work-unit budget, or not reached by a stopped run) '
            f'({_count_phrase(skipped_units_by_type or {})}); '
            f'see logic_check_skipped_units.json.</div>'
        )
    filtered_total = sum((filtered_by_reason or {}).values())
    if filtered_total:
        notices.append(
            f'<div class="notice">{filtered_total} finding{"" if filtered_total == 1 else "s"} '
            f'{"was" if filtered_total == 1 else "were"} not reported '
            f'({_count_phrase(filtered_by_reason or {}, _FILTER_REASON_LABELS)}); '
            f'see internal_flow_filtered_findings.json.</div>'
        )
    return "\n".join(notices)


def build_internal_flow_report_html(
    issues: List[Dict[str, Any]],
    project_name: Optional[str] = None,
    failed_work_count: int = 0,
    skipped_units_by_type: Optional[Dict[str, int]] = None,
    filtered_by_reason: Optional[Dict[str, int]] = None,
) -> str:
    """
    Return the HTML report for the given issues.

    Args:
        issues: Phase 8 issues (as written to internal_flow_issues.json)
        project_name: Repository name shown in the header
        failed_work_count: Units of work that could not be checked in this run
        skipped_units_by_type: Units of work not checked (over the work-unit budget or not reached), by unit type
        filtered_by_reason: Findings left out of the report, by filter reason
    """
    entries = sorted((_to_report_entry(i) for i in issues), key=_sort_key)
    needs_review = sum(1 for e in entries if e["needs_review"])
    data_items = {e["data_item"] for e in entries}
    categories = {e["category"] for e in entries}
    stats = calculate_stats(entries)

    failed_notice = _coverage_notices(failed_work_count, skipped_units_by_type, filtered_by_reason)

    with open(_TEMPLATE_PATH, "r", encoding="utf-8") as f:
        template = apply_shared_assets(f.read())

    replacements = {
        "__REPOSITORY__": html.escape(project_name or "Unknown"),
        "__DATE__": datetime.now().strftime("%B %d, %Y at %I:%M %p"),
        "__TOTAL__": str(len(entries)),
        "__CONFIRMED__": str(len(entries) - needs_review),
        "__NEEDS_REVIEW__": str(needs_review),
        "__DATA_ITEM_COUNT__": str(len(data_items)),
        "__CATEGORY_COUNT__": str(len(categories)),
        "__FAILED_NOTICE__": failed_notice,
        "__CATEGORY_FILTERS__": _category_filter_buttons(entries),
        "__SIDEBAR_ITEMS__": generate_sidebar_items(stats["directories"], stats["directory_tree"]),
        # Last: the issues may contain text that looks like a placeholder.
        "__ISSUES_JSON__": script_safe_json({"issues": entries}),
    }
    for placeholder, value in replacements.items():
        template = template.replace(placeholder, value)
    return template


def generate_internal_flow_html_report(
    issues: List[Dict[str, Any]],
    output_file: str,
    project_name: Optional[str] = None,
    failed_work_count: int = 0,
    skipped_units_by_type: Optional[Dict[str, int]] = None,
    filtered_by_reason: Optional[Dict[str, int]] = None,
) -> str:
    """
    Write the HTML report for the given issues to `output_file`.

    Returns:
        The path of the written report.
    """
    content = build_internal_flow_report_html(
        issues, project_name, failed_work_count, skipped_units_by_type, filtered_by_reason
    )
    os.makedirs(os.path.dirname(os.path.abspath(output_file)), exist_ok=True)
    with open(output_file, "w", encoding="utf-8") as f:
        f.write(content)
    return output_file
