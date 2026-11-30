# Plan: `--check-internal-flows` for the Data Flow Analyzer

## Goal

Find places where an app handles data in a logically incorrect way: a value is created,
converted, stored, or used in a way that disagrees with what other code expects. This is
about correctness, not security. There is no attacker; the bugs are disagreements between
pieces of code about the same data.

Examples of what the option should report:

- A writer can store `nil` in a property that a reader force-unwraps.
- One writer stores milliseconds, a reader assumes seconds.
- One path trims and lowercases an email before storing it, another stores it raw.
- `encode(with:)` writes a key that `init(coder:)` never reads.
- An error path returns early and skips persisting an update.
- A cached `total` is not recomputed when `items` changes.

## Instructions for the implementing agent

- Work through the phases in order. Each phase builds on the previous one.
- When you finish a task, change `- [ ]` to `- [x]`. If a task is partly done or blocked,
  leave it unchecked and add an indented `> Note:` line under it explaining why.
- Record design decisions you make in the **Decision log** at the bottom.
- Follow existing patterns in `hindsight/analyzers/` (see **Existing code to reuse**).
  Do not change the behavior of the existing security pipeline (Steps 4–7) when the flag is off.
- Every new module gets unit tests under `hindsight/tests/analyzers/data_flow/`, written in
  the same style as the existing tests there. Run the full test suite, including the Phase 0
  regression set and import smoke tests, at the end of each phase.
- Do not check a phase's **Done when** box until all its tasks are checked and its tests pass.
- Code is shared with `code_analyzer`, `git_simple_diff_analyzer`, and `trace_analyzer`. Follow
  **Compatibility with other analyzers** below; any change to a shared module must pass the
  regression checks in Phase 0 and Phase 12.

## Compatibility with other analyzers

`code_analyzer` (`analyzers/code_analyzer.py`), `git_simple_diff_analyzer`
(`diff_analyzers/git_simple_diff_analyzer.py`, run through `diff_analyzers/diff_analysis_runner.py`),
and `trace_analyzer` (`analyzers/trace_analyzer.py`) share code with the data flow analyzer.
This change must not alter their behavior, output, or CLI.

### Shared modules: do not modify

All new logic goes in new modules. Do not edit these files. If one truly has to change,
stop and record why in the Decision log before editing, keep the change additive (new
function or new optional parameter with a default that preserves current behavior), and run
the full Phase 12 regression.

| Shared module | Used by |
| --- | --- |
| `analyzers/analysis_runner.py` (`AnalysisRunner`) | code, trace, diff (via `diff_analysis_runner`), data flow |
| `analyzers/analysis_runner_mixins.py` | code, trace, diff, data flow |
| `analyzers/base_analyzer.py` | code, trace, data flow |
| `analyzers/directory_classifier.py` | code, trace, data flow |
| `core/lang_util/` AST generation and parsing (`ast_call_graph_parser.py`, `cast_util.py`, `swift_ast_util.py`, other `*_ast_util.py`, `ast_merger.py`, `ast_worker.py`, `scoped_ast_util.py`) | code, trace, diff, data flow |
| `core/lang_util/call_graph_util.py`, `call_tree_util.py` | data flow, perf, call tree generation |
| `core/call_tree/`, `core/ast_index.py` | code, diff |
| `utils/output_directory_provider.py`, `utils/filtered_file_finder.py`, `utils/config_util.py`, `utils/file_util.py` | all analyzers |
| `orchestration/` package and its `__init__` exports | code, trace, diff, data flow |
| `issue_filter/`, `report/report_generator.py`, `report/enhanced_report_generator.py` | code, trace, diff |

### Shared modules: additive changes allowed

| Module | Allowed change | Guardrail |
| --- | --- | --- |
| `core/constants.py` | Add new `INTERNAL_FLOW_*` constants only | Do not rename, remove, or change the value of any existing constant |
| `core/lang_util/code_navigation.py` (`CodeNavigationServer`) | Add new tools as new methods; register them in `get_tool_descriptions` / `execute_tool` | Existing tool names, signatures, outputs, and the tool description text the security prompts depend on stay unchanged. Prefer a subclass (`InternalFlowNavigationServer`) in a new module if registering tools would change the existing description text |

