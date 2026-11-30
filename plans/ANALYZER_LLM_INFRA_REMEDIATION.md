# Analyzer LLM Infrastructure Remediation — Progress

## Goal

Implement `docs/ANALYZER_LLM_INFRA_REMEDIATION_PLAN.md` (Phases 0–8). Each change lands with its tests.

## Baseline (before any change)

- Full suite: 1629 passed, 16 skipped, 3 failed.
- Pre-existing failures (not caused by this work):
  - `analyzers/test_base_analyzer.py::TestBaseAnalyzer::test_initialize_sets_initialized_flag`
  - `analyzers/test_base_analyzer.py::TestBaseAnalyzer::test_analyze_function_after_initialization`
  - `analyzers/test_base_analyzer.py::TestBaseAnalyzer::test_finalize_does_nothing_by_default`
- The repository is not a git checkout. A snapshot is at `~/hindsight_backups/Hindsight_pre_remediation_20261130`.

## Decisions (confirmed by the user)

- Phase 4 (revised 2026-11-30): no native tool calling and no flag. The text protocol (fenced JSON with a
  `"tool"` key), as used by the data-flow analyzers, is the single mechanism. Phase 4 becomes: one shared
  tool-call extraction (`llm/tool_protocol.py`) for every analyzer, and one data-flow conversation loop
  (`run_tool_conversation`) instead of per-analyzer loops.
- Phase 8.7 remainder (repo-wide `pass`/`continue` review, ruff rules): left open by decision.
- Phase 7: delete the dead trace modules, the unused import, and tests that only cover them.
- Phase 6.3: `--clean` keeps `knowledge.db` / `-wal` / `-shm`; new `--clean-knowledge` does a full reset.
- Phase 8.6: delete the duplicate LLM exception classes from `core/exceptions.py`; `llm.errors.LLMError`
  subclasses `HindsightError`. No aliases.

- Phase 0: do not write tests that demonstrate bugs (no `xfail` repros, no "warning emitted today"
  probes). Fix the bugs directly; each fix carries its own tests. Phase 0 keeps only the golden
  outputs. The client-count probe is written in Phase 2 with the `== 1` assertion.
- Phase 8.7 ruff rules: there is no CI config and ruff is not installed in `.venv`; decide at the end.

## Execution Order

Phases overlap heavily on files, so work is grouped into file-disjoint streams.

1. Wave A (parallel):
   - A1: Phase 0 golden outputs, then Phase 1 (LLM core, pipelines, response challenger).
   - A2: Phase 8.1, 8.3, 8.4 (except `git_simple_diff_analyzer.py`), 8.6, 8.9 (except
     `git_simple_diff_analyzer.py`). Owns `core/exceptions.py` and `llm/errors.py`.
   - A3: Phase 7, 8.2, 8.5, and the `git_simple_diff_analyzer.py` parts of 8.4 / 8.9.
2. Wave B (parallel):
   - B1: Phase 5 (non-sink prompts), Phase 2.1, 2.2, and 8.7 for `worker.py`, issue filters,
     `prior_knowledge.py`.
   - B2: data-flow stream: Phase 5 sink prompts, 2.3, 6, 8.7 data-flow sites, 8.8.
3. Wave C runs Phase 3 and the revised Phase 4 in parallel (C1: 3.1, 3.2, 3.3 diff; C2: 3.3 data-flow + Phase 4).

## Checklist

### Phase 0 — Safety net
- [x] Tool parser bug repro (dropped by decision; covered by Phase 1.1 tests)
- [x] Client count probe (moved to Phase 2)
- [x] Event-loop blocking probe (dropped by decision; covered by Phase 1.2 tests)
- [x] Golden outputs for `extract_json` / `validate`

### Phase 1 — Quick correctness fixes
- [x] 1.1 Tool-call extraction via balanced-brace scanner
- [x] 1.2 Knowledge store off the event loop
- [x] 1.3 Response challenger knowledge tools
- [x] 1.4 Remove redundant JSON parsing
- [x] 1.5 httpx client tuning

