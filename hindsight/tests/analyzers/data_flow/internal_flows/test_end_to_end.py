"""
End-to-end test of `--check-data-flows` on the fixture repository (Phase 10).

Runs `llm_stages._run_internal_flow_analysis` with the real phase modules on
`hindsight/tests/fixtures/internal_flows/` and a scripted LLM that returns
canned contracts, findings and verdicts. Checks that every artifact and the
HTML report are written and that the scripted findings are filtered as
intended (no failure scenario → dropped, refuted → dropped).
"""

import asyncio
import json
import os
import shutil
from typing import Any, Dict, List, Optional

from hindsight.analyzers.data_flow import llm_stages
from hindsight.analyzers.data_flow.internal_flows import artifacts
from hindsight.analyzers.data_flow.internal_flows import pipeline as pipeline_module
from hindsight.analyzers.data_flow.internal_flows.pipeline import InternalFlowSettings
from hindsight.analyzers.data_flow_analyzer import DataFlowAnalysisRunner
from hindsight.utils.output_directory_provider import get_output_directory_provider

FIXTURE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))), "fixtures", "internal_flows")

_CONTRACT = {
    "parameters": [],
    "returns": {"can_be_nil": None, "valid_range": "", "units": "", "format": "",
                "sentinel_values": [], "assumptions": [], "on_error": ""},
    "state_writes": [],
    "state_reads": [],
    "error_behavior": "none",
    "threading": "",
    "side_effects": [],
}

_NIL_FINDING = {
    "category": "contract_mismatch",
    "data_item": "prop:Session.authToken",
    "file": "Session.swift",
    "line": 23,
    "summary": "logout() stores nil in authToken; sendRequest() force-unwraps it.",
    "failure_scenario": "Call logout(), then sendRequest(): authToken is nil and the force unwrap crashes.",
    "evidence": [
        {"function": "Session::logout()", "file": "Session.swift", "line": 18, "role": "writer", "detail": "authToken = nil"},
        {"function": "Session::sendRequest()", "file": "Session.swift", "line": 23, "role": "reader", "detail": "authToken!"},
    ],
    "confidence": 0.9,
}
_NO_SCENARIO_FINDING = {**_NIL_FINDING, "summary": "vague", "failure_scenario": "", "line": 24}
_REFUTED_FINDING = {**_NIL_FINDING, "summary": "control: guarded read", "line": 29}


def _block(data) -> str:
    return "```json\n" + json.dumps(data) + "\n```"


async def _scripted_llm(system_prompt, messages):
    if '"verdict"' in system_prompt:
        refuted = "control:" in messages[0]["content"]
        return _block({"verdict": "refuted" if refuted else "confirmed", "reason": "scripted"})
    if '"findings"' in system_prompt:
        if "prop:Session.authToken" in messages[0]["content"]:
            return _block({"findings": [_NIL_FINDING, _NO_SCENARIO_FINDING, _REFUTED_FINDING]})
        return _block({"findings": []})
    return _block({"contract": dict(_CONTRACT)})


def _fast_settings(config, max_workers):
    return InternalFlowSettings(max_workers=max_workers, rate_limit=100_000, retry_backoff_seconds=0)


def run_internal_flows(
    config: Dict[str, Any],
    llm_request_fn,
    call_tree: Optional[Dict[str, Any]] = None,
    max_workers: int = 2,
) -> List[Dict[str, Any]]:
    """
    Run `llm_stages._run_internal_flow_analysis` the way `run_llm_stages` does
    in production: one `LLMStageContext` and an already-available request
    callable, inside one `asyncio.run`. `llm_request_fn` stands in for the
    one shared `AsyncLLMClient` `run_llm_stages` would normally open.
    """
    runner = DataFlowAnalysisRunner()
    ctx = llm_stages.LLMStageContext(
        logger=runner.logger,
        get_data_flow_paths=runner.get_default_data_flow_paths,
        get_reports_directory=runner.get_reports_directory,
        knowledge_store=None,
    )
    return asyncio.run(
        llm_stages._run_internal_flow_analysis(
            ctx, config, call_tree or {"call_tree": {}}, max_workers, llm_request_fn
        )
    )