### Shared artifacts: read only

- The merged AST call graph (`NESTED_CALL_GRAPH_FILE`, `MERGED_SYMBOLS_FILE`,
  `MERGED_DEFINED_CLASSES_FILE`) and other files in the code insights directory are produced and read
  by the other analyzers. Read them; never add keys to them or rewrite them. State accesses go in
  the new `state_accesses.json`.
- The directory-classification results and caches are shared. Do not change their format or location.
- Write new artifacts only under `data_flow_analysis/` and the reports directory, with file names
  that no other analyzer uses.

### Import safety

- New modules must not be imported at module level from any shared module. Import them only from
  `data_flow_analyzer.py`, and lazily inside the methods that use them (same as the existing
  `ExternalInputAnalyzer` / `SinkAnalyzer` imports), so other analyzers never load them.
- New modules must not add third-party dependencies. If one is unavoidable, record it in the
  Decision log and confirm the other analyzers still import and run without it installed.

## Existing code to reuse

| Need | Existing code |
| --- | --- |
| Pipeline entry point and step orchestration | `hindsight/analyzers/data_flow_analyzer.py` (`DataFlowAnalysisRunner.run`) |
| CLI arguments | `hindsight/analyzers/data_flow/cli_args.py` |
| Call graph (call edges only) | `core/lang_util/call_graph_util.py` (`CallGraph`, `load_call_graph_from_json`) |
| Indirect call edges from selectors | `analyzers/data_flow/selector_edges.py` (also shows how to read function bodies from `context.start/end`) |
| Path search with budgets | `analyzers/path_discovery.py` (`PathDiscovery`) |
| LLM worker pool, rate limit, cache, retry | `analyzers/external_input_analyzer.py`, `analyzers/sink_analyzer.py`, `analyzers/flow_vulnerability_analyzer.py` |
| LLM client | `orchestration/pipeline_security.py` (`open_security_llm`) |
| Code navigation tools for the LLM | `core/lang_util/code_navigation.py` (`CodeNavigationServer`) |
| Knowledge catalog exposed as an LLM tool | `core/knowledge/cwe_store.py` (`CWEStore`) |
| Work prioritization under a cap | `analyzers/data_flow/flow_prioritizer.py` |
| HTML report and loading previous findings | `analyzers/data_flow/vulnerability_report_writer.py` |
| Tunable limits | `core/constants.py` (`FLOW_VULN_*`, `PATH_DISCOVERY_*`) |

Gap to fill: the merged call graph records `functions_invoked`, `data_types_used`, and
`constants_used` per function, but not property/ivar reads and writes, persisted keys,
argument-to-parameter mapping, or return-value flow.

## New artifacts (written to `<out-dir>/<repo>/data_flow_analysis/`)

| File | Produced by |
| --- | --- |
| `state_accesses.json` | Phase 2 |
| `data_items.json`, `data_flow_graph.json` | Phase 3 |
| `function_contracts.json`, `contract_cache.json` | Phase 4 |
| `prioritized_data_items.json` | Phase 5 |
| `logic_precheck_candidates.json` | Phase 6 |
| `logic_check_cache.json`, `prompts_sent/internal_flows/` | Phase 7 |
| `internal_flow_issues.json` | Phase 8 |
| HTML report in the reports directory | Phase 9 |

---

## Phase 0: Regression baseline (before any code change)

Capture how the other analyzers behave today so later phases can prove nothing changed.

- [x] Run the full test suite and record the pass/fail/skip counts in the Decision log. Note any tests that already fail so they are not blamed on this change.
- [x] Record the existing tests that cover the shared code and the three analyzers, to rerun after every phase (the "regression set"):
  - `tests/orchestration/test_pipeline_diff.py`, `tests/orchestration/test_pipeline_trace.py`, `tests/orchestration/test_context.py`
  - `tests/report/test_report_generator.py`, `tests/report/test_vulnerability_report_generator.py`
  - `tests/ast/` (including `test_cast_util.py`), `tests/utils/test_filtered_file_finder.py`
  - `tests/analyzers/test_base_analyzer.py`, `tests/analyzers/test_directory_classifier.py`
  - all existing tests under `tests/analyzers/` and `tests/analyzers/data_flow/`
