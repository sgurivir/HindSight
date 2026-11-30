"""Tests for --generate-report-from-existing-issues of the data flow analyzer."""

import json

from hindsight.analyzers.data_flow.cli_args import build_arg_parser
from hindsight.analyzers.data_flow_analyzer import DataFlowAnalysisRunner


def _write_findings(out_dir, repo_name, findings):
    data_flow_dir = out_dir / repo_name / "data_flow_analysis"
    data_flow_dir.mkdir(parents=True)
    (data_flow_dir / "vulnerabilities.json").write_text(json.dumps(findings))


def _reports(out_dir, repo_name):
    return list((out_dir / repo_name / "results" / "html_reports").glob("data_flow_analysis_*.html"))


def _generate_vulnerability_report(repo, out_dir):
    return DataFlowAnalysisRunner().generate_report_from_existing_issues(
        str(repo), str(out_dir), check_data_flows=False, check_vulnerabilities=True
    )


def test_report_is_written_from_existing_findings(tmp_path):
    repo = tmp_path / "repos" / "MyDaemon"
    repo.mkdir(parents=True)
    out_dir = tmp_path / "artifacts"
    _write_findings(out_dir, "MyDaemon", [
        {"cwe_id": "CWE-120", "severity": "high", "confidence": 0.9, "needs_review": False,
         "source": "src", "sink": "sink", "path": ["src", "sink"]},
    ])

    success = _generate_vulnerability_report(repo, out_dir)

    assert success
    reports = _reports(out_dir, "MyDaemon")
    assert len(reports) == 1
    content = reports[0].read_text()
    assert "All Findings (1)" in content and "MyDaemon" in content


def test_missing_findings_file_returns_false(tmp_path):
    repo = tmp_path / "repos" / "MyDaemon"
    repo.mkdir(parents=True)
    out_dir = tmp_path / "artifacts"

    success = _generate_vulnerability_report(repo, out_dir)

    assert not success
    assert not (out_dir / "MyDaemon" / "results").exists()


def test_malformed_findings_file_returns_false(tmp_path):
    repo = tmp_path / "repos" / "MyDaemon"
    repo.mkdir(parents=True)
    out_dir = tmp_path / "artifacts"
    _write_findings(out_dir, "MyDaemon", {"not": "a list"})

    assert not _generate_vulnerability_report(repo, out_dir)


def test_parser_accepts_report_only_flag():
    parser = build_arg_parser()

    args = parser.parse_args(["--config", "c.json", "--repo", "/r", "--generate-report-from-existing-issues"])
    assert args.generate_report_from_existing_issues is True

    args = parser.parse_args(["--config", "c.json", "--repo", "/r"])
    assert args.generate_report_from_existing_issues is False
    assert args.workers > 0 and args.max_call_depth == 20