### Phase 2 — One shared client per run
- [x] 2.1 Async issue filters
- [x] 2.2 Async variants for remaining sync-bridge callers
- [x] 2.3 Data-flow analyzer: one event loop

### Phase 3 — Schema validation with pydantic
- [x] 3.1 Tool arguments
- [x] 3.2 Final stage output
- [x] 3.3 Diff and data-flow parsers

### Phase 4 — One tool-call mechanism (revised)
- [x] Data-flow analyzers parse tool calls with `llm/tool_protocol.py` (no private regexes)
- [x] Flow vulnerability, sink, external input use `run_tool_conversation` (one loop)

### Phase 5 — Externalize inline prompts
- [x] Sink analyzer prompts
- [x] Diff Da / Db user messages
- [x] Iteration nudges
- [x] Stage fallbacks / challenger fallback
- [x] Strict placeholders
- [x] No-inline-prompt guard test

### Phase 6 — Data-flow knowledge gaps
- [x] 6.1 Inject prior knowledge
- [x] 6.2 Knowledge-store guidance in prompts
- [x] 6.3 Preserve `knowledge.db` on `--clean`
- [x] 6.4 Summaries for classification stages
- [ ] 6.5 Catalog lookups via `ToolRegistry` (deferred; FTS5 catalog deferred by plan)

### Phase 7 — Cleanup
- [x] Delete dead trace modules
- [x] Delete `project_summary_generator.py`
- [x] Worker defaults
- [x] Deduplicate data-flow retry blocks

### Phase 8 — Exception handling and resource cleanup
- [x] 8.1 `caffeinate -w`
- [x] 8.2 Close dedupe stores
- [x] 8.3 Harden AST subprocess
- [x] 8.4 Subprocess timeouts
- [x] 8.5 No `sys.exit()` outside `main()`
- [x] 8.6 One exception hierarchy
- [ ] 8.7 Keep tracebacks (priority sites done; repo-wide sweep + ruff left open by decision)
- [x] 8.8 Structured concurrency in data-flow workers
- [x] 8.9 Smaller items

## Notes and Deviations

### Wave A results (suite: 1796 passed, 16 skipped, 3 baseline failures)

- 1.4: `StageSpec.extract_json` returns the parsed value (no wrapper record). `IterationOutcome.text`
  became `IterationOutcome.value`; `coerce_outcome_value` in `iterate.py` normalizes it.
  `pipeline_perf.py` / `pipeline_spindump.py` were updated for the rename too.
- 1.5: pool size = `(max_workers or 10) + 4`, keepalive 30 s; timeout connect 10 s, read = config,
  write 30 s, pool 10 s; ±20% retry jitter; numeric `Retry-After` honored.
- 1.2: sync `format_prior_knowledge_*` kept (data-flow uses sync tool loop); async wrappers added.
- 8.4 timeouts: git/p4 120 s, Swift AST / ast-grep 600 s, brew lookup 10 s, AST worker 3600 s (configurable).
- 8.6: the four duplicate classes had no importers. Added `ValidationError`,
  `ToolArgumentValidationError`, `StageOutputValidationError` for Phase 3.
