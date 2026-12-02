"""
LLM-stage orchestration for the Data Flow Analyzer (Phase 2.3 of
`docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md`).

Before this module existed, `DataFlowAnalysisRunner` called `asyncio.run(...)`
once per stage (internal flows, external input, sink discovery, flow
vulnerability), each opening its own `AsyncLLMClient` via `open_security_llm`.
`run_llm_stages` instead opens **one** client and runs every stage the caller
asked for in sequence inside that one `asyncio.run` scope, so a run makes at
most one httpx connection pool regardless of how many stages run.

Path discovery (Step 6) is a static call-graph traversal with no LLM call, so
it runs between sink discovery and flow vulnerability analysis without a
client of its own.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

from ...core.constants import (
    DATA_FLOW_ANALYZER_MAX_TOKENS,
    DATA_FLOW_ANALYZER_MODEL,
    EXTERNAL_INPUT_RATE_LIMIT,
    FLOW_VULN_RATE_LIMIT,
    NESTED_CALL_GRAPH_FILE,
    SINK_ANALYSIS_RATE_LIMIT,
)
from ...core.lang_util.code_navigation import CodeNavigationServer
from ...orchestration.pipeline_security import LLMRequestFn, open_security_llm
from ...utils.config_util import get_api_key_from_config
from .analysis_filters import should_analyze_node
from .knowledge_toolset import KnowledgeToolset
from .protocol_edges import add_protocol_edges
from .retry_failed import retry_failed_analysis
from .selector_edges import add_selector_edges


@dataclass
class LLMStageContext:
    """The pieces of `DataFlowAnalysisRunner` the LLM stages need, so they
    stay free functions instead of methods tied to the runner class."""

    logger: logging.Logger
    get_data_flow_paths: Callable[[str, Optional[str]], Dict[str, str]]
    get_reports_directory: Callable[[], str]
    knowledge_store: Optional[Any]


async def run_llm_stages(
    ctx: LLMStageContext,
    config: dict,
    call_tree: Optional[Dict[str, Any]],
    max_workers: int,
    check_data_flows: bool,
    check_vulnerabilities: bool,
    force_recreate_ast: bool,
) -> None:
    """
    Open one `AsyncLLMClient` and run every LLM-backed data-flow stage the
    caller asked for: the internal-flow pipeline (`check_data_flows`), then
    external input classification, sink classification, and flow
    vulnerability analysis (`check_vulnerabilities`).
    """
    if not (check_data_flows and call_tree) and not check_vulnerabilities:
        return

    api_key = get_api_key_from_config(config)
    model_name = config.get('data_flow_model', DATA_FLOW_ANALYZER_MODEL)
    max_tokens = config.get('max_tokens', DATA_FLOW_ANALYZER_MAX_TOKENS)

    async with open_security_llm(
        api_key=api_key,
        config=config,
        model_override=model_name,
        max_tokens_override=max_tokens,
        max_workers=max_workers,
    ) as async_llm_request:
        if check_data_flows and call_tree:
            ctx.logger.info("\n\n=== DATA FLOW ANALYSIS ===")
            await _run_internal_flow_analysis(ctx, config, call_tree, max_workers, async_llm_request)

        if not check_vulnerabilities:
            return

        if call_tree:
            ctx.logger.info("\n\n=== EXTERNAL INPUT ANALYSIS ===")
            await _run_external_input_analysis(ctx, config, call_tree, max_workers, async_llm_request)

        sink_results = None
        if call_tree:
            ctx.logger.info("\n\n=== SINK DISCOVERY ===")
            sink_results = await _run_sink_discovery_with_llm(ctx, config, call_tree, max_workers, async_llm_request)
            _run_sink_discovery_with_domain_understanding(ctx, sink_results)

        candidate_flows = _discover_candidate_flows(ctx, config, call_tree, sink_results, force_recreate_ast)

        if candidate_flows and config.get('enable_cwe_analysis', True):
            ctx.logger.info("\n\n=== FLOW VULNERABILITY ANALYSIS (CWE) ===")
            await _run_flow_vulnerability_analysis(ctx, config, candidate_flows, max_workers, async_llm_request)
        elif candidate_flows and not config.get('enable_cwe_analysis', True):
            ctx.logger.info("\n\nCWE vulnerability analysis disabled by config")


@asynccontextmanager
async def _reuse_llm(async_llm_request: LLMRequestFn) -> AsyncIterator[LLMRequestFn]:
    """Adapt an already-open request callable to the `LLMOpener` shape
    `InternalFlowPipeline` expects, so it reuses this run's one client
    instead of opening its own."""
    yield async_llm_request


def _find_function_location(call_tree: Dict[str, Any], func_name: str) -> List[Dict[str, Any]]:
    """Find the location entries for a function in the call tree."""
    def _search(node: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
        if node.get("function") == func_name:
            return node.get("location", [])
        for child in node.get("children", []):
            found = _search(child)
            if found is not None:
                return found
        return None

    result = _search(call_tree.get("call_tree", {}))
    return result if result is not None else []


# ------------------------------------------------------------------
# Internal flows (Phase 2-9: contracts, logic checks, verification, report)
# ------------------------------------------------------------------


async def _run_internal_flow_analysis(
    ctx: LLMStageContext,
    config: dict,
    call_tree: Dict[str, Any],
    max_workers: int,
    async_llm_request: LLMRequestFn,
) -> List[Dict[str, Any]]:
    """
    Check internal data flows for logic bugs (default, `--check-data-flows`).

    The phases live in `data_flow/internal_flows/` (see `InternalFlowPipeline`);
    this function builds their inputs and runs them.

    Returns:
        The verified internal-flow issues
    """
    from .internal_flows.pipeline import InternalFlowPipeline, InternalFlowSettings

    nested_call_graph_path = os.path.join(config['astCallGraphDir'], NESTED_CALL_GRAPH_FILE)
    with open(nested_call_graph_path, 'r') as f:
        call_graph_data = json.load(f)

    def include_function(function_name: str, file_path: str) -> bool:
        node = {"function": function_name, "location": [{"file_path": file_path}] if file_path else []}
        return should_analyze_node(node, config)

    pipeline = InternalFlowPipeline(
        repo_path=config['path_to_repo'],
        project_name=os.path.basename(config['path_to_repo'].rstrip('/')),
        call_graph_data=call_graph_data,
        data_flow_dir=ctx.get_data_flow_paths(
            config['path_to_repo'], config.get('output_base_dir')
        )['data_flow_dir'],
        reports_dir=ctx.get_reports_directory(),
        settings=InternalFlowSettings.from_config(config, max_workers),
        include_function=include_function,
        open_llm=lambda: _reuse_llm(async_llm_request),
        logger=ctx.logger,
        knowledge=KnowledgeToolset(ctx.knowledge_store),
    )
    result = await pipeline.run()
    ctx.logger.info(f"Internal flow analysis complete: {len(result.issues)} issues")
    if result.skipped_work_count:
        ctx.logger.info(
            f"  Units of work left for a later run by --num-data-flows-to-analyze: {result.skipped_work_count}"
        )
    return result.issues


# ------------------------------------------------------------------
# Step 4: external input classification
# ------------------------------------------------------------------


async def _run_external_input_analysis(
    ctx: LLMStageContext,
    config: dict,
    call_tree: Dict[str, Any],
    max_workers: int,
    async_llm_request: LLMRequestFn,
) -> Dict[str, Any]:
    """
    Step 4: Use LLM with MCP code navigation tools to determine which
    functions accept external (untrusted) input.

    Returns:
        Annotated call tree dict with ext_input and tainted_parameters fields
    """
    from ..external_input_analyzer import ExternalInputAnalyzer
    from ...core.constants import ModelLimits

    ctx.logger.info("Starting external input analysis with MCP code navigation...")

    ast_call_graph_dir = config['astCallGraphDir']
    nested_call_graph_path = os.path.join(ast_call_graph_dir, NESTED_CALL_GRAPH_FILE)

    with open(nested_call_graph_path, 'r') as f:
        call_graph_data = json.load(f)

    mcp_server = CodeNavigationServer(
        repo_path=config['path_to_repo'],
        call_graph_data=call_graph_data
    )
    ctx.logger.info(f"MCP server initialized with {mcp_server.graph.get_num_nodes()} symbols")

    model_name = config.get('data_flow_model', DATA_FLOW_ANALYZER_MODEL)
    context_window = ModelLimits.get_context_window(model_name)

    all_functions: List[str] = []

    def collect_functions(node: Dict[str, Any]) -> None:
        func_name = node.get("function", "")
        if func_name and func_name != "ROOT":
            if should_analyze_node(node, config):
                all_functions.append(func_name)
        for child in node.get("children", []):
            collect_functions(child)

    collect_functions(call_tree.get("call_tree", {}))
    seen: set = set()
    unique_functions = []
    for f in all_functions:
        if f not in seen:
            seen.add(f)
            unique_functions.append(f)

    ctx.logger.info(f"Functions after directory/file filtering: {len(unique_functions)}")

    data_flow_paths = ctx.get_data_flow_paths(config['path_to_repo'], config.get('output_base_dir'))
    cache_path = os.path.join(data_flow_paths['data_flow_dir'], "ext_input_cache.json")
    cached_results: Dict[str, tuple] = {}
    if os.path.exists(cache_path):
        try:
            with open(cache_path, 'r') as f:
                cache_data = json.load(f)
            for func_name, entry in cache_data.items():
                cached_results[func_name] = (
                    entry["ext_input"], entry["reason"], entry["tainted_parameters"]
                )
            ctx.logger.info(f"Loaded {len(cached_results)} cached results from {cache_path}")
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            ctx.logger.warning(f"Failed to load cache file, starting fresh: {e}")
            cached_results = {}

    failed_reasons = {"LLM request failed", "Empty LLM response", "No answer produced",
                      "Max iterations exhausted without valid answer"}
    functions_to_analyze = [
        f for f in unique_functions
        if f not in cached_results
        or cached_results[f][1] in failed_reasons
        or cached_results[f][1].startswith("Error:")
    ]

    ctx.logger.info(f"Analyzing {len(functions_to_analyze)} functions for external input "
                     f"({len(unique_functions) - len(functions_to_analyze)} cached, "
                     f"workers={max_workers}, rate_limit={EXTERNAL_INPUT_RATE_LIMIT}/min)")

    cache_lock = threading.Lock()

    def _persist_result(
        func_name: str, ext_input: bool, reason: str, tainted_parameters: List[str]
    ) -> None:
        with cache_lock:
            cached_results[func_name] = (ext_input, reason, tainted_parameters)
            cache_data = {
                fn: {"ext_input": ei, "reason": r, "tainted_parameters": tp}
                for fn, (ei, r, tp) in cached_results.items()
            }
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, 'w') as f:
                json.dump(cache_data, f, indent=2)

    if functions_to_analyze:
        analyzer = ExternalInputAnalyzer(
            mcp_server=mcp_server,
            llm_request_fn=async_llm_request,
            rate_limit=EXTERNAL_INPUT_RATE_LIMIT,
            max_workers=max_workers,
            context_window=context_window,
            on_result_callback=_persist_result,
            knowledge_store=ctx.knowledge_store,
        )

        results = await analyzer.analyze_all(functions_to_analyze)

        # Retry functions that failed due to LLM/rate-limit errors
        await retry_failed_analysis(
            analyzer=analyzer,
            results=results,
            failed_reasons=failed_reasons,
            build_retry_analyzer=lambda: ExternalInputAnalyzer(
                mcp_server=mcp_server,
                llm_request_fn=async_llm_request,
                rate_limit=EXTERNAL_INPUT_RATE_LIMIT,
                max_workers=max_workers,
                context_window=context_window,
                on_result_callback=_persist_result,
                knowledge_store=ctx.knowledge_store,
            ),
            logger=ctx.logger,
            label="external-input",
        )
    else:
        # All functions were cached — create analyzer just for annotation
        analyzer = ExternalInputAnalyzer(
            mcp_server=mcp_server,
            llm_request_fn=async_llm_request,
            rate_limit=EXTERNAL_INPUT_RATE_LIMIT,
            max_workers=max_workers,
            context_window=context_window,
            knowledge_store=ctx.knowledge_store,
        )
        results = {}

    # Merge cached results into analyzer for annotation
    all_results = dict(cached_results)
    all_results.update(results)
    analyzer._results = all_results

    annotated_tree = analyzer.annotate_call_tree(call_tree)

    output_path = os.path.join(data_flow_paths['data_flow_dir'], "call_tree_with_sources.json")
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w') as f:
        json.dump(annotated_tree, f, indent=2)

    ext_input_functions = [
        {
            "function": node["function"],
            "location": node["location"],
            "reason": all_results[node["function"]][1],
            "tainted_parameters": all_results[node["function"]][2],
        }
        for node in annotated_tree["call_tree"]["children"]
        if node.get("ext_input")
    ]
    ext_input_path = os.path.join(data_flow_paths['data_flow_dir'], "external_input_functions.json")
    with open(ext_input_path, 'w') as f:
        json.dump(ext_input_functions, f, indent=2)

    ext_count = len(ext_input_functions)
    ctx.logger.info(f"External input analysis complete: {ext_count}/{len(all_results)} functions accept external input")
    ctx.logger.info(f"Output written to: {output_path}")
    ctx.logger.info(f"External input functions written to: {ext_input_path}")

    return annotated_tree


# ------------------------------------------------------------------
# Step 5: sink discovery
# ------------------------------------------------------------------


async def _run_sink_discovery_with_llm(
    ctx: LLMStageContext,
    config: dict,
    call_tree: Dict[str, Any],
    max_workers: int,
    async_llm_request: LLMRequestFn,
) -> Dict[str, Any]:
    """
    Use LLM with MCP code navigation tools to determine which functions are
    security-relevant data sinks. Mirrors `_run_external_input_analysis`.

    Returns:
        Dict with sink analysis results and annotated call tree
    """
    from ..sink_analyzer import SinkAnalyzer
    from ...core.constants import ModelLimits

    ctx.logger.info("Starting sink discovery with LLM...")

    ast_call_graph_dir = config['astCallGraphDir']
    nested_call_graph_path = os.path.join(ast_call_graph_dir, NESTED_CALL_GRAPH_FILE)

    with open(nested_call_graph_path, 'r') as f:
        call_graph_data = json.load(f)

    mcp_server = CodeNavigationServer(
        repo_path=config['path_to_repo'],
        call_graph_data=call_graph_data
    )
    ctx.logger.info(f"MCP server initialized with {mcp_server.graph.get_num_nodes()} symbols")

    model_name = config.get('data_flow_model', DATA_FLOW_ANALYZER_MODEL)
    context_window = ModelLimits.get_context_window(model_name)

    all_functions: List[str] = []

    def collect_functions(node: Dict[str, Any]) -> None:
        func_name = node.get("function", "")
        if func_name and func_name != "ROOT":
            if should_analyze_node(node, config):
                all_functions.append(func_name)
        for child in node.get("children", []):
            collect_functions(child)

    collect_functions(call_tree.get("call_tree", {}))
    seen: set = set()
    unique_functions = []
    for f in all_functions:
        if f not in seen:
            seen.add(f)
            unique_functions.append(f)

    ctx.logger.info(f"Functions after directory/file filtering: {len(unique_functions)}")

    data_flow_paths = ctx.get_data_flow_paths(config['path_to_repo'], config.get('output_base_dir'))
    cache_path = os.path.join(data_flow_paths['data_flow_dir'], "sink_cache.json")
    cached_results: Dict[str, tuple] = {}
    if os.path.exists(cache_path):
        try:
            with open(cache_path, 'r') as f:
                cache_data = json.load(f)
            for func_name, entry in cache_data.items():
                cached_results[func_name] = (
                    entry["is_sink"], entry["reason"], entry.get("category", "none")
                )
            ctx.logger.info(f"Loaded {len(cached_results)} cached sink results from {cache_path}")
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            ctx.logger.warning(f"Failed to load sink cache, starting fresh: {e}")
            cached_results = {}

    failed_reasons = {"LLM request failed", "Empty LLM response", "No answer produced",
                      "Max iterations exhausted without valid answer"}
    functions_to_analyze = [
        f for f in unique_functions
        if f not in cached_results
        or cached_results[f][1] in failed_reasons
        or cached_results[f][1].startswith("Error:")
    ]

    ctx.logger.info(f"Analyzing {len(functions_to_analyze)} functions for sinks "
                     f"({len(unique_functions) - len(functions_to_analyze)} cached, "
                     f"workers={max_workers}, rate_limit={SINK_ANALYSIS_RATE_LIMIT}/min)")

    cache_lock = threading.Lock()

    def _persist_result(func_name: str, is_sink: bool, reason: str, category: str) -> None:
        with cache_lock:
            cached_results[func_name] = (is_sink, reason, category)
            cache_data = {
                fn: {"is_sink": s, "reason": r, "category": c}
                for fn, (s, r, c) in cached_results.items()
            }
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, 'w') as f:
                json.dump(cache_data, f, indent=2)

    if functions_to_analyze:
        analyzer = SinkAnalyzer(
            mcp_server=mcp_server,
            llm_request_fn=async_llm_request,
            rate_limit=SINK_ANALYSIS_RATE_LIMIT,
            max_workers=max_workers,
            context_window=context_window,
            on_result_callback=_persist_result,
            knowledge_store=ctx.knowledge_store,
        )

        results = await analyzer.analyze_all(functions_to_analyze)

        await retry_failed_analysis(
            analyzer=analyzer,
            results=results,
            failed_reasons=failed_reasons,
            build_retry_analyzer=lambda: SinkAnalyzer(
                mcp_server=mcp_server,
                llm_request_fn=async_llm_request,
                rate_limit=SINK_ANALYSIS_RATE_LIMIT,
                max_workers=max_workers,
                context_window=context_window,
                on_result_callback=_persist_result,
                knowledge_store=ctx.knowledge_store,
            ),
            logger=ctx.logger,
            label="sink",
        )
    else:
        analyzer = SinkAnalyzer(
            mcp_server=mcp_server,
            llm_request_fn=async_llm_request,
            rate_limit=SINK_ANALYSIS_RATE_LIMIT,
            max_workers=max_workers,
            context_window=context_window,
            knowledge_store=ctx.knowledge_store,
        )
        results = {}

    all_results = dict(cached_results)
    all_results.update(results)
    analyzer._results = all_results

    sink_functions = []
    for func_name, (is_sink, reason, category) in all_results.items():
        if is_sink:
            location = _find_function_location(call_tree, func_name)
            sink_functions.append({
                "function": func_name,
                "location": location,
                "reason": reason,
                "category": category,
            })

    data_sinks_path = os.path.join(data_flow_paths['data_flow_dir'], "data_sinks.json")
    os.makedirs(os.path.dirname(data_sinks_path), exist_ok=True)
    with open(data_sinks_path, 'w') as f:
        json.dump(sink_functions, f, indent=2)

    sink_count = len(sink_functions)
    ctx.logger.info(f"Sink discovery complete: {sink_count}/{len(all_results)} functions are sinks")
    ctx.logger.info(f"Data sinks written to: {data_sinks_path}")

    return {
        "all_results": all_results,
        "sink_functions": sink_functions,
        "analyzer": analyzer,
    }


def _run_sink_discovery_with_domain_understanding(
    ctx: LLMStageContext,
    sink_results: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Stage 2: Refine sink discovery using domain-specific understanding.

    Currently a no-op placeholder. Future implementation will use domain
    context (e.g., "this is a time daemon" or "this is a web server") to
    adjust sink classifications.

    Returns:
        The sink_results dict, unchanged.
    """
    ctx.logger.info("Sink discovery with domain understanding: no-op (not yet implemented)")
    return sink_results