def test_internal_flow_pipeline_end_to_end(tmp_path, monkeypatch):
    repo = tmp_path / "repos" / "Fixture"
    shutil.copytree(FIXTURE_DIR, repo)
    out_dir = tmp_path / "out"
    get_output_directory_provider().configure(str(repo), str(out_dir))

    monkeypatch.setattr(pipeline_module.InternalFlowSettings, "from_config", staticmethod(_fast_settings))

    config = {"path_to_repo": str(repo), "astCallGraphDir": str(repo), "output_base_dir": str(out_dir)}
    issues = run_internal_flows(config, _scripted_llm, max_workers=2)

    data_flow_dir = out_dir / "Fixture" / "data_flow_analysis"
    for name in (
        artifacts.STATE_ACCESSES_FILE, artifacts.DATA_ITEMS_FILE, artifacts.DATA_FLOW_GRAPH_FILE,
        artifacts.FUNCTION_CONTRACTS_FILE, artifacts.CONTRACT_CACHE_FILE,
        artifacts.PRIORITIZED_DATA_ITEMS_FILE, artifacts.LOGIC_PRECHECK_CANDIDATES_FILE,
        artifacts.LOGIC_CHECK_CACHE_FILE, artifacts.INTERNAL_FLOW_ISSUES_FILE,
    ):
        assert (data_flow_dir / name).exists(), name
    assert any((data_flow_dir / artifacts.PROMPTS_SUBDIR).rglob("*.md"))

    # Pre-checks see the seeded nil write / force unwrap, the milliseconds/seconds writers
    # and the encode/decode key mismatch.
    candidates = json.loads((data_flow_dir / artifacts.LOGIC_PRECHECK_CANDIDATES_FILE).read_text())
    checks = {(c["check"], c["data_item"]) for c in candidates}
    assert ("nil_mismatch", "prop:Session.authToken") in checks
    assert ("units_mismatch", "prop:Session.durationSeconds") in checks
    assert any(check == "coding_key_mismatch" for check, _ in checks)

    # Only the confirmed finding with a failure scenario survives.
    assert [issue["summary"] for issue in issues] == [_NIL_FINDING["summary"]]
    assert issues[0]["verdict"] == "confirmed" and issues[0]["needs_review"] is False

    reports = list((out_dir / "Fixture" / "results" / "html_reports").glob("internal_flow_analysis_*.html"))
    assert len(reports) == 1
    assert "authToken" in reports[0].read_text()


def test_rerun_reuses_every_llm_result(tmp_path, monkeypatch):
    repo = tmp_path / "repos" / "Fixture"
    shutil.copytree(FIXTURE_DIR, repo)
    out_dir = tmp_path / "out"
    get_output_directory_provider().configure(str(repo), str(out_dir))
    monkeypatch.setattr(pipeline_module.InternalFlowSettings, "from_config", staticmethod(_fast_settings))
    config = {"path_to_repo": str(repo), "astCallGraphDir": str(repo), "output_base_dir": str(out_dir)}

    first = run_internal_flows(config, _scripted_llm, max_workers=2)

    calls: List[bool] = []

    async def _recording_llm(system_prompt, messages):
        calls.append(True)
        return await _scripted_llm(system_prompt, messages)

    second = run_internal_flows(config, _recording_llm, max_workers=2)

    assert calls == []  # fully cached: the request callable is never invoked
    assert second == first


def test_report_from_existing_internal_flow_issues(tmp_path):
    repo = tmp_path / "repos" / "Fixture"
    repo.mkdir(parents=True)
    out_dir = tmp_path / "out"
    data_flow_dir = out_dir / "Fixture" / "data_flow_analysis"
    data_flow_dir.mkdir(parents=True)
    issue = {**_NIL_FINDING, "verdict": "confirmed", "needs_review": False,
             "locations": [{"file": "Session.swift", "line": 23}], "merged_count": 1}
    (data_flow_dir / artifacts.INTERNAL_FLOW_ISSUES_FILE).write_text(json.dumps([issue]))

    success = DataFlowAnalysisRunner().generate_report_from_existing_issues(
        str(repo), str(out_dir), check_data_flows=True
    )

    assert success
    reports = list((out_dir / "Fixture" / "results" / "html_reports").glob("internal_flow_analysis_*.html"))
    assert len(reports) == 1