- [x] Add import smoke tests (`tests/analyzers/test_analyzer_imports.py`) that import `hindsight.analyzers.code_analyzer`, `hindsight.analyzers.trace_analyzer`, `hindsight.diff_analyzers.git_simple_diff_analyzer`, and `hindsight.analyzers.data_flow_analyzer`, and build each one's argument parser with `--help` semantics (parse a minimal valid argument list). These must pass before and after every phase.
- [ ] Pick a small sample repository. Run AST generation once and save copies of the merged call graph, merged symbols, and merged defined-classes files as the baseline.
  > Note: No sample repository was chosen and no LLM run was made in this session. AST generation needs LIBCLANG_PATH and directory classification needs the LLM.
- [ ] Run `code_analyzer`, `git_simple_diff_analyzer` (on one commit), and `trace_analyzer` (on one sample trace) against the sample repository. For each, record: exit status, the list of artifact files produced, and the issue count. Store these in the Decision log as the behavioral baseline.
  > Note: Needs a sample repository, a commit, a sample trace and LLM access. Not done in this session.
- [ ] **Done when:** the baseline counts, regression set, import smoke tests, and saved artifacts are recorded.
  > Note: The analyzer-run and AST baselines (the two items above) are missing.

## Phase 1: Option, constants, and pipeline wiring

- [x] Add `--check-internal-flows` (`store_true`) to `data_flow/cli_args.py`, with help text and an example in the epilog.
- [x] Add `INTERNAL_FLOW_*` constants to `core/constants.py`: rate limit, default workers, max tool iterations, max data items to check, max functions to summarize, min report confidence, confirmed confidence. Append them as a new block; do not touch existing constants.
- [x] Add a `check_internal_flows` parameter to `DataFlowAnalysisRunner.run()` and pass it from `main()`.
- [x] Add a `_run_internal_flow_analysis(config, call_tree, max_workers)` method that calls Phases 2–9 in order, each as its own private method with a `=== ... ===` log header like the existing steps.
- [x] In `run()`, when the flag is set, call `_run_internal_flow_analysis` after Step 3 (call tree) and skip Steps 4–7 (see Decision log D1).
- [x] Make `--generate-report-from-existing-issues` combined with `--check-internal-flows` regenerate the internal-flow report from `internal_flow_issues.json` (implemented in Phase 9; add the branch now with a stub).
- [x] Tests: argument parsing for the new flag; `run()` calls the internal pipeline and skips Steps 4–7 when set; security pipeline unchanged when not set (mock the step methods).
- [x] Regression: `git diff core/constants.py` shows only added lines; the Phase 0 regression set and import smoke tests pass.
- [x] **Done when:** the flag parses, the pipeline branch runs end to end with stubbed phases, and all existing tests still pass.

## Phase 2: Extract state accesses (deterministic)

New module: `analyzers/data_flow/state_access.py`

- [x] Define a `StateAccess` record: `function`, `data_item`, `kind` (`read` | `write` | `mutate`), `file`, `line`, `snippet`.
- [x] Define data item identifiers:
  - `prop:<Class>.<name>` for properties and ivars (resolve `self`/`_ivar` to the class from the `Class::method` node name)
  - `global:<name>` for globals and statics
  - `defaults:<key>` for UserDefaults/NSUserDefaults keys
  - `coding:<Class>.<key>` for NSCoding keys and Codable `CodingKeys`
  - `coredata:<Entity>.<attribute>` for Core Data `value(forKey:)`/`setValue:forKey:`
  - `notification:<name>` for notification post/observe
  - `keychain:<service/account>` where the key is a literal
