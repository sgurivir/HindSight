"""
Tests for `data_flow/llm_stages.py` (Phase 2.3 of
`docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`): `run_llm_stages` opens one
`AsyncLLMClient` and runs the internal-flow pipeline, external input
classification, sink classification, and flow vulnerability analysis in
sequence inside that one client, instead of each stage opening (and closing)
its own `AsyncLLMClient` via its own `asyncio.run(...)`.
"""

import logging

import httpx
import pytest

from hindsight.analyzers.data_flow import llm_stages


def _canned_response(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    )


def _handler(request: httpx.Request) -> httpx.Response:
    return _canned_response("ok")


def _ctx(data_flow_dir, reports_dir) -> llm_stages.LLMStageContext:
    return llm_stages.LLMStageContext(
        logger=logging.getLogger("test_llm_stages"),
        get_data_flow_paths=lambda repo, out: {"data_flow_dir": str(data_flow_dir)},
        get_reports_directory=lambda: str(reports_dir),
        knowledge_store=None,
    )


@pytest.mark.asyncio
async def test_run_llm_stages_opens_exactly_one_client_for_all_four_stages(
    tmp_path, monkeypatch, httpx_client_counter
):
    counter = httpx_client_counter(handler=_handler)
    call_order = []

    async def fake_internal_flows(ctx, config, call_tree, max_workers, async_llm_request):
        call_order.append("internal_flows")
        await async_llm_request("sp", [{"role": "user", "content": "hi"}])
        return []

    async def fake_external_input(ctx, config, call_tree, max_workers, async_llm_request):
        call_order.append("external_input")
        await async_llm_request("sp", [{"role": "user", "content": "hi"}])
        return call_tree

    async def fake_sink_discovery(ctx, config, call_tree, max_workers, async_llm_request):
        call_order.append("sink_discovery")
        await async_llm_request("sp", [{"role": "user", "content": "hi"}])
        return {"sink_functions": [{"function": "f", "category": "none"}]}

    def fake_domain_understanding(ctx, sink_results):
        call_order.append("domain_understanding")
        return sink_results

    def fake_discover_candidate_flows(ctx, config, call_tree, sink_results, force_recreate_ast):
        call_order.append("path_discovery")
        return [{"source": "a", "sink": "b"}]

    async def fake_flow_vuln(ctx, config, candidate_flows, max_workers, async_llm_request):
        call_order.append("flow_vuln")
        await async_llm_request("sp", [{"role": "user", "content": "hi"}])
        return []

    monkeypatch.setattr(llm_stages, "_run_internal_flow_analysis", fake_internal_flows)
    monkeypatch.setattr(llm_stages, "_run_external_input_analysis", fake_external_input)
    monkeypatch.setattr(llm_stages, "_run_sink_discovery_with_llm", fake_sink_discovery)
    monkeypatch.setattr(llm_stages, "_run_sink_discovery_with_domain_understanding", fake_domain_understanding)
    monkeypatch.setattr(llm_stages, "_discover_candidate_flows", fake_discover_candidate_flows)
    monkeypatch.setattr(llm_stages, "_run_flow_vulnerability_analysis", fake_flow_vuln)

    data_flow_dir = tmp_path / "data_flow_analysis"
    data_flow_dir.mkdir()
    ctx = _ctx(data_flow_dir, tmp_path / "reports")
    config = {"path_to_repo": str(tmp_path), "astCallGraphDir": str(tmp_path), "api_end_point": "http://fake"}
    call_tree = {"call_tree": {"function": "ROOT", "children": []}}

    await llm_stages.run_llm_stages(
        ctx, config, call_tree, max_workers=2,
        check_data_flows=True, check_vulnerabilities=True, force_recreate_ast=True,
    )

    assert call_order == [
        "internal_flows", "external_input", "sink_discovery", "domain_understanding",
        "path_discovery", "flow_vuln",
    ]
    assert counter.count == 1


@pytest.mark.asyncio
async def test_run_llm_stages_skips_the_client_when_nothing_would_run(tmp_path, httpx_client_counter):
    counter = httpx_client_counter(handler=_handler)
    ctx = _ctx(tmp_path, tmp_path)

    await llm_stages.run_llm_stages(
        ctx, {"path_to_repo": str(tmp_path)}, call_tree=None, max_workers=1,
        check_data_flows=False, check_vulnerabilities=False, force_recreate_ast=False,
    )

    assert counter.count == 0


@pytest.mark.asyncio
async def test_run_llm_stages_data_flows_only_does_not_run_security_steps(tmp_path, monkeypatch, httpx_client_counter):
    counter = httpx_client_counter(handler=_handler)
    call_order = []

    async def fake_internal_flows(ctx, config, call_tree, max_workers, async_llm_request):
        call_order.append("internal_flows")
        return []

    for name in (
        "_run_external_input_analysis", "_run_sink_discovery_with_llm",
        "_run_flow_vulnerability_analysis",
    ):
        async def _unexpected(*args, **kwargs):
            raise AssertionError("security stage must not run with check_vulnerabilities=False")
        monkeypatch.setattr(llm_stages, name, _unexpected)
    monkeypatch.setattr(llm_stages, "_run_internal_flow_analysis", fake_internal_flows)

    ctx = _ctx(tmp_path, tmp_path)
    config = {"path_to_repo": str(tmp_path)}
    call_tree = {"call_tree": {"function": "ROOT", "children": []}}

    await llm_stages.run_llm_stages(
        ctx, config, call_tree, max_workers=1,
        check_data_flows=True, check_vulnerabilities=False, force_recreate_ast=False,
    )

    assert call_order == ["internal_flows"]
    assert counter.count == 1
