"""Tests for the --check-data-flows / --check-vulnerabilities wiring of the data flow analyzer."""

import pytest

from hindsight.analyzers.data_flow import llm_stages
from hindsight.analyzers.data_flow.cli_args import build_arg_parser
from hindsight.analyzers.data_flow_analyzer import DataFlowAnalysisRunner

SECURITY_STEPS = (
    "_run_external_input_analysis",
    "_run_sink_discovery_with_llm",
    "_run_sink_discovery_with_domain_understanding",
    "_run_path_discovery",
    "_run_flow_vulnerability_analysis",
)


def test_flags_default_to_off():
    args = build_arg_parser().parse_args(["--config", "c.json", "--repo", "/tmp/repo"])
    assert args.check_data_flows is False
    assert args.check_vulnerabilities is False


def test_flags_parse():
    args = build_arg_parser().parse_args(
        ["--config", "c.json", "--repo", "/tmp/repo", "--check-data-flows", "--check-vulnerabilities"]
    )
    assert args.check_data_flows is True
    assert args.check_vulnerabilities is True


def test_old_flag_is_gone():
    with pytest.raises(SystemExit):
        build_arg_parser().parse_args(["--config", "c.json", "--repo", "/tmp/repo", "--check-internal-flows"])


def _stubbed_runner(monkeypatch, tmp_path):
    """A runner whose Steps 0-3 do nothing and whose Step 4-7 / internal-flow calls
    (now free functions in `data_flow/llm_stages.py`, run inside one `asyncio.run`) are recorded."""
    runner = DataFlowAnalysisRunner()
    calls = []

    for name in ("_start_sleep_prevention", "_stop_sleep_prevention", "_ensure_directory_structure_index",
                 "_run_directory_classification"):
        monkeypatch.setattr(runner, name, lambda *a, **k: None)
    monkeypatch.setattr(runner, "get_default_ast_output_paths",
                        lambda *a, **k: {"code_insights_dir": str(tmp_path / "code_insights")})
    monkeypatch.setattr(runner, "_check_existing_ast_files", lambda *a, **k: True)
    monkeypatch.setattr(runner, "_generate_ast_call_graph", lambda *a, **k: calls.append("_generate_ast_call_graph"))
    monkeypatch.setattr(runner, "_generate_call_tree",
                        lambda *a, **k: {"call_tree": {"function": "ROOT", "children": []}, "metadata": {}})

    def async_recorder(name, result=None):
        async def _record(*args, **kwargs):
            calls.append(name)
            return result
        return _record

    def sync_recorder(name, result=None):
        def _record(*args, **kwargs):
            calls.append(name)
            return result
        return _record

    monkeypatch.setattr(llm_stages, "_run_external_input_analysis", async_recorder("_run_external_input_analysis"))
    monkeypatch.setattr(llm_stages, "_run_sink_discovery_with_llm",
                        async_recorder("_run_sink_discovery_with_llm", {"sink_functions": []}))
    monkeypatch.setattr(llm_stages, "_run_sink_discovery_with_domain_understanding",
                        sync_recorder("_run_sink_discovery_with_domain_understanding"))
    monkeypatch.setattr(llm_stages, "_run_path_discovery", sync_recorder("_run_path_discovery", [{"source": "a"}]))
    monkeypatch.setattr(llm_stages, "_run_flow_vulnerability_analysis",
                        async_recorder("_run_flow_vulnerability_analysis"))
    monkeypatch.setattr(llm_stages, "_run_internal_flow_analysis", async_recorder("_run_internal_flow_analysis", []))
    return runner, calls


def _run(runner, tmp_path, **kwargs):
    repo = tmp_path / "repos" / "App"
    repo.mkdir(parents=True)
    runner.run(config_dict={}, repo_path=str(repo), out_dir=str(tmp_path / "out"), **kwargs)


def test_data_flows_run_by_default_without_security_steps(monkeypatch, tmp_path):
    runner, calls = _stubbed_runner(monkeypatch, tmp_path)
    _run(runner, tmp_path)
    assert [c for c in calls if c != "_generate_ast_call_graph"] == ["_run_internal_flow_analysis"]


