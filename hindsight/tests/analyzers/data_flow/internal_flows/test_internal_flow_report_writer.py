"""Tests for internal_flow_report_writer.py — rendering, loading and regeneration."""

import json
import re

from hindsight.analyzers.data_flow.internal_flows.internal_flow_report_writer import (
    load_coverage_counts,
    load_internal_flow_issues,
    regenerate_internal_flow_report,
    write_internal_flow_report,
)
from hindsight.report.internal_flow_report.generator import build_internal_flow_report_html


def _issue(**overrides) -> dict:
    issue = {
        "category": "contract_mismatch",
        "data_item": "prop:Cart.total",
        "file": "Cart.m",
        "line": 42,
        "summary": "total not recomputed after item removal",
        "failure_scenario": "Remove the last item; total keeps its old value.",
        "evidence": [{"function": "Cart::removeItem:", "file": "Cart.m", "line": 40,
                       "role": "writer", "detail": "no recompute call"}],
        "confidence": 0.8,
        "verdict": "confirmed",
        "needs_review": False,
        "locations": [{"file": "Cart.m", "line": 42}],
        "merged_count": 1,
    }
    issue.update(overrides)
    return issue


class _Logger:
    def __init__(self):
        self.errors = []
        self.infos = []

    def error(self, msg):
        self.errors.append(msg)

    def info(self, msg):
        self.infos.append(msg)

    def warning(self, msg):
        pass


def test_report_renders_summary_grid_and_filters():
    page = build_internal_flow_report_html(
        [
            _issue(),
            _issue(category="lost_data", needs_review=True, confidence=0.5, file="Store/Cache.swift"),
            _issue(category="lost_data", confidence=0.6),
        ],
        project_name="MyApp",
    )

    assert "Internal Flow Analysis" in page
    assert "MyApp" in page
    assert 'class="issues-container" id="issuesContainer"' in page
    assert 'id="paginationContainer"' in page and "itemsPerPage: 20" in page
    assert "All Issues (3)" in page
    assert "Confirmed (2)" in page and "Needs Review (1)" in page
    # Category filters, most issues first
    assert page.index('data-category="lost_data"') < page.index('data-category="contract_mismatch"')
    assert "Lost Data (2)" in page and "Contract Mismatch (1)" in page
    # Sidebar directory tree comes from the issue files
    assert 'data-directory="Store"' in page
    assert re.search(r"__[A-Z_]+__", page) is None, "a placeholder was not filled"


def test_category_filter_buttons_are_escaped():
    page = build_internal_flow_report_html([_issue(category='x"><script>alert(1)</script>')])

    assert 'data-category="x&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;"' in page
    assert '<script>alert(1)</script>' not in page


def test_report_html_escapes_untrusted_fields():
    page = build_internal_flow_report_html([
        _issue(summary="</script><script>alert(1)</script>", failure_scenario="a < b && c > d"),
    ])

    # `</script>` cannot appear literally inside the <script> element.
    script_start = page.index("const issuesData = ")
    assert "</script><script>alert(1)</script>" not in page[script_start:]

    # The raw text survives round-trip through the escaped JSON embedding.
    json_text = page[script_start + len("const issuesData = "):].split(";\n", 1)[0].replace("<\\/", "</")
    data = json.loads(json_text)
    assert data["issues"][0]["summary"] == "</script><script>alert(1)</script>"


def test_write_internal_flow_report_creates_file(tmp_path):
    reports_dir = tmp_path / "reports"

    path = write_internal_flow_report([_issue()], str(reports_dir), "MyApp")

    assert path.startswith(str(reports_dir))
    assert path.endswith(".html")
    assert "internal_flow_analysis_MyApp_" in path
    content = open(path).read()
    assert "MyApp" in content


def test_load_internal_flow_issues_missing_returns_none(tmp_path):
    assert load_internal_flow_issues(str(tmp_path)) is None