# ------------------------------------------------------------------
# Step 6: path discovery (no LLM — static graph traversal)
# ------------------------------------------------------------------


def _discover_candidate_flows(
    ctx: LLMStageContext,
    config: dict,
    call_tree: Optional[Dict[str, Any]],
    sink_results: Optional[Dict[str, Any]],
    force_recreate_ast: bool,
) -> Optional[List[Dict[str, Any]]]:
    """Load `candidate_flows.json` if it is still fresh, otherwise (re)run path discovery."""
    if not (call_tree and sink_results):
        return None

    data_flow_paths = ctx.get_data_flow_paths(config['path_to_repo'], config.get('output_base_dir'))
    candidate_flows_path = os.path.join(data_flow_paths['data_flow_dir'], "candidate_flows.json")
    if not force_recreate_ast and os.path.exists(candidate_flows_path):
        ctx.logger.info("\n\n=== PATH DISCOVERY (Source → Sink) ===")
        ctx.logger.info("Existing candidate_flows.json found - loading")
        with open(candidate_flows_path, 'r') as f:
            return json.load(f)

    ctx.logger.info("\n\n=== PATH DISCOVERY (Source → Sink) ===")
    return _run_path_discovery(ctx, config, call_tree, sink_results)


def _run_path_discovery(
    ctx: LLMStageContext,
    config: dict,
    call_tree: Dict[str, Any],
    sink_results: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """
    Step 6: Static path discovery — find call paths from sources to sinks.

    Returns:
        List of candidate flow dicts
    """
    from ...core.constants import (
        PATH_DISCOVERY_MAX_DEPTH,
        PATH_DISCOVERY_MAX_EXPANSIONS_PER_SOURCE,
        PATH_DISCOVERY_MAX_PATHS_PER_PAIR,
        PATH_DISCOVERY_MAX_TOTAL_PATHS,
        PROTOCOL_EDGES_MAX_FAN_OUT,
    )
    from ...core.lang_util.call_graph_util import load_call_graph_from_json
    from ..path_discovery import PathDiscovery

    ctx.logger.info("Starting static path discovery (source → sink)...")

    ast_call_graph_dir = config['astCallGraphDir']
    nested_call_graph_path = os.path.join(ast_call_graph_dir, NESTED_CALL_GRAPH_FILE)

    with open(nested_call_graph_path, 'r') as f:
        call_graph_data = json.load(f)

    call_graph = load_call_graph_from_json(call_graph_data)
    ctx.logger.info(f"Call graph loaded: {call_graph.get_num_nodes()} nodes, {call_graph.get_num_edges()} edges")
    add_selector_edges(call_graph, call_graph_data, config['path_to_repo'])
    add_protocol_edges(
        call_graph, call_graph_data, config['path_to_repo'],
        fan_out_cap=config.get('protocol_edges_max_fan_out', PROTOCOL_EDGES_MAX_FAN_OUT),
    )

    source_functions: set = set()
    tainted_parameters_by_source: Dict[str, List[str]] = {}

    def collect_sources(node: Dict[str, Any]) -> None:
        if node.get("ext_input"):
            func_name = node.get("function", "")
            if func_name:
                source_functions.add(func_name)
                tainted_parameters_by_source[func_name] = node.get("tainted_parameters", [])
        for child in node.get("children", []):
            collect_sources(child)

    collect_sources(call_tree.get("call_tree", {}))

    data_flow_paths = ctx.get_data_flow_paths(config['path_to_repo'], config.get('output_base_dir'))
    ext_cache_path = os.path.join(data_flow_paths['data_flow_dir'], "ext_input_cache.json")
    if os.path.exists(ext_cache_path):
        with open(ext_cache_path, 'r') as f:
            ext_cache = json.load(f)
        for func_name, entry in ext_cache.items():
            if entry.get("ext_input"):
                source_functions.add(func_name)
                tainted_parameters_by_source[func_name] = entry.get("tainted_parameters", [])

    sink_function_map: Dict[str, str] = {}
    for sink_entry in sink_results.get("sink_functions", []):
        sink_function_map[sink_entry["function"]] = sink_entry.get("category", "unknown")

    ctx.logger.info(f"Sources: {len(source_functions)}, Sinks: {len(sink_function_map)}")

    max_depth = config.get('path_discovery_max_depth', PATH_DISCOVERY_MAX_DEPTH)
    max_per_pair = config.get('path_discovery_max_paths_per_pair', PATH_DISCOVERY_MAX_PATHS_PER_PAIR)
    max_total = config.get('path_discovery_max_total_paths', PATH_DISCOVERY_MAX_TOTAL_PATHS)
    max_expansions = config.get(
        'path_discovery_max_expansions_per_source', PATH_DISCOVERY_MAX_EXPANSIONS_PER_SOURCE
    )

    discoverer = PathDiscovery(
        call_graph=call_graph,
        max_path_depth=max_depth,
        max_paths_per_pair=max_per_pair,
        max_total_paths=max_total,
        max_expansions_per_source=max_expansions,
    )

    candidate_flows = discoverer.discover_paths(source_functions, sink_function_map)

    for flow in candidate_flows:
        flow["source_location"] = _find_function_location(call_tree, flow["source"])
        flow["sink_location"] = _find_function_location(call_tree, flow["sink"])
        flow["tainted_parameters"] = tainted_parameters_by_source.get(flow["source"], [])

    output_path = os.path.join(data_flow_paths['data_flow_dir'], "candidate_flows.json")
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w') as f:
        json.dump(candidate_flows, f, indent=2)

    stats = discoverer.get_statistics(candidate_flows)
    stats_path = os.path.join(data_flow_paths['data_flow_dir'], "path_discovery_statistics.json")
    with open(stats_path, 'w') as f:
        json.dump(stats, f, indent=2)

    ctx.logger.info(f"Path discovery complete:")
    ctx.logger.info(f"  Candidate flows: {stats['total_candidate_flows']}")
    ctx.logger.info(f"  Unique (source, sink) pairs: {stats['unique_pairs']}")
    ctx.logger.info(f"  Unique sources with paths: {stats['unique_sources']}")
    ctx.logger.info(f"  Unique sinks reached: {stats['unique_sinks']}")
    if discoverer.truncated_sources:
        ctx.logger.info(
            f"  Sources with exploration capped at {max_expansions} partial paths: "
            f"{len(discoverer.truncated_sources)}"
        )
    if stats['path_length_distribution']:
        ctx.logger.info(f"  Path lengths: {stats['path_length_distribution']}")
    if stats['flows_by_sink_category']:
        top_cats = list(stats['flows_by_sink_category'].items())[:5]
        ctx.logger.info(f"  Top sink categories: {dict(top_cats)}")
    ctx.logger.info(f"  Output: {output_path}")

    return candidate_flows


# ------------------------------------------------------------------
# Step 7: flow vulnerability analysis
# ------------------------------------------------------------------


async def _run_flow_vulnerability_analysis(
    ctx: LLMStageContext,
    config: dict,
    candidate_flows: List[Dict[str, Any]],
    max_workers: int,
    async_llm_request: LLMRequestFn,
) -> List[Dict[str, Any]]:
    """
    Step 7: LLM-based vulnerability analysis of candidate data flow paths.

    For each candidate flow, the LLM queries the CWE catalog to find relevant
    weakness patterns, reads code along the path, and determines whether
    untrusted data reaches the sink without adequate sanitization.

    Returns:
        List of vulnerability findings (lower-confidence ones have needs_review=True)
    """
    from ..flow_vulnerability_analyzer import FlowVulnerabilityAnalyzer
    from ...core.knowledge.cwe_store import CWEStore
    from ...core.constants import ModelLimits
    from .flow_prioritizer import prioritize_flows
    from .service_exposure import discover_service_exposure
    from .vulnerability_report_writer import write_vulnerability_report
    from ...core.constants import FLOW_VULN_MAX_FLOWS_TO_ANALYZE

    ctx.logger.info("Starting flow vulnerability analysis (CWE anti-pattern detection)...")

    if not candidate_flows:
        ctx.logger.info("No candidate flows to analyze")
        return []

    max_flows = config.get("flow_vuln_max_flows", FLOW_VULN_MAX_FLOWS_TO_ANALYZE)
    flows_to_analyze, skipped_by_category = prioritize_flows(candidate_flows, max_flows)

    if skipped_by_category:
        ctx.logger.info(
            f"Capped at {max_flows} flows (from {len(candidate_flows)} candidates), "
            f"prioritizing severe sink categories, then shortest paths"
        )
        ctx.logger.info(f"  Skipped flows by sink category: {skipped_by_category}")

    cwe_store = CWEStore()
    ctx.logger.info(f"CWE catalog loaded: {cwe_store.entry_count} entries")

    ast_call_graph_dir = config['astCallGraphDir']
    nested_call_graph_path = os.path.join(ast_call_graph_dir, NESTED_CALL_GRAPH_FILE)

    with open(nested_call_graph_path, 'r') as f:
        call_graph_data = json.load(f)

    mcp_server = CodeNavigationServer(
        repo_path=config['path_to_repo'],
        call_graph_data=call_graph_data
    )
    ctx.logger.info(f"MCP server initialized with {mcp_server.graph.get_num_nodes()} symbols")

    model_name = config.get('data_flow_model', DATA_FLOW_ANALYZER_MODEL)
    context_window = ModelLimits.get_context_window(model_name)

    data_flow_paths = ctx.get_data_flow_paths(config['path_to_repo'], config.get('output_base_dir'))
    cache_path = os.path.join(data_flow_paths['data_flow_dir'], "vulnerability_cache.json")
    prompts_dir = os.path.join(data_flow_paths['data_flow_dir'], "prompts_sent")

    service_exposure = discover_service_exposure(config['path_to_repo'], ctx.logger)
    try:
        exposure_path = os.path.join(data_flow_paths['data_flow_dir'], "service_exposure.json")
        with open(exposure_path, 'w') as f:
            json.dump(service_exposure.to_dict(), f, indent=2)
        ctx.logger.info(f"Service exposure written to: {exposure_path}")
    except Exception as exc:
        ctx.logger.warning(f"Could not write service exposure artifact: {exc}")

    ctx.logger.info(
        f"Analyzing {len(flows_to_analyze)} flows for vulnerabilities "
        f"(workers={max_workers}, rate_limit={FLOW_VULN_RATE_LIMIT}/min)"
    )

    analyzer = FlowVulnerabilityAnalyzer(
        mcp_server=mcp_server,
        cwe_store=cwe_store,
        llm_request_fn=async_llm_request,
        rate_limit=FLOW_VULN_RATE_LIMIT,
        max_workers=max_workers,
        context_window=context_window,
        prompts_dir=prompts_dir,
        cache_path=cache_path,
        knowledge=KnowledgeToolset(ctx.knowledge_store),
        service_exposure=service_exposure,
    )
    all_results = await analyzer.analyze_all(flows_to_analyze, config.get("num_data_flows_to_analyze"))
    failed_flow_keys, skipped_flow_keys = analyzer.failed_flow_keys, analyzer.skipped_flow_keys

    all_vulns: List[Dict[str, Any]] = [
        vuln for vulns in all_results.values() for vuln in vulns
        if should_analyze_node({"location": vuln.get("sink_location") or []}, config)
    ]

    output_path = os.path.join(data_flow_paths['data_flow_dir'], "vulnerabilities.json")
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w') as f:
        json.dump(all_vulns, f, indent=2)

    vuln_count = len(all_vulns)
    needs_review_count = sum(1 for v in all_vulns if v.get("needs_review"))
    flows_with_vulns = sum(1 for v in all_results.values() if v)
    ctx.logger.info(f"Flow vulnerability analysis complete:")
    ctx.logger.info(f"  Total vulnerabilities found: {vuln_count} ({needs_review_count} need review)")
    ctx.logger.info(f"  Flows with vulnerabilities: {flows_with_vulns}/{len(all_results)}")
    if all_vulns:
        severity_counts = {}
        for v in all_vulns:
            sev = v.get("severity", "unknown")
            severity_counts[sev] = severity_counts.get(sev, 0) + 1
        ctx.logger.info(f"  By severity: {severity_counts}")
    if failed_flow_keys:
        ctx.logger.warning(
            f"  Flows whose analysis failed (not cached, analyzed again on the next run): {len(failed_flow_keys)}"
        )
    if skipped_flow_keys:
        ctx.logger.info(
            f"  Flows left for a later run by --num-data-flows-to-analyze: {len(skipped_flow_keys)}"
        )
    ctx.logger.info(f"  Output: {output_path}")

    report_path = write_vulnerability_report(
        all_vulns, ctx.get_reports_directory(),
        os.path.basename(config['path_to_repo'].rstrip('/')), len(failed_flow_keys),
    )
    ctx.logger.info(f"  HTML report: {report_path}")

    return all_vulns