- [x] Read each function body using `context.start/end` from the merged call graph (same approach as `selector_edges.py`). Treat the merged call graph as read only; do not change the AST utilities in `core/lang_util/` to emit state accesses (see D4).
- [x] Detect accesses for Objective-C and C: `self.x = `, `_x = `, `[self setX:]`, `self.x` reads, `x++`/`+=`, mutating sends (`addObject:`, `removeObject...`, `setObject:forKey:`).
- [x] Detect accesses for Swift: `self.x = `, bare-property assignment inside a type, `x +=`, mutating calls (`append`, `insert`, `remove`, `removeAll`), reads, `didSet`/`willSet` bodies as writers' side effects.
- [x] Detect persisted keys and notifications from string literals and `static let` key constants (resolve a constant to its literal when it is defined in the repo).
- [x] For languages without a dedicated extractor, record nothing here; Phase 4 contracts still describe state for those functions (see D2).
- [x] Respect `include_directories` / `exclude_directories` / `exclude_files` via `_should_analyze_function`.
- [x] Write `state_accesses.json` and log counts per kind and per item type.
- [x] Tests: one test per access pattern above (Objective-C and Swift), `self` → class resolution, key-constant resolution, filtered files ignored.
- [x] **Done when:** running against the Phase 10 fixture repo finds every seeded property, key, and notification access.

## Phase 3: Data-flow graph and data-item index

New module: `analyzers/data_flow/data_flow_graph.py`

- [x] Build a graph with typed edges: `call` (from `CallGraph` plus `add_selector_edges`), `write` (function → item), `read` (item → function), `post`/`observe` (notifications), `persist`/`load` (defaults, coding, Core Data, keychain).
- [x] Build the data-item index: for each item, its writers, readers, mutators, owning class, and item type.
- [x] Add helpers: `writers_of(item)`, `readers_of(item)`, `items_touched_by(function)`, `paths_between(writer, reader)` (reuse `PathDiscovery` BFS with a depth cap).
- [x] Detect paired operations by item and name: encode/decode (same `coding:` items), save/load (same `defaults:`/`coredata:`/`keychain:` items), `add*`/`remove*`, `register*`/`unregister*`, `start*`/`stop*`, observe/remove-observer.
- [x] Write `data_flow_graph.json` and `data_items.json` (with writer/reader counts).
- [x] Tests: edge construction from fixture state accesses, index lookups, pair detection, path helper respects depth cap.
- [x] **Done when:** the graph for the fixture repo links every seeded writer to its readers.

## Phase 4: Function contracts (LLM)

New modules: `analyzers/function_contract_analyzer.py`, `analyzers/data_flow/function_contract_prompts.py`

- [x] Define the contract JSON schema per function:
  - `parameters`: name, can_be_nil, valid range, units, format/encoding, sentinel values, assumptions
  - `returns`: same fields, plus what is returned on error
  - `state_writes`: data item, value shape, can_be_nil, units/format, conditions under which it is written
  - `state_reads`: data item, what the function assumes about it (non-nil, initialized, normalized, units)
  - `error_behavior`: throws / returns nil / returns default / silently returns / logs only
  - `threading`: queue or actor it runs on, or what it assumes
  - `side_effects`: persistence, notifications, UI updates
- [x] Implement `FunctionContractAnalyzer` modeled on `ExternalInputAnalyzer`: async workers, rate limit, MCP tool loop, incremental cache callback, retry of failed items after backoff.
- [x] Key the cache by function name plus a hash of the function body, so edited functions are re-summarized and unchanged ones are not.
- [x] Validate each LLM answer against the schema; treat invalid answers as failures that get retried.
- [x] Give the LLM the Phase 2/3 facts for the function (its state accesses and callers/callees) in the prompt so it does not have to rediscover them.
- [x] Add MCP tools for the LLM: `get_state_accesses(symbol)`, `get_item_writers(item)`, `get_item_readers(item)`, `get_function_contract(symbol)` (the last returns cached contracts; used in Phase 7). Put them in a new subclass `InternalFlowNavigationServer(CodeNavigationServer)` in `analyzers/data_flow/internal_flow_navigation.py`, so `CodeNavigationServer` and the tool list the security prompts see stay unchanged (see **Compatibility with other analyzers**).
- [x] Regression: `core/lang_util/code_navigation.py` is unchanged (or only additive, with the reason in the Decision log); `test_external_input_analyzer.py`, `test_flow_vulnerability_analyzer.py`, and the Phase 0 regression set pass.
- [x] Only summarize functions that touch items selected in Phase 5, plus their direct callers/callees, capped by `INTERNAL_FLOW_MAX_FUNCTIONS` (see D3).
- [x] Write `function_contracts.json`.
- [x] Tests (mocked LLM): schema validation, cache hit/miss on body change, retry on failure, new MCP tools return correct data.
- [ ] **Done when:** contracts for the fixture repo capture each seeded fact (nil-able writes, units, error paths).
  > Note: Needs a real LLM run. The end-to-end test uses scripted contracts.