def test_check_vulnerabilities_only_runs_security_steps(monkeypatch, tmp_path):
    runner, calls = _stubbed_runner(monkeypatch, tmp_path)
    _run(runner, tmp_path, check_data_flows=False, check_vulnerabilities=True)
    assert [c for c in calls if c != "_generate_ast_call_graph"] == list(SECURITY_STEPS)
    assert "_run_internal_flow_analysis" not in calls


def test_both_checks_run_data_flows_then_security_steps(monkeypatch, tmp_path):
    runner, calls = _stubbed_runner(monkeypatch, tmp_path)
    _run(runner, tmp_path, check_data_flows=True, check_vulnerabilities=True)
    assert [c for c in calls if c != "_generate_ast_call_graph"] == [
        "_run_internal_flow_analysis", *SECURITY_STEPS
    ]


def _run_with_config(runner, tmp_path, config, **kwargs):
    repo = tmp_path / "repos" / "App"
    repo.mkdir(parents=True, exist_ok=True)
    runner.run(config_dict=config, repo_path=str(repo), out_dir=str(tmp_path / "out"), **kwargs)


def test_ast_is_rebuilt_only_when_config_filters_change(monkeypatch, tmp_path):
    runner, calls = _stubbed_runner(monkeypatch, tmp_path)
    config = {"include_directories": ["apps/StudyApp"], "exclude_directories": ["Tests"]}

    _run_with_config(runner, tmp_path, config, check_data_flows=True)  # no filters recorded yet
    assert calls.count("_generate_ast_call_graph") == 1

    _run_with_config(runner, tmp_path, config, check_data_flows=True)  # same filters: reuse
    assert calls.count("_generate_ast_call_graph") == 1

    _run_with_config(runner, tmp_path, {**config, "exclude_files": ["Gen.swift"]}, check_data_flows=True)
    assert calls.count("_generate_ast_call_graph") == 2


def test_config_filters_and_flow_limit_reach_the_analysis(monkeypatch, tmp_path):
    runner, _ = _stubbed_runner(monkeypatch, tmp_path)
    seen = {}

    async def internal_flows(ctx, config, call_tree, max_workers, async_llm_request):
        seen.update(config)
        seen["knowledge_store"] = ctx.knowledge_store
        return []

    monkeypatch.setattr(llm_stages, "_run_internal_flow_analysis", internal_flows)
    config = {"include_directories": ["apps/StudyApp"], "exclude_directories": ["Tests"], "exclude_files": ["A.m"]}
    _run_with_config(runner, tmp_path, config, include_directories=["apps/Proxy"],
                     check_data_flows=True, num_data_flows_to_analyze=7)

    assert seen["include_directories"] == ["apps/Proxy", "apps/StudyApp"]
    assert seen["exclude_files"] == ["A.m"]
    assert "Tests" in seen["exclude_directories"]
    assert seen["num_data_flows_to_analyze"] == 7
    assert seen["knowledge_store"] is not None
    assert runner.knowledge_store is None  # closed when the run ends
    assert (tmp_path / "out" / "App" / "knowledge.db").exists()


def test_num_data_flows_to_analyze_parses():
    parser = build_arg_parser()
    assert parser.parse_args(["-c", "c.json", "-r", "/r"]).num_data_flows_to_analyze is None
    assert parser.parse_args(["-c", "c.json", "-r", "/r", "--num-data-flows-to-analyze", "5"]).num_data_flows_to_analyze == 5
    with pytest.raises(SystemExit):
        parser.parse_args(["-c", "c.json", "-r", "/r", "--num-data-flows-to-analyze", "-1"])


def test_report_from_existing_internal_flow_issues_missing_file(tmp_path):
    repo = tmp_path / "repos" / "App"
    repo.mkdir(parents=True)
    success = DataFlowAnalysisRunner().generate_report_from_existing_issues(
        str(repo), str(tmp_path / "out"), check_data_flows=True
    )
    assert not success