def test_load_internal_flow_issues_malformed_raises_value_error(tmp_path):
    (tmp_path / "internal_flow_issues.json").write_text(json.dumps({"not": "a list"}))

    try:
        load_internal_flow_issues(str(tmp_path))
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_load_internal_flow_issues_reads_written_file(tmp_path):
    issues = [_issue()]
    (tmp_path / "internal_flow_issues.json").write_text(json.dumps(issues))

    loaded = load_internal_flow_issues(str(tmp_path))

    assert loaded == issues


def test_regenerate_returns_false_when_file_missing(tmp_path):
    logger = _Logger()

    success = regenerate_internal_flow_report(str(tmp_path), str(tmp_path / "reports"), "MyApp", logger)

    assert success is False
    assert logger.errors


def test_regenerate_returns_false_when_file_malformed(tmp_path):
    (tmp_path / "internal_flow_issues.json").write_text("not json")
    logger = _Logger()

    success = regenerate_internal_flow_report(str(tmp_path), str(tmp_path / "reports"), "MyApp", logger)

    assert success is False
    assert logger.errors


def test_regenerate_writes_report_when_issues_exist(tmp_path):
    (tmp_path / "internal_flow_issues.json").write_text(json.dumps([_issue()]))
    reports_dir = tmp_path / "reports"
    logger = _Logger()

    success = regenerate_internal_flow_report(str(tmp_path), str(reports_dir), "MyApp", logger)

    assert success is True
    reports = list(reports_dir.glob("internal_flow_analysis_*.html"))
    assert len(reports) == 1


def _embedded_issues(page: str) -> list:
    start = page.index("const issuesData = ") + len("const issuesData = ")
    return json.loads(page[start:].split(";\n", 1)[0].replace("<\\/", "</"))["issues"]


def test_report_embeds_and_renders_reproduction_steps():
    steps = [
        {"step": "Remove the last item.", "file": "Cart.m", "start_line": 40, "end_line": 41, "function": "Cart::removeItem:"},
        {"step": "</script><b>display</b> shows the old total.", "file": "", "start_line": None, "end_line": None, "function": ""},
    ]
    page = build_internal_flow_report_html([_issue(reproduction_steps=steps), _issue(line=7)])

    embedded = [issue["reproduction_steps"] for issue in _embedded_issues(page)]
    assert steps in embedded and [] in embedded  # missing steps become an empty list
    assert "</script><b>" not in page[page.index("const issuesData = "):]
    assert "renderReproductionSteps(issue.reproduction_steps)" in page
    assert "function renderReproductionSteps" in page and ".callout--repro" in page
    assert not re.search(r"__[A-Z_]+__", page)


def test_report_shows_budget_skipped_units_and_filtered_findings():
    page = build_internal_flow_report_html(
        [_issue()],
        "MyApp",
        skipped_units_by_type={"hop": 3, "pair": 1},
        filtered_by_reason={"refuted": 2, "below_min_confidence": 1},
    )

    assert "4 units of work were not checked (over the work-unit budget" in page
    assert "3 hop, 1 pair" in page
    assert "3 findings were not reported" in page
    assert "2 refuted by verification, 1 below the reporting confidence floor" in page


def test_report_has_no_coverage_notices_when_nothing_was_left_out():
    page = build_internal_flow_report_html([_issue()], "MyApp")

    assert "work-unit budget" not in page
    assert "not reported" not in page


def test_load_coverage_counts_from_artifacts(tmp_path):
    (tmp_path / "logic_check_skipped_units.json").write_text(
        json.dumps([{"key": "hop:a", "unit_type": "hop"}, {"key": "hop:b", "unit_type": "hop"}])
    )
    (tmp_path / "internal_flow_filtered_findings.json").write_text(
        json.dumps([{"filter_reason": "refuted"}])
    )

    assert load_coverage_counts(str(tmp_path)) == ({"hop": 2}, {"refuted": 1})
    assert load_coverage_counts(str(tmp_path / "missing")) == ({}, {})