> Note: Phase 5 must run before the contract summarization step so the scope is known.
> Implement Phase 4's code first, but call it after Phase 5 in `_run_internal_flow_analysis`.

## Phase 5: Prioritize data items

New module: `analyzers/data_flow/data_item_prioritizer.py`

- [x] Score each data item. Higher score for: persisted (`defaults:`, `coding:`, `coredata:`, `keychain:`), more than one writer, writers in more than one class, written and read in different functions, accessed from code that dispatches to other queues or uses `async`, read by UI code, part of a detected pair.
- [x] Lower score for: written once in an initializer and only read afterward, private items with a single writer and reader in the same function.
- [x] Return the top `INTERNAL_FLOW_MAX_DATA_ITEMS` items and a count of skipped items by type (same shape as `prioritize_flows`).
- [x] Allow config overrides: `internal_flow_max_data_items`, `internal_flow_include_items` (glob patterns that are always included).
- [x] Write `prioritized_data_items.json` and log what was skipped.
- [x] Tests: ordering by score, cap and skipped counts, include-patterns override.
- [x] **Done when:** the fixture repo's seeded items are all ranked within the cap.

## Phase 6: Deterministic pre-checks

New module: `analyzers/data_flow/logic_prechecks.py`

Cheap checks that produce candidate issues with evidence. Phase 7 confirms them with the LLM.

- [x] Nil mismatch: a writer's contract or code can store `nil`/`NULL`, and a reader force-unwraps or dereferences without a check.
- [x] Persisted key written but never read, or read but never written.
- [x] Encode/decode key sets differ for the same class.
- [x] Notification posted with no observer, or observed but never posted.
- [x] Paired operation missing its partner (e.g. `addObserver` with no matching removal in the same class).
- [x] Same item written with different literal units or formats in different writers (e.g. `* 1000` in one writer, none in another), using contract `units` fields where available.
- [x] Write `logic_precheck_candidates.json` with `check`, `data_item`, `evidence` (file/line/snippet for each side).
- [x] Tests: one positive and one negative case per check.
- [x] **Done when:** every seeded bug in the fixture repo that these checks cover appears as a candidate.

## Phase 7: LLM logic checks

New modules: `analyzers/logic_flow_checker.py`, `analyzers/data_flow/logic_flow_prompts.py`, `core/knowledge/logic_bug_catalog.py`

- [x] Create the logic-bug catalog (like `CWEStore`, with lookup by category and a short description, examples, and what to look for):
  - contract mismatch (nil, range, units, format, sentinel)
  - inconsistent handling across paths (validation/normalization on some paths only)
  - lost data (early return skips persist, overwrite before read, dropped in conversion, swallowed error)
  - stale or derived state (cached/derived value not recomputed; related fields updated non-atomically)
  - lossy conversion (truncation, rounding, timezone, locale, encoding)
  - ordering (read before initialization, use after reset/invalidation)
  - concurrency (check-then-act, lost update across queues, UI state written off the main thread)
  - boundaries (empty collection, off-by-one, overflow, max values)
  - asymmetric round trip (encode/decode, save/load, migration drops fields)
- [x] Implement `LogicFlowChecker` modeled on `FlowVulnerabilityAnalyzer` (worker pool, tool loop, prompt logging, cache, `failed_flow_keys` equivalent). Three unit-of-work types:
  - **Hop check:** a call or write→read edge between prioritized functions; compare the producer's guarantees with the consumer's assumptions.
  - **Data-item consistency check:** one data item with all its writers' and readers' contracts; look for disagreement between them.
  - **Pair check:** one detected pair (encode/decode, save/load, add/remove); check that they mirror each other.
