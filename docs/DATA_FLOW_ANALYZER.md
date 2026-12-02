# Data Flow Analyzer

The Data Flow Analyzer generates hierarchical call trees from AST-based call graphs (Steps 1-3) and then runs one or both of two checks:

- **Data flows** (default, `--check-data-flows`): finds logic bugs where pieces of code disagree about the same data. See "Data Flows" below.
- **Vulnerabilities** (`--check-vulnerabilities`): combines LLM-driven classification (Steps 4-5), graph-based path discovery (Step 6) and LLM-driven vulnerability analysis against a CWE catalog (Step 7) to find call paths where untrusted data flows from external input sources to security-sensitive sinks without adequate validation.

With no check flag, only the data flow check runs. `--check-vulnerabilities` alone runs only the vulnerability check. Pass both flags to run both in one run.

## Usage

```bash
# Check data flows for logic bugs (default)
python -m hindsight.analyzers.data_flow_analyzer \
    --config config.json \
    --repo /path/to/repo \
    --out-dir ~/llm_artifacts

# Check for security vulnerabilities (Steps 4-7) only
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo --check-vulnerabilities

# Run both checks
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo \
    --check-data-flows --check-vulnerabilities

# Force AST regeneration
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo --force-recreate-ast

# Custom depth and directory filters
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo \
    --max-call-depth 30 \
    --include-directories src lib \
    --exclude-directories test vendor

# Custom parallel workers for external input analysis
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo --check-vulnerabilities --workers 8

# Stop the vulnerability check after path discovery (skip Step 7)
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo --check-vulnerabilities --no-cwe-analysis

# Regenerate the data flow HTML report from the previous run's findings, without running any analysis
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo \
    --out-dir ~/llm_artifacts --generate-report-from-existing-issues

# Regenerate the vulnerability HTML report from the previous run's findings, without running any analysis
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo \
    --out-dir ~/llm_artifacts --check-vulnerabilities --generate-report-from-existing-issues

# Let the LLM analyze at most 25 new data flows in this run; results cached by earlier runs are still reported
python -m hindsight.analyzers.data_flow_analyzer --config config.json --repo /path/to/repo \
    --num-data-flows-to-analyze 25
```

## Directory and File Filters

`include_directories`, `exclude_directories` and `exclude_files` from the `--config` JSON are merged with the matching command-line options and apply to every step (`data_flow/analysis_filters.py`):

- AST generation and directory classification read them.
- Steps 4-5 and the internal-flow phases only analyze functions that pass them; Phase 4 only writes contracts for such functions.
- Issues located in an excluded file (internal flows) or with their sink in an excluded file (Step 7) are not reported.
- `analysis_filters.json` records the filters the AST, call tree and candidate flows were built with. When the filters change, or were not recorded, the next run rebuilds these artifacts instead of reusing ones that cover other directories.

## Reproduction Steps

Every issue in both HTML reports has a "Steps to Reproduce" list: the sequence of events that makes the issue happen, each with its file and line range when one applies. The LLM writes them (`core/prompts/shared/reproductionSteps.md`); the internal-flow verifier corrects them when it confirms an issue. In `internal_flow_issues.json` and `vulnerabilities.json` they are stored as `reproduction_steps: [{"step", "file", "start_line", "end_line", "function"}]` (`data_flow/reproduction_steps.py`). A cached LLM result with a finding that has no `reproduction_steps` is analyzed again, so its issues get steps.

## Knowledge Store

The LLM phases (Step 7, contracts, logic checks, verification) can call `lookup_knowledge` and `store_knowledge` on the per-repo SQLite FTS5 knowledge store `<out-dir>/<repo-name>/knowledge.db` (`data_flow/knowledge_toolset.py`). The prompts include `core/prompts/shared/knowledgeStore.md`, which tells the LLM to look up a function before it reads the source and to store what it learns (function summaries and cross-function invariants, never issues). Data flow knowledge uses the `code` subject, so it is shared with the code analyzer (and cleared by its `--force-llm`).

## Pipeline

`DataFlowAnalysisRunner.run()` executes seven steps:

### Step 1: Directory Classification

Uses `DirectoryClassifier` (static rules + LLM-based classification) to identify directories to exclude from analysis (vendor code, generated files, tests, etc.). Results are merged with user-provided `--include-directories` and `--exclude-directories`.

### Step 2: AST Call Graph Generation

Generates (or reuses cached) AST-based call graphs for the repository. Output is a `nested_call_graph.json` file mapping each function to its callees with source location metadata (file path, start/end lines).

Skipped if existing AST files are detected (unless `--force-recreate-ast` is set).

### Step 3: Call Tree Generation

Handled by `CallTreeGenerator` (`hindsight/core/lang_util/call_tree_util.py`):

