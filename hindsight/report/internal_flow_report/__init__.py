"""
HTML report for internal-flow logic findings (`--check-data-flows`, Phase 9).

Same visual language as the other HindSight reports, with issues grouped by
data item and by category instead of by source file.
"""

from .generator import build_internal_flow_report_html, generate_internal_flow_html_report

__all__ = ["build_internal_flow_report_html", "generate_internal_flow_html_report"]
