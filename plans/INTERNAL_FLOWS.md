# Internal Flows (`--check-internal-flows`) — progress and interfaces

Goal and full task list: `docs/INTERNAL_FLOWS_PLAN.md` (the checklist there is the source of truth).
This file records the interfaces between phase modules, so sub-agents can build them in parallel,
plus decisions and status.

Backup of the sources before any change (the repo is not a git checkout):
`/Users/sgurivireddy/Hindsight_backups/internal_flows_2026-11-16/` (with `SHA256SUMS`).

## Layout

All new code lives in the subpackage `hindsight/analyzers/data_flow/internal_flows/`
(CLAUDE.md principle 8). Prompts live in `hindsight/core/prompts/internal_flows/*.md`, loaded with
`hindsight.core.prompts.prompt_files.read_prompt_file("internal_flows/<name>.md")`.
Tests live in `hindsight/tests/analyzers/data_flow/internal_flows/`.

| Module (in `internal_flows/` unless noted) | Phase | Owner |
| --- | --- | --- |
| `models.py`, `artifacts.py`, `llm_conversation.py`, `worker_pool.py`, `pipeline.py` | shared | main |
| `state_access.py`, `objc_access_extractor.py`, `swift_access_extractor.py`, `key_constants.py`, `function_traits.py` | 2 | agent A |
| `data_flow_graph.py`, `paired_operations.py` | 3 | agent A |
| `hindsight/tests/fixtures/internal_flows/` (fixture repo + its `merged_call_graph.json`) | 10 | agent A |
| `internal_flow_navigation.py`, `contract_schema.py`, `function_contract_analyzer.py`, `function_contract_prompts.py` | 4 | agent B |
| `data_item_prioritizer.py` | 5 | agent C |
| `logic_prechecks.py` | 6 | agent C |
| `hindsight/core/knowledge/logic_bug_catalog.py` + `logic_bug_catalog.yaml`, `work_units.py`, `logic_flow_checker.py`, `logic_flow_prompts.py` | 7 | agent D |
| `logic_finding_verifier.py`, `finding_deduper.py`, `verification_prompts.py` | 8 | agent E |
| `internal_flow_report_writer.py`, `hindsight/report/internal_flow_report/` (generator + template) | 9 | agent E |

## Shared building blocks (already written)

- `models.py`: item id helpers (`make_item_id`, `item_type_of`, `item_name_of`, `owning_class_of`),
  `StateAccess`, `FunctionFacts`, `StateAccessIndex`, `DataItem`, `PairedOperation`, constants
  `ITEM_*`, `PERSISTED_ITEM_TYPES`, `ACCESS_*`, `FLAG_*`, `LANG_*`, `PAIR_*`.
- `artifacts.py`: artifact file names, `write_json_atomic`, `read_json`, `JsonCache` (async `put`).
- `llm_conversation.py`: `run_tool_conversation(...)` → `ConversationResult(answer, turns, error)`,
  `extract_json_blocks`, `write_conversation_log` (sync; call it with `asyncio.to_thread`).
- `worker_pool.py`: `run_bounded(items, handle, max_workers)` (TaskGroup, bounded).
- `pipeline.py`: `InternalFlowPipeline` — **the calls in it are the interface each phase must provide.**

## Interfaces

### Phase 2 — `state_access.py`

```python
FunctionFilter = Callable[[str, str], bool]   # (function_name, file_path) -> include?
def extract_state_accesses(call_graph_data: list, repo_path: str, include_function: FunctionFilter) -> StateAccessIndex
def summarize_accesses(index: StateAccessIndex) -> {"by_kind": {kind: n}, "by_item_type": {type: n}}
```

`call_graph_data` is the parsed `merged_call_graph.json`: a list of
`{"file": path, "functions": [{"function": "Class::method", "context": {"start": int, "end": int, ...}, "functions_invoked": [...], ...}]}`.
Notification post = `write`, observe = `read`. Persist = `write`, load = `read`.

### Phase 3 — `data_flow_graph.py`