1. **Load** — Parses `nested_call_graph.json` into a `CallGraph` (nodes + directed edges).
2. **Extract implementations** — Builds a map from function names to their source locations (file, line range).
3. **Break cycles** (`create_dag()`) — Computes bottom-up levels for all nodes, then only keeps edges that go from higher-level to strictly lower-level nodes. This produces a DAG while preserving the most semantically meaningful relationships.
4. **Compute subtree depths** — Single O(N+E) bottom-up pass using Kahn's algorithm (topological sort). Each node's depth = max(children depths) + 1.
5. **Build tree** — Starting from DAG root nodes (no incoming edges), recursively constructs tree nodes. Children are sorted by subtree depth (deepest first) so the most complex call chains appear at the top.
6. **Output** — Writes `call_tree.json`, `call_tree.txt` (tree-style indentation), and `call_graph_statistics.json`.

### Step 4: External Input Analysis (LLM — Batched)

Uses an LLM to classify each function as accepting external input or not. This step identifies entry points where untrusted data enters the application.

**How it works (batched mode):**

1. A `CodeNavigationServer` is initialized with the call graph data.
2. All function bodies are **pre-fetched** from the MCP server upfront.
3. Functions are grouped into **batches of up to 8** (configurable via `EXTERNAL_INPUT_BATCH_SIZE`), with each batch sized to fit within the model's context window token budget.
4. Each function in a batch is assigned a **short UUID** (8-char hex) so the LLM's structured response can be reliably correlated back to the correct function.
5. The LLM receives all function bodies in a single prompt and responds with a **JSON array** containing one `{id, ext_input, tainted_parameters, reason}` object per function.
6. Any functions missing from the batch response are **retried individually** using the single-function fallback (iterative tool-calling mode).
7. Results are merged back into the call tree as `ext_input: true/false` and `tainted_parameters` on each node.

**Tainted parameters:**

For each source, the LLM names exactly which values carry untrusted content: parameter names (e.g. `data`, `length`), or, for functions that read external data directly, the receiving variable and its origin (e.g. `buffer (from recv)`). The list is always empty when `ext_input` is false. Step 6 copies the list onto each candidate flow, and Step 7 asks the LLM to follow those specific values along the path.

**Prompts:** `hindsight/core/prompts/data_flow/externalInput*.md` (the shared classification criteria are in `externalInputCriteria.md`), loaded by `hindsight/analyzers/data_flow/external_input_prompts.py`.

**Why batching:**

- Reduces total LLM API requests by ~8x (e.g., 152 functions → ~19 requests instead of 152)
- Avoids hitting rate limits (160 requests per 4-minute window)
- Each batch is a single-turn request (no multi-turn tool calling needed since bodies are pre-fetched)

**Batch sizing — context window safety:**

Batches respect both a hard cap (`batch_size=8`) and a dynamic token budget:
- Token budget = `context_window × 0.5` (leaves 50% for output and safety margin)
- Token estimation: ~4 chars per token
- If a single large function body would push the batch over budget, the batch is finalized early
- Configured via constants: `EXTERNAL_INPUT_BATCH_SIZE`, `EXTERNAL_INPUT_TOKEN_BUDGET_RATIO`, `EXTERNAL_INPUT_CHARS_PER_TOKEN`

**UUID correlation:**

Each function in a batch gets a unique 8-char hex ID (e.g., `a1b2c3d4`). The prompt includes this ID alongside the function name and body. The LLM is instructed to echo the ID back in its response array, enabling unambiguous correlation even if function names are similar or the LLM reorders results.

**Fallback to single-function mode:**

If the LLM's batch response is missing entries for some functions (e.g., it skipped one or the JSON was partially malformed), those functions are automatically retried using the original single-function iterative approach with MCP tool access.

**External input sources considered:**
- User input (UI fields, CLI args, stdin)
- Network data (HTTP requests, WebSocket, RPC, external API responses)
- File system data from user-controlled paths
- IPC from untrusted processes
- Environment variables that can be user-controlled
- Database fields storing user-provided data (indirect)

**Priority classification guidance:**

The analyzer uses priority-based guidance to focus on inputs that represent real attack surfaces and deprioritize framework-constrained inputs that carry no attacker-controlled content.

*High priority (classified as ext_input=true):*

| Category | Rationale |
|----------|-----------|
| Network response/request handlers | Attacker-controlled server or client data |
| URL scheme / deep link / universal link handlers | Attacker-crafted URLs |
| File/document import handlers | Attacker-crafted file content |
| Clipboard/pasteboard reads | Cross-app data injection |
| Deserialization of complex objects from persistence | Type confusion, code execution |
| IPC/XPC/RPC boundaries | Privilege escalation vectors |
| Push notification payload handlers | Server-controlled content |
| Free-form text input flowing into queries/URLs/commands/paths | Injection |
| WebView/JavaScript bridge callbacks | Web-to-native attacks |
| Voice assistant / intent handlers with parameters | Crafted invocations |
| Share extension / app extension input contexts | Untrusted app data |
| Activity continuation / handoff payloads | Crafted activity data |