- 8.5: new `analyzers/entrypoint_errors.py` (`AnalyzerResultError`); all paths still exit 1.
  Remaining `sys.exit` outside `main()`: `spindump_analyzer.py` `run()`, `utils/config_util.py`,
  `utils/sleep_util.py`, `issue_filter/unified_issue_filter.py` (not in the plan's list; open).
- 8.2: the radar dedupe uses `issue_tracking_deduper/.../vector_db/store.py:VectorStore`, not
  `dedupers/common/vector_store.py`; both got `__enter__/__exit__`.
- 7: `DIFF_ANALYZER_DEFAULT_WORKERS` deleted; diff CLI default now `CODE_ANALYZER_DEFAULT_WORKERS` (3).

### Wave B results (suite: 1879 passed, 16 skipped, 3 baseline failures)

- `render_prompt_file` / `fill_placeholders` added to `core/prompts/prompt_files.py` (strict `{identifier}`
  substitution; JSON braces untouched).
- 5: new prompt files `diffContextUser.md`, `diffAnalysisUser.md`, `callTreeAnalysisUser.md`,
  `diffCallTreeAnalysisUser.md`, `shared/finalIterationNudge.md`, `shared/softReminderNudge.md`,
  `data_flow/sink*.md`, `data_flow/knowledgeToolDescriptions.md`. Stage fallbacks are `FALLBACK_*`
  constants in `fallback_prompts.py`. Guard test has zero offenders. Snapshot tests byte-identical.
- 2.1: `bounded_gather` / `WorkerOutcome` moved from `orchestration/worker.py` to `llm/worker.py` (avoids an
  `issue_filter` → `orchestration` cycle). `_apply_issue_filter` prefers `afilter_issues`, else awaits an
  async callable, else `to_thread` for sync callables.
- 2.2: `FileOrDirectorySummaryGenerator.get_summary_of_file` has no live caller (only from the unused
  `_generate_file_summaries` in `git_simple_diff_analyzer.py`); async variant added, no call site.
- 2.3: new `analyzers/data_flow/llm_stages.py`; `data_flow_analyzer.py` 1503 → 699 lines.
- 8.8: `run_bounded` promoted to `analyzers/data_flow/worker_pool.py`.
- 8.7: done for worker, prior knowledge, issue filters, data-flow analyzers, `pipeline_security.py`.
  Remaining: the repo-wide `pass`/`continue` review and ruff rules.
- 6.2: the `knowledgeStore.md` includes were already present.
- 6.5: ToolRegistry routing deferred — needs analyzer-specific state in `ToolContext` and `llm/tools`
  schema changes; large churn for a 76-entry catalog.
- Open: `prompt_builder.py`, `git_simple_diff_analyzer.py`, `code_analyzer.py` were already over 1500 lines.

### Wave C results (suite: 2005 passed, 18 skipped, 3 baseline failures)

- 3.1: `validate_tool_arguments` in `llm/tools/schemas.py` (pydantic model per tool). Optional fields are now
  type-checked too. `get_openai_function_schema` deleted (no callers, no native tools).
- 3.2: `llm/output_models.py`; `StageSpec.output_model` on 16 of 18 stages (`perf_context`,
  `call_tree_context` have none). Drop counter is `IterationOutcome.dropped_items` + warning log; it is not
  wired into `TokenTracker` / analytics (open).
- 3.3 diff: `_parse_context_bundle` / `_parse_issue_list` read the validated value; malformed output retried.
- 3.3 data-flow: `contract_schema.py` on pydantic; `classification_schema.py` for sink / external input;
  dropped findings logged with reason; bad `line` rejected; bad confidence warns.
- 4 (revised): `extract_answer_block` added to `llm/tool_protocol.py`; `llm_conversation.py` moved to
  `analyzers/data_flow/`; flow vulnerability, sink, external input all use `run_tool_conversation`.
  Batch-mode array parsing in sink / external input left as is (no tool calls).
- Files over 1500 lines were all over the limit before this work (`code_analyzer.py` +21,
  `swift_ast_util.py` +6 lines). Splitting them is open.

## Open Items

- 8.7 repo-wide `pass`/`continue` review and ruff rules (left open by decision).
- 6.5 ToolRegistry routing for CWE / logic-bug lookups (deferred).
- `dropped_items` counter not yet in `TokenTracker` / analytics.
- `sys.exit` outside `main()` in `spindump_analyzer.py` `run()`, `utils/config_util.py`, `utils/sleep_util.py`.
- `sink_analyzer._extract_final_answer` / `external_input_analyzer._extract_final_answer` remain as thin
  wrappers used by tests.