- [x] Feed Phase 6 candidates into the matching unit of work as hints, marked as unconfirmed.
- [x] Expose the catalog and the Phase 4 MCP tools to the LLM.
- [x] Require each finding to include: `category`, `data_item`, `file`, `line`, `summary`, `failure_scenario` (concrete inputs or state, then the wrong outcome), `evidence` (the code locations on each side), `confidence`. Discard findings without a concrete `failure_scenario`.
- [x] Cache by unit-of-work key plus hashes of the involved contracts, so unchanged units are not re-checked.
- [x] Order work: pair checks and data-item checks for the highest-priority items first, then hop checks, within a total cap.
- [x] Tests (mocked LLM): each unit type builds the expected prompt, findings without a scenario are dropped, cache keys change when a contract changes.
- [ ] **Done when:** with a real LLM, the fixture repo's seeded bugs are found (target in Phase 10).
  > Note: Needs a real LLM run (Phase 10).

## Phase 8: Verification and de-duplication

New module: `analyzers/logic_finding_verifier.py`

- [x] For each finding, run a separate adversarial prompt that tries to disprove it: look for guards, validation elsewhere, or callers that make the scenario impossible. Output `confirmed` / `refuted` plus a reason.
- [x] Drop refuted findings and findings below `INTERNAL_FLOW_MIN_REPORT_CONFIDENCE`; set `needs_review=True` below `INTERNAL_FLOW_CONFIRMED_CONFIDENCE`.
- [x] De-duplicate findings that share data item, category, and location; keep the one with the best evidence and merge the others' locations into it.
- [x] Write `internal_flow_issues.json` and log counts by category and confidence.
- [x] Tests: refuted findings removed, thresholds applied, duplicates merged.
- [ ] **Done when:** findings on the fixture repo are de-duplicated and none of the fixture's correct-code controls are reported.
  > Note: Duplicates are merged and refuted findings are dropped (tests). The "no controls reported" part needs a real LLM run.

## Phase 9: Report

- [x] Add `analyzers/data_flow/internal_flow_report_writer.py` to render findings grouped by data item, then category, showing failure scenario and evidence. Reuse helpers from `vulnerability_report_writer.py` / `report/vulnerability_report/` by calling them; do not change their existing function signatures or output, which Step 7 and `test_vulnerability_report_generator.py` depend on. Do not use or change `report/report_generator.py` or `report/enhanced_report_generator.py` (used by the code, diff, and trace analyzers).
- [x] Add `load_internal_flow_issues(data_flow_dir)` and complete the Phase 1 `--generate-report-from-existing-issues` branch.
- [x] Log the report path at the end of the run, like Step 7 does.
- [x] Tests: report renders for sample findings; report from existing issues works and fails cleanly when the file is missing.
- [x] Regression: `tests/report/` and `tests/analyzers/data_flow/test_report_from_existing_issues.py` pass; the Step 7 report is unchanged for the same `vulnerabilities.json`.
- [x] **Done when:** a fixture run produces a readable HTML report.

## Phase 10: Fixture repo, end-to-end test, and tuning

- [x] Create a small fixture repo under `hindsight/tests/fixtures/internal_flows/` with Objective-C and Swift files containing seeded bugs, one per catalog category, each marked with a `// SEEDED: <category>` comment:
  - nil written, force-unwrapped by reader
  - milliseconds written, seconds assumed
  - email normalized on one path only
  - `encode(with:)` / `init(coder:)` key mismatch
  - early return skips persist
  - derived `total` not recomputed
  - UI property written off the main thread
  - off-by-one on an empty array
- [x] Add matching correct-code controls (same patterns, handled correctly) that must not be reported.
- [x] End-to-end test with a mocked LLM that returns canned contracts and findings: the pipeline runs with `--check-internal-flows`, writes all artifacts, and produces the report.
- [ ] Manual run with a real LLM on the fixture repo: record found / missed seeded bugs and any false positives in the Decision log. Target: at least 7 of 8 seeded bugs found and no controls reported.
  > Note: Not done in this session (needs LLM access and a person to review the results).