```python
class DataFlowGraph:
    def __init__(self, call_graph: CallGraph, index: StateAccessIndex)
    call_graph: CallGraph                    # call edges, including selector edges
    index: StateAccessIndex
    functions: Dict[str, FunctionFacts]      # index.functions
    items: Dict[str, DataItem]               # by item_id
    pairs: List[PairedOperation]
    def writers_of(self, item_id) -> List[str]          # sorted; kind == write
    def readers_of(self, item_id) -> List[str]          # sorted; kind == read
    def mutators_of(self, item_id) -> List[str]         # sorted; kind == mutate
    def accesses_to(self, item_id) -> List[StateAccess]
    def accesses_by(self, function) -> List[StateAccess]
    def items_touched_by(self, function) -> List[str]   # sorted
    def callers_of(self, function) -> List[str]         # sorted
    def callees_of(self, function) -> List[str]         # sorted
    def paths_between(self, writer, reader, max_depth=INTERNAL_FLOW_PATH_MAX_DEPTH) -> List[List[str]]
    def pairs_for_item(self, item_id) -> List[PairedOperation]
    def graph_to_dict(self) -> {"edges": [{"type": "call|write|read|mutate|post|observe|persist|load", "from": str, "to": str}]}
    def items_to_dict(self) -> {item_id: DataItem.to_dict()}
```

Tests of other phases use a small fake object with the same methods (duck typing), or build a
real `DataFlowGraph` once it exists.

### Phase 4 — contracts

```python
def select_contract_functions(graph, item_ids: List[str], max_functions: int) -> List[str]
class FunctionContractAnalyzer:
    def __init__(self, *, navigation, data_flow_graph, llm_request_fn, rate_limiter, max_workers,
                 max_tool_iterations, cache_path, prompts_dir, retry_backoff_seconds)
    failed_functions: List[str]
    async def analyze_all(self, functions: List[str]) -> Dict[str, contract]
class InternalFlowNavigationServer(CodeNavigationServer):   # internal_flow_navigation.py
    def __init__(self, *, repo_path, call_graph_data, call_graph, data_flow_graph, contracts: Dict[str, dict])
    # adds tools: get_state_accesses(symbol_id), get_item_writers(item), get_item_readers(item), get_function_contract(symbol_id)
    # `contracts` is the live dict the pipeline fills after Phase 4
```

Contract JSON (one per function; `function_contracts.json` is `{function: contract}`):

```json
{
  "function": "Cart::addItem:",
  "parameters": [{"name": "item", "can_be_nil": false, "valid_range": "", "units": "", "format": "",
                  "sentinel_values": [], "assumptions": []}],
  "returns": {"can_be_nil": null, "valid_range": "", "units": "", "format": "", "sentinel_values": [],
              "assumptions": [], "on_error": ""},
  "state_writes": [{"data_item": "prop:Cart.items", "value_shape": "", "can_be_nil": false, "units": "",
                    "format": "", "conditions": ""}],
  "state_reads": [{"data_item": "prop:Cart.total", "assumes": ["non-nil"], "assumes_non_nil": true,
                   "units": "", "format": ""}],
  "error_behavior": "throws | returns_nil | returns_default | silently_returns | logs_only | none",
  "threading": "",
  "side_effects": ["persistence", "notification", "ui_update"]
}
```

`can_be_nil` is `true`, `false` or `null` (unknown). Empty strings mean unknown.

### Phase 5 — `data_item_prioritizer.py`

```python
def prioritize_data_items(graph, max_items: int, include_patterns: List[str]) -> Tuple[List[dict], Dict[str, int]]
# selected item dict = {**DataItem.to_dict(), "score": float, "reasons": [str]}  (has "item_id")
# second value = skipped count per item type
```

### Phase 6 — `logic_prechecks.py`

```python
def run_prechecks(graph, contracts: Dict[str, dict], item_ids: Optional[Set[str]]) -> List[candidate]
```

Candidate JSON:

```json
{"check": "nil_mismatch | persisted_key_unmatched | coding_key_mismatch | notification_unmatched | pair_missing_partner | units_mismatch",
 "data_item": "prop:Cart.total", "summary": "...",
 "evidence": [{"function": "...", "file": "...", "line": 12, "snippet": "...", "role": "writer | reader | encoder | decoder | poster | observer | first | second"}]}
```

### Phase 7 — logic checks