*Low priority (classified as ext_input=false — deprioritized):*

| Category | Rationale |
|----------|-----------|
| Selection callbacks with framework-bounded index/position | Index constrained by data source, no content |
| Toggle/switch callbacks (boolean only) | No attacker-controlled content possible |
| Segment/slider/stepper callbacks (bounded numeric) | Value range enforced by framework |
| Lifecycle callbacks with no meaningful parameters | No data flows through |
| Internal notification/event observers (same process) | Trusted origin |
| Gesture recognizers carrying only position/state | No user-supplied content |
| Pure UI configuration/layout methods | Internal model data only |
| Simple reads of primitive types from app-managed local storage | App controls the persisted values |

*Key distinction:* The critical question is "Can an attacker control the CONTENT flowing through this input?" A bounded index selected from a list the app itself populates is not attacker-controlled. A URL opened from an external source IS attacker-controlled. The analyzer focuses on content, not on whether a human triggered the action.

**MCP Tools available to the LLM (single-function fallback only):**

| Tool | Description |
|------|-------------|
| `search_symbol` | Search functions by name substring (up to 20 results) |
| `get_symbol` | Get full info: locations, callers, callees |
| `get_function_body` | Read the source code of a function |
| `get_file_ast` | List all functions defined in a file |
| `get_callers` | Get all functions that call a given function |
| `get_callees` | Get all functions called by a given function |
| `find_references` | Combined view: implementations + callers + callees |

**Output:**

- `call_tree_with_sources.json` — same schema as `call_tree.json` with added `ext_input` (boolean) and `tainted_parameters` (list of strings) fields on each node.
- `external_input_functions.json` — flat list of `{function, location, reason, tainted_parameters}` for every source.
- `ext_input_cache.json` — `{function: {ext_input, reason, tainted_parameters}}`. A cache without `tainted_parameters` fails to load and every function is classified again.

### Step 5: Sink Discovery (LLM — Batched)

Uses an LLM to classify each function as a security-relevant data sink or not. A "sink" is a function where, if attacker-controlled data reaches it, harm could occur (code execution, data corruption, privilege escalation, etc.).

**How it works:**

The architecture mirrors Step 4 (same batched + fallback approach, same MCP tools, same rate limiting and caching):

1. All functions in the call tree are candidates.
2. Functions are grouped into batches of up to 8, with token-budget-aware sizing.
3. The LLM classifies each function as `{is_sink: bool, reason: str, category: str}`.
4. Missing batch entries are retried in single-function fallback mode.
5. Results are cached in `sink_cache.json` for incremental reruns.

**Two-pass design:**

- **Pass 1 (Generic LLM):** Classifies functions using the 18 security-relevant sink categories below.
- **Pass 2 (Domain Refinement):** Placeholder for future domain-specific adjustment (e.g., promoting sinks relevant to "this is a time daemon" or demoting false positives in a read-only service). Currently a no-op.

**Sink categories (18):**

| Category | Examples |
|----------|----------|
| `process_execution` | system(), eval(), exec(), dlopen/dlsym |
| `file_system_write` | write, create, delete, chmod, symlinks |
| `network_output` | HTTP responses, socket writes, DNS with attacker hostnames |
| `database_write` | SQL INSERT/UPDATE/DELETE, NoSQL mutations, key-value stores |
| `memory_operation` | memcpy, memmove, strncpy, malloc with attacker-controlled size |
| `deserialization` | NSKeyedUnarchiver, pickle.load, JSON.parse with type coercion |
| `authentication_authorization` | Password verification, token validation, permission checks |
| `cryptographic_operation` | Key derivation, encryption/decryption, signature verification |
| `system_state_modification` | settimeofday, system config changes |
| `ipc_output` | XPC messages, D-Bus signals, Binder intents |
| `logging_with_user_data` | printf/syslog with format strings from external data |
| `dynamic_dispatch` | NSSelectorFromString, Class.forName, reflection with user strings |
| `url_path_construction` | String concatenation for URLs/file paths (SSRF, path traversal) |
| `query_construction` | SQL/LDAP/XPath/GraphQL injection, command injection, ReDoS |
| `markup_generation` | HTML/XML/JS template rendering with user variables (XSS) |
| `privilege_boundary` | setuid/setgid, sandbox transitions, entitlement verification |
| `resource_allocation` | Thread/FD/socket creation with attacker-controlled count (DoS) |
| `notification_broadcast` | CFNotificationCenter, Android broadcasts, D-Bus signals |

