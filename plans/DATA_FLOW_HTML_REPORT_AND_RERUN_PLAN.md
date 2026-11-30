# Data Flow HTML Report and Rerun Reuse — Progress

## Goal

1. The data flow analyzer writes an HTML report of the Step 7 findings, next to `vulnerabilities.json`, in the same layout and style as the code_analyzer HTML report.
2. On a rerun, results of a previous run are reused only if they finished successfully.

## Decisions (confirmed by the user, 2026-11-09)

- HTML: a new generator (`hindsight/report/vulnerability_report/`), not an adapter onto `generate_html_report()`. Cards are designed for vulnerabilities (CWE, confidence, needs review, source → sink path). All text is HTML-escaped.
- Rerun scope: only Step 7. A failed or empty LLM flow analysis is no longer cached as "no vulnerabilities", so the next run retries it. Steps 1, 6 and atomic cache writes are out of scope.
- The cache format of `vulnerability_cache.json` does not change. Entries written by earlier runs for failed flows look like clean results (`[]`) and cannot be told apart; delete `vulnerability_cache.json` once to retry them.

## Plan

- `hindsight/analyzers/flow_vulnerability_analyzer.py`: `_analyze_single_flow` returns `None` when the conversation produced no final answer. The worker does not persist those flows and counts them in `failed_flow_keys`. `analyze_all` attaches the flow's `source_location` and `sink_location` to each finding (cached or new), so the report can group findings by file.
- `hindsight/report/vulnerability_report/`: `template.html` (CSS + JS, same style as `report_generator.py`) and `generator.py` (`generate_vulnerability_html_report(findings, output_file, project_name, failed_flow_count)`). Reuses `calculate_stats` and `generate_sidebar_items` from `report_generator.py`. Dependency direction: analyzers → report, report knows nothing about analyzers.
- `hindsight/analyzers/data_flow_analyzer.py`: after `vulnerabilities.json`, write `data_flow_analysis_<project>_<timestamp>.html` to `<repo>/results/html_reports/`, and log the number of failed flows.
- Tests: `hindsight/tests/analyzers/test_flow_vulnerability_analyzer.py` (failed flows not cached and retried; locations attached), `hindsight/tests/report/test_vulnerability_report_generator.py` (content, escaping, stats).
- Docs: `docs/DATA_FLOW_ANALYZER.md` (Step 7 caching, output files).

## Tasks

- [x] Step 7: do not cache failed flow analyses
- [x] Step 7: attach source/sink locations to findings
- [x] Vulnerability HTML report generator + template
- [x] Runner writes the HTML report
- [x] Tests
- [x] Docs

## Notes

- `FlowVulnerabilityAnalyzer` attaches `sink_category` too (needed for the card's Category field), not only the locations.
- Full test suite: 4 failures unrelated to this change (3 need `LIBCLANG_PATH`, 1 in `test_pipeline_code.py::test_per_function_failure_isolated`).
- The user's run log (`~/Desktop/log.txt`) could not be read: macOS privacy protection blocks Desktop access from the sandbox.

## Follow-up: --generate-report-from-existing-issues (confirmed by the user, 2026-11-09)

Writes the HTML report from `data_flow_analysis/vulnerabilities.json` of a previous run, without running any analysis. No failed-flow notice (that count is only known during Step 7). To keep `data_flow_analyzer.py` under 1500 lines, report writing moved to `data_flow/vulnerability_report_writer.py` and the argument parser to `data_flow/cli_args.py` (`main()` stays in `data_flow_analyzer.py`).

- [x] `data_flow/vulnerability_report_writer.py` (report path, write, load findings)
- [x] `data_flow/cli_args.py` with the new flag
- [x] `DataFlowAnalysisRunner.generate_report_from_existing_issues()` and `main()` dispatch
- [x] Tests (`hindsight/tests/analyzers/data_flow/test_report_from_existing_issues.py`)
- [x] Docs
