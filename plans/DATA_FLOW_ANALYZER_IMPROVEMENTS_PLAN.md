# Data Flow Analyzer Improvements — Progress

## Goal

Implement every item in `docs/DATA_FLOW_ANALYZER_IMPROVEMENTS.md`.

## Decisions (confirmed by the user, 2026-11-09)

- All 5 sections are in scope.
- Step 7 results and `vulnerability_cache.json` are keyed by the full path (`" → ".join(path)`; the separator differs from the old `source|sink` keys so stale entries are never reused). Old caches are not migrated; they are re-analyzed.
- Prompts touched by this work move out of Python into Markdown files in `hindsight/core/prompts/data_flow/`. They are loaded with `read_prompt_file` (`prompt_files.py`) and filled with `.replace("{placeholder}", value)`, the same pattern as `response_challenger.py`. `prompt_builder.py` is already 1698 lines, so nothing is added to it. These prompts have no entries in `fallback_prompts.py`.
- Step 4 output gains `tainted_parameters`. Step 7 findings gain `needs_review`. No compatibility layer.

## Findings: indirect edges (item 1.3)

Investigated `cast_util.py` (libclang) and `swift_ast_util.py` (SourceKitten):

| Pattern | Edge today? |
| --- | --- |
| Calls inside blocks/closures (`dispatch_async`, `queue.async { }`, `addOperationWithBlock`) | Yes, credited to the enclosing function |
| Function pointer argument (`dispatch_async_f(q, ctx, worker)`) | Yes (`DECL_REF_EXPR`) |
| `@selector(x)` / `#selector(x)` (performSelector, target-action, NotificationCenter `addObserver:selector:`, NSTimer) | **No** |
| Delegate / protocol calls → conforming implementations | **No** (ObjC protocol calls are filtered out at extraction) |
| XPC exported interface (client → service method) | **No**. Exported methods are entry points; Step 4 must classify them as sources |
| Block-based notification observers | Only to the registering function |

Plan: add selector-reference edges as a post-processing step on `CallGraph` (F references `@selector(x)` / `#selector(x)` → F calls every repo method whose selector is `x`). Delegate/protocol and XPC edges are documented as known limitations (they need type information from the AST walkers and an AST regeneration).

## Plan

New files go in a new subpackage `hindsight/analyzers/data_flow/`. Existing flat files (`path_discovery.py`, `flow_vulnerability_analyzer.py`, ...) stay where they are; moving them is out of scope. Dependency direction: `data_flow_analyzer.py` → `data_flow/*`, `flow_vulnerability_analyzer.py` → `data_flow/flow_prompts.py`; `data_flow/*` depend only on `core/`.

1. `path_discovery.py`: record zero-length flows (source is a sink); keep expanding past real sinks (bounded by `max_path_depth`); carry `tainted_parameters` from a source map onto each flow.
2. `data_flow/selector_edges.py`: add `@selector` / `#selector` edges to the `CallGraph` before path discovery.
3. Step 4 (`external_input_analyzer.py`): prompts → `data_flow/externalInput*.md`; add `tainted_parameters` to batch/single output schemas and parsing; results become `(ext_input, reason, tainted_parameters)`; `data_flow_analyzer.py` cache + `external_input_functions.json` + call tree annotation carry the field.
4. Step 7 (`flow_vulnerability_analyzer.py`): prompts → `data_flow/flowVulnerability*.md`; key by full path; annotate each finding with `source`, `sink`, `path`, `needs_review`; pass tainted parameters and source callers (plus `shouldAcceptNewConnection` style connection-acceptance functions) into the user prompt; validation-correctness guidance; replace "a single validation step may be sufficient"; report findings with confidence >= `FLOW_VULN_MIN_REPORT_CONFIDENCE` (0.4) and flag those below `FLOW_VULN_CONFIRMED_CONFIDENCE` (0.7) as `needs_review`.
5. `data_flow/flow_prioritizer.py`: order flows by sink-category severity, then path length; return skipped counts per sink category; `data_flow_analyzer.py` logs them.
6. `cwe_catalog.yaml`: add CWE-124, 127, 130, 131, 170, 805, 806, 843, 250, 269, an audit-token-vs-PID entry, extend CWE-367; add Swift to CWE-120/122/125/787 with Swift signals.
7. Docs: document Step 7 in `docs/DATA_FLOW_ANALYZER.md`; update the step count and Output Files table; tick items in `DATA_FLOW_ANALYZER_IMPROVEMENTS.md`.

## Tests

- `tests/analyzers/test_path_discovery.py`: flip `test_no_path_when_source_is_sink`; add deeper-sink and tainted-parameter tests.
- New: `tests/analyzers/data_flow/test_selector_edges.py`, `test_flow_prioritizer.py`, `tests/analyzers/test_flow_vulnerability_analyzer.py` (fake async LLM; path keys, `needs_review`, cache), `tests/analyzers/test_external_input_analyzer.py` (parsing `tainted_parameters`), CWE catalog load test (new IDs present, valid fields).
- Run `.venv/bin/python -m pytest hindsight/tests`.

## Checklist

- [x] 1.1 Source can be a sink (zero-length flow)
- [x] 1.2 Do not stop at first sink
- [x] 1.3 Indirect edges: investigate (done, see Findings) + selector edges
- [x] 1.4 Tainted parameters (Step 4 → Step 6 → Step 7)
- [x] 2.1 Path-based result/cache keys
- [x] 2.2 Callers of the source in the Step 7 prompt
- [x] 2.3 Validation-correctness prompt guidance
- [x] 2.4 `needs_review` for lower-confidence findings
- [x] 3 Flow prioritization by severity + skipped counts per category
- [x] 4 CWE catalog additions
- [x] 5 Documentation
- [x] Prompts moved to `hindsight/core/prompts/data_flow/`
- [x] Tests pass

## Deviations and notes

- Path keys use `" → "` instead of `"|"` so a one-hop path never collides with an old `source|sink` cache key (stale entries would otherwise be reused without `needs_review` / `path`).
- `FlowVulnerabilityAnalyzer.analyze_all()` now returns results only for the requested flows; stale cache entries no longer leak into `vulnerabilities.json`.
- An existing `candidate_flows.json` is still reused by the pipeline. Delete it to get zero-length flows, deeper sinks, selector edges and `tainted_parameters` on flows.
- Full suite: 1381 passed, 10 skipped (`test_base_analyzer.py` needs `LIBCLANG_PATH` set).