**Priority guidance:**

- *High priority:* Direct OS modifications, query construction, deserialization, auth decisions, IPC, resource allocation, dynamic dispatch.
- *Low priority (not sinks):* Pure computation, read-only operations, internal state, getters, static logging, factory methods.
- *Key distinction:* Focus on WRITE/EXECUTE/MUTATE operations. File write IS a sink; file read is NOT (it's a source).

**Output:** `data_sinks.json` — flat list of `{function, location, reason, category}` for all identified sinks.

### Step 6: Path Discovery (Static Graph Traversal)

Connects the dots: finds call paths from source functions (Step 4) to sink functions (Step 5) through the call graph. This is a pure graph algorithm — no LLM calls, fast and deterministic.

**How it works:**

1. **Load inputs** — Sources (and their `tainted_parameters`) from `ext_input_cache.json` + call tree annotations; sinks from `data_sinks.json`.
2. **Selector edges** — `add_selector_edges()` (`hindsight/analyzers/data_flow/selector_edges.py`) adds an edge from every function that references `@selector(x)`, `#selector(x)` or `NSSelectorFromString(@"x")` to each repository method with selector `x`. This covers `performSelector:`, target-action, `NSNotificationCenter addObserver:selector:` and `NSTimer`. The edge goes from the registering function to the target, which approximates the later invocation.
   **Protocol edges** — `add_protocol_edges()` (`hindsight/analyzers/data_flow/protocol_edges.py`) then adds an edge from each call on a protocol-typed receiver or NSXPC remote object proxy to every conforming class's implementation, skipping call sites with more than `protocol_edges_max_fan_out` (default 30) implementations. Both run wherever the call graph is built for data flow (Step 6 and internal flows).
3. **Reverse reachability precomputation** — BFS backward from all sinks using `reverse_edges` (callee→callers) to find every node that CAN reach a sink within `max_path_depth` hops. Sources not in this set are skipped entirely.
4. **Forward BFS per source** — From each source, BFS following outgoing call edges (caller→callee). Every time a sink is reached, the path is recorded and the search **continues past it**, so deeper sinks are found too (e.g. `source → logWrapper (sink) → copyHelper (sink)` yields two flows). A source that is itself a sink yields a **zero-length flow** (`path: [source]`, `path_length: 0`). `authentication_authorization` sinks are traversed but never recorded as flows.
5. **Cycle avoidance** — Each BFS path tracks its own visited set, preventing infinite loops while allowing different paths to share intermediate nodes.
6. **Budget enforcement** — Stops when `max_paths_per_pair` or `max_total_paths` caps are reached.

**Indirect calls — what the call graph covers:**

| Pattern | Edge |
|---------|------|
| Calls inside blocks/closures (`dispatch_async`, `DispatchQueue.async { }`, `addOperationWithBlock:`) | Yes — credited to the enclosing function by the AST walkers |
| Function pointer arguments (`dispatch_async_f(q, ctx, worker)`) | Yes |
| `@selector` / `#selector` / `NSSelectorFromString` targets | Yes — added by `add_selector_edges()` |
| Delegate / protocol calls → conforming implementations | Yes (approximate) — added by `add_protocol_edges()` from source scanning; calls on `self`/`super`, common selectors and high fan-out call sites are skipped |
| XPC / NSXPC client → exported-interface method | Yes (approximate) — `add_protocol_edges()`, for protocols registered with `NSXPCInterface` or calls on `remoteObjectProxy`. Exported methods are also Step 4 sources |

Flows through the missing edges are not discovered.

**Why BFS:**

Shortest paths are discovered first. Short paths (1-3 hops) are far more likely to represent real data flow than long paths, so BFS naturally prioritizes the highest-confidence candidates.

**Configuration:**

| Parameter | Default | Description |
|-----------|---------|-------------|
| `path_discovery_max_depth` | 10 | Maximum hops from source to sink |
| `path_discovery_max_paths_per_pair` | 3 | Keep at most N routes between the same (source, sink) |
| `path_discovery_max_total_paths` | 5000 | Hard cap on total candidate flows |

Constants defined in `hindsight/core/constants.py`: `PATH_DISCOVERY_MAX_DEPTH`, `PATH_DISCOVERY_MAX_PATHS_PER_PAIR`, `PATH_DISCOVERY_MAX_TOTAL_PATHS`.

**Output format (`candidate_flows.json`):**

```json
[
  {
    "source": "handleURLScheme(_:)",
    "sink": "executeQuery(_:params:)",
    "sink_category": "query_construction",
    "path": ["handleURLScheme(_:)", "parseParameters(_:)", "fetchUser(_:)", "executeQuery(_:params:)"],
    "path_length": 3,
    "tainted_parameters": ["url"],
    "source_location": [{"file_path": "App/URLHandler.swift", "start_line": 42, "end_line": 68}],
    "sink_location": [{"file_path": "Data/DBManager.swift", "start_line": 112, "end_line": 130}]
  }
]
```

**Output:** `candidate_flows.json` + `path_discovery_statistics.json` (counts, path length distribution, flows by sink category). An existing `candidate_flows.json` is reused on the next run; delete it to rediscover paths.

### Step 7: Flow Vulnerability Analysis (LLM + CWE tools)

Handled by `FlowVulnerabilityAnalyzer` (`hindsight/analyzers/flow_vulnerability_analyzer.py`). For each candidate flow, an LLM decides whether untrusted data actually flows along the path and whether it is adequately — and correctly — validated before it reaches the sink. Skipped with `--no-cwe-analysis`.

**Flow selection:**

`prioritize_flows()` (`hindsight/analyzers/data_flow/flow_prioritizer.py`) orders the candidates by sink-category severity (memory, process execution, deserialization, privilege, query construction and dynamic dispatch first; then state-changing sinks; then output, logging and resource sinks; unknown categories last), then by path length. Only the first `flow_vuln_max_flows` (default 200, `FLOW_VULN_MAX_FLOWS_TO_ANALYZE`) are analyzed. The number of skipped flows per sink category is logged.

**How it works:**

1. Each flow is analyzed in an iterative conversation (up to `FLOW_VULN_MAX_TOOL_ITERATIONS = 15` tool rounds, then a forced final answer). Async workers run in parallel, rate-limited by `FLOW_VULN_RATE_LIMIT`.
2. The user prompt gives the source, sink, sink category, call path, the source's **tainted parameters**, up to 20 **direct callers of the source**, and the repository's **connection-acceptance functions** (names containing `shouldAcceptNewConnection`). Entitlement and caller-identity checks performed upstream of the source are therefore visible to the LLM.
3. The LLM can call the code navigation tools (same as Step 4) and the CWE tools (`listCWECategories`, `searchCWE`, ...) backed by `hindsight/core/knowledge/cwe_catalog.yaml`.
4. The system prompt requires validation to be **correct, not just present**: bound correctness (`<` vs `<=`, signed vs unsigned), validation before use, the validated value being the value used at the sink (no re-read or re-derivation), and a value validated for one purpose (e.g. index) not reused for another (e.g. allocation size).

**Confidence and review:**

| Confidence | Result |
|------------|--------|
| ≥ `FLOW_VULN_CONFIRMED_CONFIDENCE` (0.7) | Reported, `needs_review: false` |
| ≥ `FLOW_VULN_MIN_REPORT_CONFIDENCE` (0.4) and < 0.7 | Reported, `needs_review: true` |
| < 0.4 | Dropped |

**Result keys and caching:**

Results are keyed by the full path (`" → ".join(path)`), so the up to `path_discovery_max_paths_per_pair` alternate paths between one (source, sink) pair are analyzed and cached separately. Each finding is persisted to `vulnerability_cache.json` as soon as its flow finishes, and cached paths are skipped on reruns. Cache entries for paths that are not in the current flow list are ignored.

Only successful analyses are cached. A flow whose conversation produced no final answer (LLM error, empty response, or no parseable answer, even after the forced final answer) is not persisted, so the next run analyzes it again. The number of such flows is logged and shown in the HTML report. Caches written before this change can hold `[]` for failed flows; delete `vulnerability_cache.json` once to retry them.

**Finding format (`vulnerabilities.json`):**

```json
[
  {
    "cwe_id": "CWE-120",
    "cwe_name": "Buffer Overflow (Classic)",
    "severity": "critical",
    "confidence": 0.85,
    "needs_review": false,
    "vulnerable_path": ["handleMessage:", "parseHeader:", "copyPayload:"],
    "description": "...",
    "evidence": "...",
    "missing_control": "...",
    "source": "handleMessage:",
    "sink": "copyPayload:",
    "path": ["handleMessage:", "parseHeader:", "copyPayload:"],
    "sink_category": "memory_operation",
    "source_location": [{"file_path": "Daemon/Listener.m", "start_line": 12, "end_line": 40}],
    "sink_location": [{"file_path": "Daemon/Payload.m", "start_line": 88, "end_line": 120}]
  }
]
```

`sink_category`, `source_location` and `sink_location` are copied from the flow after the cache lookup, so cached findings carry them too.

**HTML report:** after `vulnerabilities.json`, Step 7 writes `<out-dir>/<repo-name>/results/html_reports/data_flow_analysis_<repo>_<timestamp>.html` with `generate_vulnerability_html_report()` (`hindsight/report/vulnerability_report/`). It has the same layout and style as the code analysis report: a sidebar directory tree (by sink file), severity filters, Confirmed / Needs Review filters, pagination and Copy buttons. Each card shows the CWE, confidence, sink, sink category, the source → sink path with locations, the missing control and the evidence. The page is built from `template.html`; all finding text is HTML-escaped.

**Prompts:** `hindsight/core/prompts/data_flow/flowVulnerability*.md`, loaded by `hindsight/analyzers/data_flow/flow_vulnerability_prompts.py`. Every conversation is logged to `prompts_sent/<n>/flow_<source>_to_<sink>.md`.

**Configuration:**

| Parameter | Default | Description |
|-----------|---------|-------------|
| `flow_vuln_max_flows` | 200 | Maximum flows analyzed in Step 7 |
| `--no-cwe-analysis` | off | Skip Step 7 |

## Output Files

All written to `<out-dir>/<repo-name>/data_flow_analysis/`:

| File | Description |
|------|-------------|
| `call_tree.json` | Full hierarchical tree with a synthetic ROOT node |
| `call_tree.txt` | Human-readable tree with tree-style indentation |
| `call_graph_statistics.json` | Node count, edge count, depth, leaf/root counts, mean edges/node |
| `call_tree_with_sources.json` | Call tree annotated with `ext_input` and `tainted_parameters` per function |
| `external_input_functions.json` | Flat list of functions that accept external input, with their tainted parameters |
| `ext_input_cache.json` | Cached source classification results (supports incremental reruns) |
| `data_sinks.json` | Flat list of sink functions with category and reason |
| `sink_cache.json` | Cached sink classification results (supports incremental reruns) |
| `candidate_flows.json` | Source-to-sink paths with full call chain, locations and tainted parameters |
| `path_discovery_statistics.json` | Path count, length distribution, flows by sink category |
| `vulnerabilities.json` | Step 7 findings, with `needs_review`, `source`, `sink` and `path` |
| `vulnerability_cache.json` | Step 7 results keyed by full path (supports incremental reruns; failed analyses are not cached) |
| `prompts_sent/` | One Markdown log per Step 7 flow conversation |
| `analysis_filters.json` | The directory/file filters the AST, call tree and candidate flows were built with |

The HTML report is written to `<out-dir>/<repo-name>/results/html_reports/data_flow_analysis_<repo>_<timestamp>.html`.

## Key Options

| Flag | Default | Description |
|------|---------|-------------|
| `--max-call-depth` | 20 | Maximum depth for level computation during cycle breaking |
| `--sort-by-depth` | True | Sort branches by depth (longest first); use `--no-sort-by-depth` for alphabetical |
| `--show-location` | True | Include file:line info in text output; use `--no-show-location` to hide |
| `--force-recreate-ast` | False | Regenerate AST call graphs even if cached |
| `--workers` | 4 | Number of parallel async workers for external input analysis |
| `--no-cwe-analysis` | False | Skip Step 7 (flow vulnerability analysis) of `--check-vulnerabilities` |
| `--generate-report-from-existing-issues` | False | Write the HTML report(s) from a previous run and exit; no analysis step runs. Reads `data_flow_analysis/internal_flow_issues.json` for the data flow check and `data_flow_analysis/vulnerabilities.json` for `--check-vulnerabilities`. Exits with 1 if a requested file is missing or malformed |
| `--check-data-flows` | on unless `--check-vulnerabilities` is given | Run the data flow phases (logic bugs) after Step 3 |
| `--check-vulnerabilities` | False | Run the security Steps 4-7. Without `--check-data-flows`, the data flow phases are skipped |
| `--num-data-flows-to-analyze N` | no limit | Most data flows without a usable cached result that the LLM analyzes in this run: units of work for the data flow check (contracts are only written for the units checked), Step 7 candidate flows for `--check-vulnerabilities`. Highest-priority flows go first; the rest are left for a later run. Steps 4-5 (per-function classification) are not limited |

## Data Flows (default, `--check-data-flows`)

Finds logic bugs where pieces of code disagree about the same data. There is no attacker; examples: a writer stores `nil` and a reader force-unwraps; one writer stores milliseconds and a reader assumes seconds; `encode(with:)` writes a key that `init(coder:)` never reads; an early return skips a persist; a cached `total` is not recomputed.

The phases run after Step 3. They run by default; with `--check-vulnerabilities` they run only if `--check-data-flows` is also passed, and then before Steps 4-7. Code: `hindsight/analyzers/data_flow/internal_flows/` (`pipeline.py` runs the phases). Plan: `docs/INTERNAL_FLOWS_PLAN.md`.

| Phase | What it does | LLM |
|-------|--------------|-----|
| State accesses | Reads each function body and records reads, writes and mutations of data items (Objective-C, C and Swift) | No |
| Data-flow graph | Links writers to readers per data item; finds paired operations (encode/decode, save/load, add/remove, register/unregister, start/stop, observe/remove-observer) | No |
| Prioritize | Scores data items (persisted, several writers or classes, async or UI access, paired) and keeps the top `internal_flow_max_data_items` | No |
| Contracts | Summarizes what each relevant function assumes and guarantees (nil-ability, units, format, error behavior, threading) | Yes |
| Pre-checks | Nil mismatch, persisted key without its partner, encode/decode key mismatch, notification without observer or poster, pair without partner, units mismatch | No |
| Logic checks | Pair checks, data-item consistency checks, then hop checks; pre-check results are given as unconfirmed hints; findings need a concrete failure scenario | Yes |
| Verify | An adversarial prompt tries to disprove each finding; refuted and low-confidence findings are dropped; duplicates are merged | Yes |
| Report | `<out-dir>/<repo-name>/results/html_reports/internal_flow_analysis_<repo>_<timestamp>.html` | No |

**Batches:** the units of work are planned once, highest priority first, then checked in batches of `internal_flow_batch_size`. Each batch runs Contracts (only for the functions of its units), Pre-checks, Logic checks and Verify, then writes all issues found so far to `internal_flow_issues.json`. To stop a long run early, press Ctrl-C, then run the same command with `--generate-report-from-existing-issues` to write the report from the issues found so far. The report counts the units the run did not reach as not checked.

Data item ids: `prop:<Class>.<name>`, `global:<name>`, `defaults:<key>`, `coding:<Class>.<key>`, `coredata:<Entity>.<attribute>`, `notification:<name>`, `keychain:<key>`.

**Configuration:**

| Parameter | Default | Description |
|-----------|---------|-------------|
| `internal_flow_max_data_items` | 200 | Data items checked, highest score first |
| `internal_flow_include_items` | `[]` | `fnmatch` patterns of data item ids that are always checked, in addition to the cap (for example `"defaults:*"`) |
| `internal_flow_max_functions` | 400 | Functions that can get a contract (functions that touch prioritized items, then their direct callers and callees); each batch summarizes the ones its units use |
| `internal_flow_max_work_units` | 300 | LLM logic-check units of work per run |
| `internal_flow_batch_size` | 20 | Units of work per batch; issues are written after each batch |

**Output files** (in `<out-dir>/<repo-name>/data_flow_analysis/`):

| File | Description |
|------|-------------|
| `state_accesses.json` | Every state access (function, data item, kind, file, line, snippet, flags) and per-function facts |
| `data_items.json`, `data_flow_graph.json` | Writers, readers and mutators per data item; typed edges (call, write, read, mutate, post, observe, persist, load) |
| `prioritized_data_items.json` | Selected items with score and reasons; skipped counts by item type |
| `function_contracts.json`, `contract_cache.json` | Contracts; the cache is keyed by function name and body hash, so only edited functions are summarized again |
| `logic_precheck_candidates.json` | Pre-check candidates with evidence for each side |
| `logic_check_skipped_units.json` | Units of work not checked: over `internal_flow_max_work_units`, or not reached yet by the batches |
| `logic_check_cache.json`, `logic_verification_cache.json` | LLM results keyed by unit of work (with the contracts' hash) and by finding; failed work is not cached |
| `internal_flow_issues.json` | Verified, de-duplicated issues (rewritten after each batch) with `category`, `data_item`, `failure_scenario`, `reproduction_steps`, `evidence`, `confidence`, `needs_review`, `locations` |
| `prompts_sent/internal_flows/` | One Markdown log per LLM conversation (`contracts/`, `checks/`, `verification/`) |

Issues with `needs_review: true` are below the confirmed confidence (0.7) or could not be verified. Issues below 0.4 are dropped.

**Reruns:** running the same command again reuses `contract_cache.json`, `logic_check_cache.json` and `logic_verification_cache.json`. Each phase logs how many results it reused. Only work that failed (LLM error, no answer, or an answer that does not match the schema) or whose inputs changed (edited function body, changed contracts) goes to the LLM again. The LLM client is opened on the first uncached request, so a fully cached rerun makes no LLM connection. Each entry is saved as soon as it is done, so a canceled run continues where it stopped, and its issues so far are already in `internal_flow_issues.json`.

**Report:** the same layout as the other analyzer reports: directory sidebar, stat cards, category and Confirmed / Needs Review filters, and a 2-column grid of issue tiles with 20 tiles per page.

## Architecture

```
DataFlowAnalyzer (BaseAnalyzer)
    - Provides pull_results_from_directory() for downstream consumers

DataFlowAnalysisRunner (AnalysisRunner + UnifiedIssueFilterMixin + ReportGeneratorMixin)
    - Orchestrates the 7-step pipeline
    - Inherits AST generation, sleep prevention, directory structure indexing

CallTreeGenerator (hindsight/core/lang_util/call_tree_util.py)
    - Stateless utility: load -> generate -> write
    - All graph algorithms live here (DAG creation, depth computation, tree building)

CodeNavigationServer (hindsight/core/mcp_tools/code_navigation_server.py)
    - FastMCP-based in-process server
    - Exposes code navigation tools backed by call graph + file system
    - Used by ExternalInputAnalyzer and SinkAnalyzer to give the LLM codebase access

ExternalInputAnalyzer (hindsight/analyzers/external_input_analyzer.py)
    - Batched mode: sends up to 8 functions per LLM call with UUID correlation
    - Pre-fetches function bodies, builds batches respecting token budget
    - Falls back to single-function iterative tool-calling for missing results
    - Token-bucket rate limiter (40 req/min default, configurable in constants.py)
    - Annotates call tree with ext_input classification

SinkAnalyzer (hindsight/analyzers/sink_analyzer.py)
    - Same batched + fallback architecture as ExternalInputAnalyzer
    - Classifies functions into 18 security-relevant sink categories
    - Two-pass design: generic LLM pass + domain refinement (placeholder)

PathDiscovery (hindsight/analyzers/path_discovery.py)
    - Pure graph algorithm — no LLM calls
    - Reverse reachability precomputation to prune unreachable sources
    - BFS from each source to find shortest paths to sinks (continues past sinks;
      zero-length flows when the source is a sink)
    - Configurable depth, per-pair, and total path caps

FlowVulnerabilityAnalyzer (hindsight/analyzers/flow_vulnerability_analyzer.py)
    - Iterative LLM + code navigation + CWE tools per candidate flow
    - Results and cache keyed by full path; findings flagged needs_review below 0.7

hindsight/analyzers/data_flow/
    - selector_edges.py: @selector / #selector call graph edges (Step 6)
    - flow_prioritizer.py: chooses which flows Step 7 analyzes
    - vulnerability_report_writer.py: writes the Step 7 HTML report (also used by
      --generate-report-from-existing-issues)
    - cli_args.py: command-line argument parser
    - external_input_prompts.py, flow_vulnerability_prompts.py: load and fill the
      prompt templates in hindsight/core/prompts/data_flow/
```

## Async Execution Model

Steps 4 and 5 use Python's `asyncio` for cooperative multitasking:

- **Pre-fetch**: All function bodies are fetched synchronously before async processing begins
- **Batch creation**: Functions are grouped into batches (max 8) constrained by token budget
- **Workers**: N coroutines pull batches from a shared queue (each batch = 1 LLM call)
- **Rate limiting**: A token-bucket `RateLimiter` tracks timestamps in a 60-second sliding window; workers `await` when the bucket is full
- **LLM calls**: The synchronous `provider.make_request()` is wrapped via `loop.run_in_executor()` so it doesn't block the event loop
- **Fallback**: Functions missing from a batch response are retried individually with iterative tool calling
- **Tool execution** (fallback only): MCP tool calls are handled in-process (no network round-trip)

This allows processing ~8x more functions per API request while staying within rate limits.

## Cycle Breaking Strategy

The analyzer uses **level-based cycle breaking** rather than simple DFS back-edge removal:

1. Compute levels from the bottom of the graph (leaf nodes = level 0, their callers = level 1, etc.)
2. Only keep edges where the caller's level is strictly greater than the callee's level
3. Self-loops are always removed

This approach preserves call relationships that follow the natural layering of the codebase (higher-level code calling lower-level code) while breaking cycles that represent callbacks, mutual recursion, or circular dependencies.

## Complexity

- Depth computation: O(N + E) — single topological pass
- Sorting: O(N log N)
- Tree construction: O(N)
- **Steps 1-3 total: O(N log N + E)** for typical graphs
- **Step 4:** O(⌈F/B⌉) LLM requests in the common case, where F = number of functions and B = batch size (default 8). Falls back to O(F * K) in worst case if all batch responses fail (K = avg tool iterations per function, bounded by `EXTERNAL_INPUT_MAX_TOOL_ITERATIONS = 10`).
- **Step 5:** Same complexity as Step 4 — O(⌈F/B⌉) LLM requests (batched), O(F * K) worst case.
- **Step 6:** O(S * D^B) worst case where S = sources, D = max branching factor, B = max depth. In practice, much lower due to: (a) reverse reachability prunes unreachable sources, (b) per-pair and total caps bound output. Typical runtime is sub-second even for graphs with thousands of nodes.
- **Step 7:** O(F × K) LLM requests, where F = min(candidate flows, `flow_vuln_max_flows`) minus cached paths and K ≤ 16 (15 tool rounds + 1 forced final answer).