- [ ] Tune prompts, prioritization weights, and caps until the target is met.
  > Note: Depends on the real-LLM run above.
- [ ] Run on one real repository; manually review 20 findings; record precision and the main false-positive causes in the Decision log; adjust.
  > Note: Not done in this session.
- [x] Run the full test suite; all tests pass.
- [ ] **Done when:** the fixture target is met, the real-repo review is recorded, and the suite passes.
  > Note: The suite passes; the real-LLM fixture target and the real-repo review are open.

## Phase 11: Documentation

- [x] Update the module docstring of `data_flow_analyzer.py` and the CLI epilog to describe `--check-internal-flows`, its steps, and its artifacts.
- [x] Document the new config keys (`internal_flow_max_data_items`, `internal_flow_include_items`, `internal_flow_max_functions`) wherever existing config keys are documented.
- [x] **Done when:** someone can run the option and interpret its output from the docs alone.

## Phase 12: Regression check of the other analyzers

Compare against the Phase 0 baseline. Every box here must be checked before the change is considered done.

- [x] List every changed file outside the new modules (`git diff --stat` against the starting commit). Each one must be either `data_flow_analyzer.py`, `data_flow/cli_args.py`, `core/constants.py` (added lines only), or a file with a Decision log entry justifying the change.
- [x] Confirm no shared module from the **do not modify** table changed, or that each change is additive and logged.
- [x] Confirm no new module is imported at module level by any shared module (search for the new module names outside `data_flow_analyzer.py`, the new modules, and their tests).
- [x] Full test suite: pass/fail/skip counts match the Phase 0 baseline plus the new tests; no test that passed in Phase 0 fails now.
- [x] Import smoke tests from Phase 0 pass.
- [ ] Regenerate the AST for the Phase 0 sample repository; the merged call graph, merged symbols, and merged defined-classes files are identical to the saved baseline copies.
  > Note: No Phase 0 AST baseline. The AST utilities did not change (checksums match the backup).
- [ ] Rerun `code_analyzer` on the sample repository: exits successfully, produces the same set of artifact files, and its issue count is in line with the baseline (LLM output varies between runs; investigate any large difference or any new error or warning in the log).
  > Note: No Phase 0 run baseline (see Phase 0). Shared modules are unchanged and the import smoke tests pass.
- [ ] Rerun `git_simple_diff_analyzer` on the same commit: same checks as above.
  > Note: Same as above.
- [ ] Rerun `trace_analyzer` on the same sample trace: same checks as above.
  > Note: Same as above.
- [ ] Run `data_flow_analyzer` without `--check-internal-flows` on the sample repository: Steps 4–7 run as before and produce the same artifact files; `candidate_flows.json` is identical when the source/sink caches are reused.
  > Note: Not run on a real repository. The test `test_security_pipeline_unchanged_when_flag_is_off` shows Steps 4-7 still run in order when the flag is off.
- [x] Record the results of this phase in the Decision log.
- [ ] **Done when:** all checks above pass and are recorded.
  > Note: The real-run checks above are open.

## Out of scope (possible follow-up)

- Runtime confirmation: recording the app while it runs and keeping only flows that actually execute. Static checks report flows that *can* happen; contract mismatches are worth reporting regardless.
- Full AST-based state-access extraction for Swift (index store / SourceKit) to replace the Phase 2 text-based extractor. If this is done by changing the shared AST utilities, it needs its own plan and a full regression of the code, diff, and trace analyzers.
- State-access extractors for Java, Kotlin, Go, Python, and JavaScript/TypeScript.

---

## Decision log

Record decisions and measurements here as you go.

