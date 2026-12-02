# Data Flow Analyzer — Call Graph Coverage Bugs

Bug report for two defects in the AST call graph (`merged_call_graph.json`) that limit
source → sink path discovery (Step 6, `hindsight/analyzers/path_discovery.py`) more than the
indirect-call gaps (delegates, XPC, notifications, completion handlers) described in
"Indirect calls" in [DATA_FLOW_ANALYZER.md](DATA_FLOW_ANALYZER.md).
See [DATA_FLOW_ANALYZER_IMPROVEMENTS.md](DATA_FLOW_ANALYZER_IMPROVEMENTS.md) for the related checklist.

Found on 2026-12-01 while testing gap-closing edges against `identityservices`
(artifacts from the 2026-11-30 run in `~/llm_artifacts/identityservices/`). No code was changed;
the experiment scripts are listed in [Reproduction artifacts](#reproduction-artifacts).

**Summary:**

| # | Bug | Scale on identityservices | Effect on path discovery |
|---|---|---|---|
| 1 | Functions silently missing from the call graph | 17,450 of 30,236 defined functions absent (13,823 outside test code); 691 non-test files have no functions in the graph; 189 functions in `IDSAgent/Agent/NSXPC/` absent | Sources, sinks, and intermediate hops in those files cannot appear on any path. Most daemon XPC entry points are not in the graph. |
| 2 | ObjC methods declared or defined in categories / class extensions lose their class prefix | 902 edges point to an undefined bare-name callee; 217 methods are *defined* under a bare name; 9 bare selectors defined in 2 files are merged into one node | Paths dead-end at a node with no body and no callees, or jump to the wrong class's method. |

---

## Bug 1: Functions silently missing from the call graph

### Symptoms

- `merged_call_graph.json` covers 1,132 of the repo's 2,847 `.m` / `.mm` / `.swift` files.
- `IDSAgent/Agent/NSXPC/`: 11 of 23 source files are in the graph. `IDSDXPCKeyTransparency.m`,
  `IDSDXPCRegistration.m`, `IDSDXPCOffGridMessenger.m` and others are missing, although
  `clang_defined_functions.json` contains 17 `IDSDXPCKeyTransparency::` functions.
- Of the 42 XPC-exported implementation methods that *are* in the graph, 40 have no callers
  (expected for XPC entry points, but see "Bug 1b" below).

### Where files drop out

| Stage | Files |
|---|---|
| Repo `.m` / `.mm` / `.swift` files | 2,847 |
| Missing from `merged_call_graph.json` | 1,715 |
| ↳ Never reach the defined-functions registry (parse failure or exclusion; not investigated further) | 838 |
| ↳ **Have defined functions but no call graph entry** | 877 |

Two mechanisms explain the 877 parsed-but-missing files.

### Bug 1a: Unresolved message sends are dropped silently

`_process_single_file_for_call_graph` (`hindsight/core/lang_util/cast_util.py:763`) records an edge only
when `cursor.referenced` resolves to a function or method declaration (`resolve_callable`, lines 850-869).
When a header fails to load (missing SDK, private header, module build failure, macro configuration),
clang still produces the method *definitions*, so the defined-functions stage succeeds, but every message
send to a type from that header has `referenced == None` and is skipped.

The failure is invisible:

- `index.parse()` (line 794) only fails on Python exceptions. Clang diagnostics, including fatal errors,
  are never checked, so the worker returns `error: None` with zero or partial edges.
- The base flags from `get_clang_flags_for_file` (line 78) contain no SDK / `-isysroot`; SDK and include
  paths must come from the config's `clangArgs`. If those are missing or wrong, whole files lose their edges.

**Minimal repro** (`/tmp/hs_gap_exp/minrepro/MissingHeader.m`, run through the real worker):

```objc
#import <DoesNotExist/DoesNotExist.h>   // stands in for a header that fails to load

@implementation Handler
- (void)handleRequest:(id)request {
    ExternalVerifier *v = [ExternalVerifier sharedVerifier];  // type from the missing header
    [v verify:request];
    [self process:request];                                     // same-class call
}
@end
```

```
clang errors: ["'DoesNotExist/DoesNotExist.h' file not found"]
worker error field: None
worker edges: {'Handler::handleRequest:': ['Handler::process:']}
  send '' line 14: referenced=None          <- [ExternalVerifier sharedVerifier] and [v verify:] dropped
```

### Bug 1b: Functions with no recorded outgoing calls are omitted

`build_nested_call_graph` (`cast_util.py:5373`) creates file entries only for keys of `adjacency`,
i.e. functions with at least one recorded outgoing call (lines 5518-5523). A function appears elsewhere
only as a `functions_invoked` entry of a caller. A function that has no recorded calls *and* no recorded
callers disappears entirely.

This combines badly with 1a, and with how XPC works: an XPC handler has no callers in the repo by design,
so if its outgoing sends are unresolved (1a), it vanishes from the graph. It can then never be a Step 4
source, even though it is the most important kind of source.

Caveat: some absent functions are legitimately isolated (e.g. trivial accessors with no calls and no
callers). The 17,450 figure is an upper bound on functions lost to this bug.

### Related risk (not confirmed as a cause here)

The bundled Python bindings (`libclang` 16.0.6) raise `ValueError` on cursor kinds the installed libclang
emits but the bindings don't know (kind 431, the `objc_root_class` attribute, in the repro). In the
worker's body walk (`cast_util.py:895-911`), `resolve_callable` reads `cursor.kind` inside a `try`
whose `except Exception: pass` also skips pushing that cursor's children, so an unknown-kind cursor
inside a method body would drop its whole subtree. In the repros the unknown cursor was outside method
bodies, so this did not trigger.

### Suggested fix

1. **Surface parse failures.** After `index.parse()`, collect diagnostics with severity ≥ error and
   return them in the worker result. Log per-file counts and a run-level summary
   (files with fatal errors, edges per file). Optionally fail or warn when more than N% of files
   have fatal errors.
2. **Validate `clangArgs`.** Warn when an ObjC repo is analyzed without `-isysroot` / SDK paths; consider
   defaulting to `xcrun --show-sdk-path`.
3. **Emit every defined function** in `build_nested_call_graph`, including ones with no outgoing calls
   (iterate over `definitions_map`, not just `adjacency`), so entry points and leaf sinks are graph nodes.
4. **Make the body walk robust:** read `cursor.kind` in its own `try` and always push children, matching
   the outer loop at lines 879-888.

### Acceptance check

- Re-run on identityservices: `IDSAgent/Agent/NSXPC/*.m` all present; XPC-exported implementation methods
  for `IDSXPCKeyTransparency`, `IDSXPCRegistration`, `IDSXPCOffGridMessenger` present as nodes.
- Run summary reports files with fatal clang errors (expected near zero with correct `clangArgs`).
- Defined functions absent from the graph drop from 58% to only truly isolated functions.

---

## Bug 2: Category / class-extension methods lose their class prefix

### Symptoms

```
FTCServiceMonitor::initWithServiceType:  ->  _updateAvailability        (bare, undefined node)
expected                                 ->  FTCServiceMonitor::_updateAvailability
```

`FTCServiceMonitor.m:103` calls `[self _updateAvailability]`; the method is declared in the class
extension at line 66 and defined at line 129. The graph records the edge to a bare `_updateAvailability`
node that has no body and no outgoing edges, so Step 6 cannot continue past it.

### Root cause

Both name builders walk `semantic_parent` and only keep parents of these kinds:

- `get_function_name` in the parallel worker, `cast_util.py:817-826`
- `CASTUtil.get_fully_qualified_name` (serial path), `cast_util.py:2335-2346`

```python
NAMESPACE, CLASS_DECL, STRUCT_DECL, ENUM_DECL, CLASS_TEMPLATE,
OBJC_INTERFACE_DECL, OBJC_IMPLEMENTATION_DECL, OBJC_PROTOCOL_DECL
```

`OBJC_CATEGORY_DECL` (categories and class extensions, `@interface Foo ()` / `@interface Foo (Cat)`) and
`OBJC_CATEGORY_IMPL_DECL` (`@implementation Foo (Cat)`) are missing. Clang's referenced declaration
for a message send is often the one in the extension/category, so:

- **Callee side:** sends to extension/category-declared methods produce bare names (902 edges).
- **Definition side:** methods implemented in `@implementation Foo (Cat)` are registered under a bare
  name (217 ObjC selector definitions in the graph).
- **Collisions:** a bare selector defined by two classes maps to one node. `build_nested_call_graph`'s
  `context_for` (line 5383) keeps only the first location after sorting, silently merging them. 9 such
  selectors on identityservices, e.g. `registrationController:registrationSucceeded:`,
  `_incomingMessageAttemptWithEnablement:message:topic:storedGUID:inBatch:`.

**Minimal repro** (`/tmp/hs_gap_exp/minrepro/ExtensionNaming.m`, run through the real worker):

```objc
@interface Monitor ()          - (void)_privateUpdate;  @end   // class extension
@interface Monitor (Helpers)   - (void)categoryHelper;  @end   // named category

@implementation Monitor
- (void)publicUpdate {
    [self _privateUpdate];     // expected Monitor::_privateUpdate
    [self categoryHelper];     // expected Monitor::categoryHelper
}
@end
```

```
worker edges: {'Monitor::publicUpdate': ['categoryHelper', '_privateUpdate']}
  send '_privateUpdate': semantic_parent=OBJC_CATEGORY_DECL ''
  send 'categoryHelper': semantic_parent=OBJC_CATEGORY_DECL 'Helpers'
```

### Suggested fix

For `OBJC_CATEGORY_DECL` and `OBJC_CATEGORY_IMPL_DECL` parents, emit the *extended class* name (not the
category name) so names match the `@implementation Foo` definitions. The class is available from the
category cursor's `OBJC_CLASS_REF` child. Apply the same change in both name builders, and in any other
copy of this list (`cast_util.py:524`, `677`, `823` use the same four ObjC kinds).

### Acceptance check

- Repro: edges become `Monitor::publicUpdate -> Monitor::_privateUpdate, Monitor::categoryHelper`;
  `categoryHelper`'s definition is named `Monitor::categoryHelper`.
- identityservices: bare-name undefined callees in `.m` files drop from 902 to only real C functions;
  zero bare ObjC-selector definitions; zero selector collisions.

---

## Analysis: testing the gap-closing edges

This is the experiment that surfaced bugs 1 and 2. It checked whether adding indirect-call edges
changes what Step 6 finds.

### Method

- Hindsight's own Step 6 path: `load_call_graph_from_json` → `add_selector_edges` → `PathDiscovery`
  (depth 10, 3 paths per pair), on the existing identityservices call graph.
- Extra edges were built by parsing repo sources, added to a copy of the graph, one kind at a time:
  - **Protocol dispatch:** call site using a protocol selector → every conforming class's implementation
    (fan-out cap 30).
  - **XPC:** the same, for protocols registered with `NSXPCInterface`.
  - **Notifications:** `post…` → observer selector / block-observer registrar, matched by name.
  - **Completion callbacks:** function that invokes a block/closure parameter → each of its callers.
- `--check-vulnerabilities` had never run on this repo, so there were no LLM sources/sinks. Rule-based
  stand-ins were used: 211 sources (receive-style callback names, XPC-exported methods, `xpc_*` C API)
  and 138 sinks (`memcpy` family, unarchivers, file writes, keychain, `dlopen` / `NSClassFromString`).
  These sinks are much narrower than Step 5's, so path counts are a lower bound.

### Results

| Variant | Edges added | Source→sink pairs | New vs baseline | Functions reachable from sources |
|---|---|---|---|---|
| Baseline (current Step 6) | 0 | 19 | 0 | 667 |
| + protocol dispatch | 1,818 | 19 | 0 | |
| + XPC proxy | 7 | 19 | 0 | |
| + notifications | 3 | 19 | 0 | |
| + protocol + XPC + notifications | 1,828 | 19 | 0 | 764 |
| + all four (adds completion callbacks) | 1,976 | 24 | 5 | 794 |

- **Protocol edges** widen what sources reach by ~15%, but only 3 of the 309 functions they lead to can
  reach one of the stand-in sinks. The edges look correct; the measurement is limited by the narrow sinks.
- **XPC edges** are few because most daemon XPC implementations are not in the graph (bug 1).
- **Notification edges** are few: 8 posted names, 15 observed names, 3 overlaps. Most names are not
  statically matchable constants.
- **Completion-callback edges: all 5 new pairs are false positives.** Each goes through
  `IDSDMessageStore::performBlock:`, a shared queue wrapper. A back-edge to every caller of such a
  wrapper connects unrelated callers. Without caller context (knowing which caller's block runs), this
  approach mostly adds noise and is not recommended.

### Additional observation: dropped same-class calls

Rough regex parsing of function bodies found ~648 ObjC `[self method]` calls and ~452 Swift same-type calls
to a method that exists in the graph but with no edge (e.g. `RealTimeGroupSession::allocateParticipants(_:)`
has no callees recorded). Some of the ObjC cases are bug 2; the Swift cases point at callee resolution in
`SwiftASTUtil._resolve_callee_name` (`swift_ast_util.py:391`), which drops callees it cannot resolve.
These counts are approximate and were not investigated further.

---

## Alternative considered: use `merged_functions.json` instead of the call graph

`merged_functions.json` (`DEFINED_FUNCTIONS_FILE`) maps each function name to `{file_name, start, end}`.
It covers more code than the call graph (2,009 files and 30,236 functions, against 1,132 files and 12,900
nodes), but it records **no calls**. Simulated on identityservices, adding its entries as graph nodes gives:

| | Call graph only | + functions JSON as nodes |
|---|---|---|
| Rule-based sources / sinks found | 195 / 148 | 368 / 318 |
| Source→sink pairs | 28 | 31 |
| New pairs | | 3, all zero-length (a function that is both source and sink) |
| New sources with any outgoing edge | | 0 of 173 |

(This simulation used slightly different labeling rules from the gap experiment, so its baseline is
28 pairs, not 19.)

- **Fixes bug 1b only.** The 17,450 absent functions become visible to Steps 4/5, but all of them are
  isolated: none is a caller or callee in any call graph JSON, including the per-language
  `clang_nested_call_graph.json` / `swift_call_graph.json`. Their calls were lost while parsing (1a),
  not while merging.
- **Does not fix 1a.** No edges are added. The 838 files that never parsed are missing from this JSON too.
- **Does not fix bug 2.** Edges still target bare names, and the functions JSON has the definition-side
  bug as well (660 bare-named ObjC method definitions).

Conclusion: not a substitute for the fixes. Emitting every defined function from
`build_nested_call_graph` (Bug 1 fix 3) gives the same coverage without a second data source.

---

## Cost of the fixes

Measured by rebuilding `merged_call_graph.json` and `call_tree.json` with Hindsight's own code
(`CallTreeGenerator`, `load_call_graph_from_json`, `add_selector_edges`) and running an instrumented copy
of the `PathDiscovery` search. Scenario B's edges are an estimate (regex call-site resolution; it finds
64% of clang's edges on functions already in the graph).

### Space: linear, about 2–3×

| Scenario | Nodes | Edges | `merged_call_graph.json` | `call_tree.json` |
|---|---|---|---|---|
| Today | 12,900 | 13,250 | 6.7 MB | 9.0 MB |
| A: all defined functions (fix 1b) | 30,350 | 13,250 | ~13 MB | ~15 MB |
| B: A + recovered edges (fixes 1a + 1b + 2) | 30,350 | ~35,000 | ~20 MB | ~23 MB |
| B+: upper bound | 30,350 | ~41,000–45,000 | ~22 MB | ~25 MB |

- Neither JSON can grow exponentially. `call_tree.json` is flat: one entry per function listing only its
  direct callees (`call_tree_util.py:337-349`). `merged_call_graph.json` is one entry per function plus
  one entry per call. Each callee entry repeats its location, so size tracks edges more than functions.
- Internal-flow artifacts should grow with the number of functions that have bodies (about 9k → 30k,
  roughly 3×): `state_accesses.json` ~9 → ~30 MB, `data_flow_graph.json` ~5 → ~15 MB. These are not
  measured; `data_flow_graph.json` pairs the writers and readers of each data item, so it can grow faster
  for data items touched by many functions.

### Time

| Stage | Today | After fixes | Notes |
|---|---|---|---|
| Call graph + call tree build | 0.2 s | 0.3 s | Linear, negligible |
| Path discovery (rule-based sources) | <0.1 s, 295 paths explored | <0.1 s, ~30k explored | |
| Path discovery stress test (B+, 7,187 sources = 30% of non-test functions) | | 0.1 s, ~276k explored | Depth 6 → 12: ~75k → ~423k paths explored. Cheap because the graph is sparse (~1.5 edges per function). |
| **Steps 4 + 5 (LLM source/sink labeling)** | **12,900 functions × 2** | **30,350 functions × 2** | **~2.35×; the dominant cost** |
| Step 7 (LLM path review) | ≤ 200 flows | ≤ 200 flows | Unchanged (`FLOW_VULN_MAX_FLOWS_TO_ANALYZE`) |
| Clang parsing with the SDK (fix 1a) | | not measured | Files that silently failed will load full SDK headers |

- **LLM:** at the shared 40 requests/minute limit (`LLM_PROVIDER_RATE_LIMIT`) and at least one request per
  function per step: today ~25.8k requests (~11 h), after the fixes ~60.7k (~25 h). Multiply by the average
  number of tool-calling turns per function. Results are cached, so this is mostly a first-run cost.
- **Clang:** module caching helps and the AST stage runs in parallel, but each per-file pass is repeated
  twice when `expand_macros` is on. Measure on the first run with correct `clangArgs`.

### Risk: path discovery exploration is unbounded (fixed, see Plan step 5)

`_bfs_paths_from_source` (`path_discovery.py:140`) enumerates every simple path up to `max_path_depth`
with no visited set. `max_total_paths` caps *results*, not exploration, and the reverse-reachability set
(`_compute_reverse_reachability`) is only used to skip whole sources, not individual expansions. Cost is
exponential in depth on dense graphs. It is cheap today only because the graph is sparse; protocol/XPC
edges can add high fan-out hubs (the estimated graph already has a function with 1,517 callees).

---

## Plan

Ordered so that each step's cost is visible before the next one multiplies it.

1. ✅ **Make parse failures visible (Bug 1 fixes 1-2).** *Done (2026-12-01).* The call graph worker
   (and the serial path) collect clang diagnostics with severity ≥ error and return
   `clang_error_count` / `clang_fatal_count` / `clang_errors` (first `AST_CLANG_ERRORS_PER_FILE_KEPT`
   messages), `edge_count` and `parse_seconds` per file. These are not an `error`, so partial edges
   are still merged. `log_clang_diagnostics_summary` logs files with errors / fatal errors / zero edges,
   edges per file, total parse time, and the `AST_CLANG_ERROR_FILES_LOGGED` worst files, and warns when
   more than `AST_CLANG_ERROR_FILES_WARN_PERCENT` (10%) of files have errors. `warn_if_objc_without_sdk`
   warns once when `.m`/`.mm` files are analyzed without `-isysroot` / `--sysroot` in `clangArgs`
   (no default SDK is injected). Measure the parse-time increase from the summary on the first run
   with correct `clangArgs`.
2. ✅ **Fix bug 2 (naming).** *Done (2026-12-01).* `OBJC_CATEGORY_DECL` / `OBJC_CATEGORY_IMPL_DECL`
   parents map to the extended class (`objc_category_class_name`, from the `OBJC_CLASS_REF` child) in
   `CASTUtil.get_fully_qualified_name` and the data-type worker. The function-registry, call-graph,
   data-type-usage and constants-usage workers share one name builder, `qualified_function_name`, so
   their keys match; the two usage workers previously dropped all ObjC (and class-template) scopes.
3. ✅ **Make the body walk robust (Bug 1 fix 4).** *Done (2026-12-01).* Worker and serial body walks
   resolve each cursor in its own `try` and always push children.
4. ✅ **Emit every defined function (Bug 1 fix 3).** *Done (2026-12-01).* `CASTUtil.build_nested_call_graph`
   and `SwiftASTUtil.generate_nested_call_graph` emit a node for every key of `definitions_map` (signature
   variants of an existing caller are not duplicated). The clang builder's `::`-suffix lookup into
   `data_type_usage` / `constants_usage` now uses a precomputed index (same result) instead of a scan per
   node, which would have become quadratic. Java/Kotlin/JS/Python builders are unchanged.
   Expect `merged_call_graph.json` ~2× and `call_tree.json` ~1.7× before edge recovery, ~3× / ~2.6× after.
   Do not switch Step 6 to `merged_functions.json`; it adds nodes without edges.
   Tests for steps 1-4: `hindsight/tests/ast/test_cast_util_call_graph_coverage.py`.
5. ✅ **Bound path discovery before adding edges.** *Done (2026-12-01).* `_bfs_paths_from_source` now
   skips callees not in `reachable_to_sink` and stops after `max_expansions_per_source` partial paths
   (`PATH_DISCOVERY_MAX_EXPANSIONS_PER_SOURCE` = 200,000; config key
   `path_discovery_max_expansions_per_source`). Capped sources are kept in
   `PathDiscovery.truncated_sources` and logged. On identityservices (today's graph and the densest
   estimated graph, 7,187 sources) the output is identical to before, the search is ~5× faster on the
   dense graph (0.10 s → 0.02 s), and no source hits the cap. Tests: `TestPathDiscoveryExplorationBounds`
   in `hindsight/tests/analyzers/test_path_discovery.py`.
6. **Control LLM cost for Steps 4/5 (~2.35× functions).**
   - Exclude test directories via `exclude_directories` (removes ~21% of the added functions).
   - Use `--num-data-flows-to-analyze` / caching to spread the first run across several runs.
   - Optionally skip functions with no body or no callers/callees for Step 5.
7. ✅ **Add protocol-dispatch and XPC edges.** *Done (2026-12-01).* `add_protocol_edges`
   (`data_flow/protocol_edges.py`) runs after `add_selector_edges` wherever that runs: Step 6 and
   the internal-flows pipeline (`InternalFlowSettings.protocol_edges_max_fan_out`, same config key).
   It scans repo `.h/.m/.mm/.swift` for protocols, conformances (including categories and Swift
   extensions) and `NSXPCInterface` registrations, and adds caller → conforming implementation edges for
   ObjC message sends and Swift calls. It skips `self`/`super` receivers, call sites the caller already
   resolves to a concrete class, common selectors (`init`, `description`, ...), and call sites with more
   than `PROTOCOL_EDGES_MAX_FAN_OUT` (30; config key `protocol_edges_max_fan_out`) implementations.
   On the 2026-11-30 identityservices graph: 1,844 protocol + 9 XPC edges in 6.7 s (1,267 overlap with the
   experiment's 1,818). Tests: `hindsight/tests/analyzers/data_flow/test_protocol_edges.py`.
   Most of the XPC benefit depends on step 4 and correct `clangArgs`.
8. **Do not add completion-callback back-edges.** All 5 new pairs in the experiment were false positives
   through shared queue wrappers (`performBlock:`). Revisit only with caller context.
9. **Re-run the comparison with real Step 4/5 labels** after steps 1-7, and re-measure artifact sizes and
   Step 6 exploration against the estimates above.

---

## Reproduction artifacts

Scripts live outside the repo, in `/tmp/hs_gap_exp/`, and are not checked in.

| File | Purpose |
|---|---|
| `gap_experiment.py` | Builds the extra edges, runs `PathDiscovery` per variant, writes `out/` |
| `diagnose.py` | Reachability, dropped same-class calls, edge samples |
| `xpc_check.py` | XPC protocol → conformer → implementation resolution |
| `repro_worker.py` | Runs `_process_single_file_for_call_graph` on real repo files |
| `run_minrepro.py`, `minrepro/*.m` | Minimal libclang repros for bugs 1a and 2 |
| `functions_json_swap.py` | Simulates using `merged_functions.json` as the node list |
| `cost_estimate.py` | JSON size, call tree build time, and path discovery cost per scenario |
| `bfs_stress.py` | Path discovery stress test with many sources and varying depth |
| `out/results.json`, `out/new_path_samples.json`, `out/edges_*.json` | Experiment results |

Run with Hindsight's venv, for example:

```
.venv/bin/python -I /tmp/hs_gap_exp/run_minrepro.py <hindsight_root> /tmp/hs_gap_exp/minrepro
```

Note: running the worker on real identityservices files in a fresh environment fails with
`could not build module 'Foundation'` (Command Line Tools SDK with `-fmodules`), and the worker again
reports `error: None`. The config used for the 2026-11-30 run (and its `clangArgs`) was not found, so the
original run's per-file errors could not be reproduced.