```python
# work_units.py
@dataclass
class WorkUnit:
    unit_type: str            # "pair" | "data_item" | "hop"
    key: str
    data_items: List[str]
    functions: List[str]
    contracts: Dict[str, dict]   # contracts of `functions` that exist
    contract_hash: str           # hash of `contracts`; part of the cache key
    hints: List[dict]            # Phase 6 candidates, unconfirmed
    pair: Optional[dict] = None  # PairedOperation.to_dict() for pair units
    priority: float = 0.0
def build_work_units(graph, prioritized: List[dict], contracts, candidates, max_units: int) -> List[WorkUnit]
# logic_flow_checker.py
class LogicFlowChecker:
    def __init__(self, *, navigation, catalog, llm_request_fn, rate_limiter, max_workers,
                 max_tool_iterations, cache_path, prompts_dir)
    failed_unit_keys: List[str]
    async def check_all(self, units: List[WorkUnit]) -> List[finding]
# hindsight/core/knowledge/logic_bug_catalog.py
class LogicBugCatalog:  # like CWEStore: TOOL_NAMES, get_tool_descriptions(), execute_tool(name, params), category_ids
```

Catalog category ids: `contract_mismatch`, `inconsistent_handling`, `lost_data`, `stale_state`,
`lossy_conversion`, `ordering`, `concurrency`, `boundaries`, `asymmetric_round_trip`, `unhandled_values`.

Finding JSON (Phase 7 output, Phase 8 input):

```json
{"category": "contract_mismatch", "data_item": "prop:Session.token", "file": "Session.m", "line": 42,
 "summary": "...", "failure_scenario": "concrete inputs/state -> wrong outcome",
 "evidence": [{"function": "...", "file": "...", "line": 40, "role": "producer | consumer | writer | reader", "detail": "..."}],
 "confidence": 0.8, "unit_key": "...", "unit_type": "pair | data_item | hop"}
```

### Phase 8 — verification

```python
class LogicFindingVerifier:
    def __init__(self, *, navigation, llm_request_fn, rate_limiter, max_workers, max_tool_iterations, cache_path, prompts_dir)
    failed_keys: List[str]
    async def verify_all(self, findings) -> List[finding]   # adds "verdict" (confirmed|refuted|unverified), "verification_reason"
def finalize_findings(verified, min_report_confidence, confirmed_confidence) -> List[issue]
# drops refuted and low-confidence findings, sets needs_review, de-duplicates (finding_deduper.py);
# issue adds "needs_review": bool, "locations": [{"file", "line"}], "merged_count": int
```

A finding whose verification failed (LLM error) is kept with `verdict: "unverified"` and `needs_review: true`.

### Phase 9 — `internal_flow_report_writer.py`

```python
def write_internal_flow_report(issues, reports_dir, project_name, failed_work_count=0) -> str   # report path
def load_internal_flow_issues(data_flow_dir) -> Optional[List[dict]]   # None if missing; ValueError if malformed
def regenerate_internal_flow_report(data_flow_dir, reports_dir, project_name, logger) -> bool
```

Report file name: `internal_flow_analysis_<project>_<timestamp>.html`.

## Decisions (copied into the plan's Decision log)

- D6: The phase orchestration lives in `internal_flows/pipeline.py`, not in private methods of
  `DataFlowAnalysisRunner`: `data_flow_analyzer.py` was 1406 lines and the 1500-line limit applies.
  The runner gets one method, `_run_internal_flow_analysis`, that builds the inputs and runs the pipeline.
- D7: New modules go in the subpackage `analyzers/data_flow/internal_flows/` (and
  `report/internal_flow_report/`, `core/knowledge/logic_bug_catalog.*`) instead of the flat paths
  named in the plan, per CLAUDE.md principle 8.
- D8: No git checkout: shared-module "unchanged" checks compare SHA-256 sums with the backup.

## Status

- [x] Backup
- [x] Phase 0 test baseline, smoke tests (sample-repo analyzer runs: open)
- [x] Phase 1 wiring
- [x] Phases 2-9 (sub-agents; integrated; contract-name validation and units check fixed after integration)
- [x] Phase 10 fixture and mocked end-to-end test (real-LLM run, tuning, real-repo review: open)
- [x] Phase 11 docs (`docs/DATA_FLOW_ANALYZER.md`, module docstring, CLI epilog)
- [x] Phase 12 checksum, import and test-suite checks (real-repo reruns: open)
- [ ] Open question for the user: a sub-agent relayed a request to run both the security Steps 4-7
      and the internal flows when `--check-internal-flows` is set. That would reverse D1; not done
      until the user confirms.