- **D1:** `--check-internal-flows` runs the internal-flow phases instead of security Steps 4–7. To get both, run twice; the AST and call tree artifacts are reused between runs.
- **D2:** Phase 2 starts with Objective-C, C, and Swift. Other languages rely on Phase 4 contracts alone until dedicated extractors exist.
- **D3:** Contracts are only generated for functions that touch prioritized data items, plus their direct callers and callees, to keep LLM cost bounded.
- **D4:** State accesses are extracted in a new data-flow module by reading function bodies, not by changing the shared AST utilities or the merged call graph format, because `code_analyzer`, `git_simple_diff_analyzer`, and `trace_analyzer` depend on both.
- **D5:** New LLM tools go in a `CodeNavigationServer` subclass, so the tool list and descriptions used by the existing security steps do not change.
- **D6:** The phase orchestration lives in `analyzers/data_flow/internal_flows/pipeline.py` (`InternalFlowPipeline`, one method and `=== ... ===` log header per phase), not in private methods of `DataFlowAnalysisRunner`. `data_flow_analyzer.py` was 1406 lines and the 1500-line limit applies (it is 1490 now). The runner has one new method, `_run_internal_flow_analysis`, that builds the inputs and runs the pipeline. The report-from-existing branch calls `regenerate_internal_flow_report` in the report writer.
- **D7:** New modules are grouped in subpackages (CLAUDE.md principle 8) instead of the flat paths in this plan: `analyzers/data_flow/internal_flows/` (all phase modules, including `function_contract_analyzer.py`, `logic_flow_checker.py`, `logic_finding_verifier.py`), `report/internal_flow_report/` (HTML generator and template), `core/knowledge/logic_bug_catalog.py` + `.yaml`. Prompts are in `core/prompts/internal_flows/*.md`. Tests are in `tests/analyzers/data_flow/internal_flows/`. Interfaces between phases: `plans/INTERNAL_FLOWS.md`.
- **D8:** The repository is not a git checkout. Before any change, the sources were copied to `~/Hindsight_backups/internal_flows_2026-11-16/` with a `SHA256SUMS` file. "Unchanged" checks compare against these checksums instead of `git diff`.
- **D9:** One shared LLM tool loop (`internal_flows/llm_conversation.py`) and one bounded worker pool (`worker_pool.py`, `asyncio.TaskGroup`) serve Phases 4, 7 and 8. All three phases share one rate limiter and one LLM client per run. Caches use atomic writes (`artifacts.JsonCache`).
- **D10:** `--check-internal-flows` artifacts that the plan did not name: `logic_verification_cache.json` (Phase 8 cache), and the conversation logs are split into `prompts_sent/internal_flows/{contracts,checks,verification}/`.
- **D11:** Phase 5 `internal_flow_include_items` matches are added on top of the cap (they do not push out higher-scoring items). Config key `internal_flow_max_work_units` (default 300) caps Phase 7 units of work.
- **D12:** The Phase 6 units check also flags one writer that scales by 1000 while another stores the value unscaled. Writers that store a plain literal (`= 0`, `= nil`) are treated as resets and are ignored.
- **D13:** A finding whose verification fails (LLM error) is kept as `verdict: "unverified"` with `needs_review: true`, and is verified again on the next run.
- **Phase 0 baseline (2026-11-16):** full suite 1383 passed, 3 failed, 16 skipped. The 3 failures were already there: `tests/analyzers/test_base_analyzer.py` (`test_initialize_sets_initialized_flag`, `test_analyze_function_after_initialization`, `test_finalize_does_nothing_by_default`); they need `LIBCLANG_PATH`. Import smoke tests: `tests/analyzers/test_analyzer_imports.py` (9 tests; `--help` runs in a subprocess because the code, trace and diff analyzers build their parsers inside `main()`).
- **Phase 12 result (2026-11-16):** files changed outside the new modules: `analyzers/data_flow_analyzer.py`, `analyzers/data_flow/cli_args.py`, `core/constants.py` (an appended block only), `docs/DATA_FLOW_ANALYZER.md`. Every other pre-existing file in `hindsight/` matches the backup checksums, including every shared module in the do-not-modify table. No shared module imports a new module; `data_flow_analyzer.py` imports them lazily inside methods. Full suite: 1549 passed, 3 failed (the same 3 as Phase 0), 16 skipped; 166 new tests. The real-repository reruns are still open (see the notes above).
