# Analyzer LLM Infrastructure — Remediation Plan

Remediation plan for the cross-analyzer audit of `code_analyzer`, `git_simple_diff_analyzer`,
`trace_analyzer`, and `data_flow_analyzer`. The audit covered five criteria:

| # | Criterion |
|---|---|
| a | `httpx` connection reuse |
| b | `async` / `await` usage |
| c | FTS5 knowledge lookup and retrieval |
| d | Prompts kept outside code files |
| e | Tool design pattern and JSON validation of tool requests and LLM output |

**Summary:** The core per-session path is sound — one pooled `httpx.AsyncClient` per `AnalysisSession`
(`hindsight/llm/client.py`), async stages with `bounded_gather`, a correctly sanitized FTS5 store
(`hindsight/core/knowledge/knowledge_store.py`), and mostly `.md`-based prompts. The defects sit at the
edges: the sync bridge creates a new client per call, sqlite runs on the event loop, tool calls are
regex-parsed with a pattern that cannot match `}` inside arguments, and LLM output is validated by
hand-written shape checks.

---

## Phase Overview

| Phase | Theme | Criteria | Risk | Size |
|---|---|---|---|---|
| 0 | Regression test safety net | all | Low | S |
| 1 | Quick correctness fixes | b, c, e | Low | S |
| 2 | One shared client per run | a, b | Medium | M |
| 3 | Schema validation with pydantic | e | Medium | M |
| 4 | Native tool calling (feature-flagged) | e | High | L |
| 5 | Externalize remaining inline prompts | d | Low | M |
| 6 | Data-flow knowledge gaps (FTS5 already wired) | c | Low | S |
| 7 | Cleanup and dead code removal | all | Low | S |
| 8 | Exception handling and resource cleanup | — | Low–Medium | M |

Phases 1, 5, 7, and 8 are independent and can proceed in parallel. Phase 3 should land before Phase 4.
Phase 8.6 (unified exception hierarchy) should land before Phase 3 so new validation errors use it.

### Testing Policy (applies to every phase)

- Every checklist item lands **with** its tests in the same change. A box is ticked only when the code
  change and its tests are both merged.
- Bug fixes start with a failing test that reproduces the bug (or an `xfail` from Phase 0 that flips to
  passing), then the fix.
- Tests live under `hindsight/tests/`, mirroring the source path (e.g. `llm/tool_protocol.py` →
  `hindsight/tests/llm/test_tool_protocol.py`). Async tests use `@pytest.mark.asyncio`, matching the
  existing suites.
- No live LLM or network calls in unit/integration tests: reuse the `FakeLLM` / `CapturingFakeLLM`
  doubles in `hindsight/tests/orchestration/` or `httpx.MockTransport`.
- Each phase's **Tests** list below is the minimum; the full suite (`pytest hindsight/tests`) must stay
  green, and changed lines should be covered (`pytest --cov` diff coverage ≥ 90% for touched modules).

---

## Phase 0 — Regression Test Safety Net

Write tests that pin current behavior (or demonstrate the bug) before changing code.

- [ ] **Tool parser bug repro.** `hindsight/tests/llm/test_tool_protocol.py`: a tool call whose argument contains
      `}` (e.g. `{"tool": "runTerminalCmd", "command": "grep -n '}' a.m"}`) and one with a nested object.
      Both are currently dropped by `_SIMPLE_PATTERN` / `_MARKDOWN_PATTERN`
      (`hindsight/llm/tool_protocol.py:31-32`). Mark `xfail` until Phase 1.
- [ ] **Client count probe.** Fixture that patches `httpx.AsyncClient.__init__` to count instances. Assert
      the count per pipeline run (code, diff, trace, data-flow). Record current counts; Phase 2 tightens
      the assertion to 1.
- [ ] **Event-loop blocking probe.** Run a knowledge tool call under `asyncio` debug mode with
      `loop.slow_callback_duration` set low and a sqlite call artificially slowed; assert a warning is
      emitted today and not after Phase 1.
- [ ] **Golden outputs.** Capture `stage.extract_json` / `stage.validate` results for a set of recorded
      LLM responses per stage in `hindsight/llm/stages.py` so Phase 3 changes can be diffed.

**Acceptance:** New tests run in CI; known-bug tests are `xfail` with a link to this document.

---

## Phase 1 — Quick Correctness Fixes

### 1.1 Tool-call extraction (`hindsight/llm/tool_protocol.py`)

- [ ] Replace `_MARKDOWN_PATTERN` and `_SIMPLE_PATTERN` with the balanced-brace scanner already in
      `hindsight/llm/json_extract.py` (`find_all_json_objects`). Keep the "contains `tool` key" filter
      and the exact-string de-duplication.
- [ ] Make the scanner string-aware (ignore braces inside JSON string literals) if it is not already.
- [ ] Log at `warning` (not silently `continue`) when a candidate containing `"tool"` fails to parse.

### 1.2 Knowledge store off the event loop

`KnowledgeStore` already serializes access with a `threading.Lock` and opens sqlite with
`check_same_thread=False`, so `asyncio.to_thread` is safe.

- [ ] `hindsight/llm/tools/knowledge_tools.py:99,150` — wrap `store.lookup(...)` and
      `store.record_learning(...)` in `await asyncio.to_thread(...)`, matching `fs.py` / `dir.py`.
- [ ] `hindsight/orchestration/prior_knowledge.py` — add async variants
      (`aformat_prior_knowledge_for_function[s]`) that run the recall in `to_thread`. Switch call sites:
      - `orchestration/pipeline_code.py:766,773,831,838,895`
      - `orchestration/pipeline_diff.py:404-408,819-830,882-893`
      - `orchestration/pipeline_trace.py:376-381`

### 1.3 Response challenger knowledge tools

- [ ] `hindsight/issue_filter/response_challenger.py:389-396` — pass the session `KnowledgeStore` into
      `build_default_registry(tool_ctx, knowledge_store=...)`. If no store is available, remove
      `lookup_knowledge` / `store_knowledge` from `stage.supported_tools` so the LLM is not offered stubs.

### 1.4 Remove redundant JSON parsing

- [ ] Change `StageSpec.extract_json` to return the parsed object (or a small `Extracted(raw, value)`
      record) instead of a string. `iterate.py:235` then stops calling `json.loads` again.
- [ ] Return the parsed value from `IterativeRunner.run` and delete the re-parse in
      `pipeline_code.py:1133,1159`, `pipeline_diff.py:1156-1191`, and `sync_bridge.py:109`.
- [ ] Remove the parse → `json.dumps` → parse round trip in `_extract_bool_verdict`
      (`stages.py:951-989`).

### 1.5 httpx client tuning (`hindsight/llm/client.py:192`)

- [ ] Pass `limits=httpx.Limits(max_connections=N, max_keepalive_connections=N, keepalive_expiry=…)`,
      where `N` is derived from `AnalysisContext.max_workers` plus headroom for parallel tool calls.
- [ ] Use a granular `httpx.Timeout(connect=…, read=…, write=…, pool=…)` instead of a single value.
- [ ] Add jitter to `DEFAULT_RETRY_DELAYS` and honor a `Retry-After` header when present.

### Tests

| Item | Test file | Cases |
|---|---|---|
| 1.1 | `hindsight/tests/llm/test_tool_protocol.py` | `}` inside a string arg; nested object arg; array arg; fenced + bare duplicates de-duped; two calls in one reply keep order; malformed candidate logs a warning (`caplog`); non-tool JSON ignored. Phase 0 `xfail`s flip to pass. |
| 1.1 | `hindsight/tests/llm/test_json_extract.py` | Scanner ignores braces inside JSON strings and escaped quotes; unbalanced input returns no match. |
| 1.2 | `hindsight/tests/llm/tools/test_knowledge_tools.py` | Handler runs `lookup` / `record_learning` off the loop (patch `asyncio.to_thread` and assert it is called; or slow store + debug-mode probe from Phase 0 emits no slow-callback warning). |
| 1.2 | `hindsight/tests/orchestration/test_prior_knowledge.py` (new) | `aformat_prior_knowledge_for_function[s]` return the same text as the sync versions; store `None` → `None`; store raising → `None` and no exception. |
| 1.2 | `test_pipeline_code_knowledge.py`, `test_pipeline_diff.py`, `test_pipeline_trace.py` | Prior-knowledge block still appears in captured system prompts after switching to async variants. |
| 1.3 | `hindsight/tests/issue_filter/test_response_challenger.py` | With a store, `lookup_knowledge` returns real results; without a store, knowledge tools are absent from `supported_tools` and from the prompt. |
| 1.4 | `hindsight/tests/llm/test_iterative_runner.py` | `run()` returns the parsed value; `json.loads` called once per final answer (patch and count). |
| 1.4 | `hindsight/tests/llm/test_sync_bridge.py` | `run_many` returns parsed objects without re-parsing; bad output yields `None` **and** a logged warning. |
| 1.5 | `hindsight/tests/llm/test_client.py` (new) | `AsyncClient` built with expected `Limits` / `Timeout`; retry delay has jitter within bounds (seeded RNG); `Retry-After` honored via `httpx.MockTransport` returning 429. |

**Acceptance:** Phase 0 tool-parser and blocking tests pass; client probe count is unchanged.

---

## Phase 2 — One Shared Client per Run

Goal: every LLM call in a run goes through the `AsyncLLMClient` owned by `AnalysisSession`.

### 2.1 Async issue filters

- [ ] Add `async def afilter_issues(..., llm: AsyncLLMClient)` to `LLMIssueFilter`
      (`issue_filter/llm_filter.py`), `LLMResponseChallenger` (`issue_filter/response_challenger.py`),
      and `UnifiedIssueFilter` (`issue_filter/unified_issue_filter.py`). Run per-issue work with
      `bounded_gather` and the session rate limiter.
- [ ] In `pipeline_code.py:1244` and the diff pipeline's `issue_filter` callback, call
      `await afilter_issues(...)` instead of `asyncio.to_thread(filter_issues)`.
- [ ] Keep the sync `filter_issues` as a thin wrapper over `SyncStageRunner` for CLI/test callers only.

### 2.2 Async variants for remaining sync-bridge callers

| Caller | Change |
|---|---|
| `core/trace_util/file_name_extractor_from_trace.py:118` | Add async `aextract(...)`; move the per-trace pre-pass in `trace_analyzer.py:483-506` inside `_run_trace_pipeline_async` and run it with `bounded_gather` on the session client. |
| `core/proj_util/file_or_directory_summary_generator.py:162` | Accept an injected `AsyncLLMClient`; the `getSummaryOfFile` tool handler awaits it directly. |
| `analyzers/directory_classifier.py:587,899` | Runs once before the session exists; acceptable to keep on `one_shot_json_sync`. Document why. |

- [ ] Update the `sync_bridge.py` docstring: it is for entry points that run outside an event loop only.
      Add a guard that logs an error if it is called while a loop is running in the same thread.

### 2.3 Data-flow analyzer: one event loop

`data_flow_analyzer.py` calls `asyncio.run(...)` four times (`:529, 739, 1048, 1141`), each with its own
client from `open_security_llm()`.

- [ ] Introduce `async def _run_llm_stages(...)` that opens one `AsyncLLMClient` and runs the internal
      flow pipeline, `ExternalInputAnalyzer`, `SinkAnalyzer`, and `FlowVulnerabilityAnalyzer`
      sequentially within one `asyncio.run`.
- [ ] Inside the analyzers' async workers, move blocking work to threads:
      `mcp_server.execute_tool` / `cwe_store.execute_tool` (`flow_vulnerability_analyzer.py:313`,
      `external_input_analyzer.py:377`, `sink_analyzer.py:389`), `_persist_to_cache`, and
      `_log_conversation` (`flow_vulnerability_analyzer.py:341,406-416`).
- [ ] `pipeline_security.py:82-87` — replace the catch-all that returns `""` with specific exceptions
      (`LLMError`, `httpx.HTTPError`); log and re-raise anything else.

### Tests

| Item | Test file | Cases |
|---|---|---|
| 2.1 | `hindsight/tests/issue_filter/test_llm_filter.py` (new) | `afilter_issues` uses the injected client (fake records calls); parse failure keeps the issue; concurrency bounded (fake tracks max in-flight). |
| 2.1 | `hindsight/tests/issue_filter/test_response_challenger.py`, `test_unified_issue_filter.py` (new) | Async path produces the same kept/dropped set as the sync wrapper on fixed fake responses. |
| 2.1 | `hindsight/tests/orchestration/test_pipeline_code.py`, `test_pipeline_diff.py` | Filters run on the session client: client-count probe == 1; no `asyncio.to_thread(filter_issues)` call. |
| 2.2 | `hindsight/tests/core/trace_util/test_file_name_extractor.py` (new) | `aextract` parses fenced and bare JSON; empty/invalid → `[]` with warning. |
| 2.2 | `hindsight/tests/orchestration/test_pipeline_trace.py` | File-name extraction runs inside the pipeline, concurrently, on the session client. |
| 2.2 | `hindsight/tests/llm/test_sync_bridge.py` | Calling the bridge while a loop runs in the same thread logs an error. |
| 2.3 | `hindsight/tests/analyzers/data_flow/test_llm_stages.py` (new) | `_run_llm_stages` opens exactly one client for all four stages; one `asyncio.run`. |
| 2.3 | `test_flow_vulnerability_analyzer.py`, `test_external_input_analyzer.py`, `test_sink_analyzer.py` (new) | Tool execution and cache/log writes run via `to_thread` (patched); results unchanged. |
| 2.3 | `hindsight/tests/orchestration/test_pipeline_security.py` (new) | `LLMError` / `httpx.HTTPError` → `""` + warning; unexpected `RuntimeError` propagates. |

**Acceptance:** The Phase 0 client probe asserts exactly one `httpx.AsyncClient` per run for code, diff,
trace, and data-flow pipelines (directory classification excluded).

---

## Phase 3 — Schema Validation with Pydantic

`pydantic>=2.11` is already in `requirements.txt` but is used only in
`config/llm_providers/llm_provider_config.py`.

### 3.1 Tool arguments

- [ ] Generate a pydantic model per tool from `TOOL_DEFINITIONS` (`llm/tools/schemas.py`) at import
      time using `pydantic.create_model`, honoring `required`, types, `enum`, defaults, and `aliases`
      (via `Field(validation_alias=AliasChoices(...))`).
- [ ] Replace `validate_tool_parameters` / `normalize_parameters` with `Model.model_validate(args)`.
      Set `extra="ignore"` but log unknown keys at debug.
- [ ] Return the pydantic `ValidationError` summary to the LLM as the tool error so it can self-correct.
- [ ] Derive `get_openai_function_schema` from `Model.model_json_schema()` so the advertised schema and
      the validator cannot drift (needed in Phase 4).

### 3.2 Final stage output

- [ ] Add `output_model: type[BaseModel] | None` to `StageSpec` (`llm/stages.py:46`).
- [ ] Define models in a new `hindsight/llm/output_models.py`:
      `Issue`, `IssueList`, `ContextBundle`, `CallPathContext`, `BoolVerdict`, `ValidatorVerdict`,
      `FileSummary`. Reuse field definitions from `core/schema/code_analysis_result_schema.py` so
      `CodeAnalysisResultValidator` and the new models agree (or make the validator delegate to them).
- [ ] In `IterativeRunner` (`llm/iterate.py:233-274`), validate with `output_model` and feed the
      `ValidationError` text back to the LLM on the existing retry path, replacing the generic
      "invalid JSON" nudge.
- [ ] Keep the tolerant wrappers (`results` / `issues` / `findings` keys, array-wrapped dict) as a
      pydantic `model_validator(mode="before")` on the list model, so the fallback logic lives in one
      place instead of per-stage helpers (`_extract_issue_array_with_named_keys`,
      `_extract_dict_with_key`).
- [ ] Per-item leniency: validate issues individually and drop invalid ones with a `warning` log and a
      counter in `token_tracker` / analytics, rather than failing the whole list.

### 3.3 Diff and data-flow parsers

- [ ] `pipeline_diff.py:1156-1191` — after 1.4 and 3.2, `_parse_context_bundle` / `_parse_issue_list`
      reduce to reading the validated value; invalid output is retried in `IterativeRunner` instead of
      returning `None` / `[]`.
- [ ] Data-flow: convert `contract_schema.validate_contract` (`internal_flows/contract_schema.py`) and
      each analyzer's `_validate_single_output_schema` to pydantic models. Log every dropped
      contract/finding with the reason (`contract_schema.py:146-149`, `logic_flow_checker.py:105-124`).
- [ ] `finding_deduper.py:23-27` — reject findings with an unparseable line instead of coercing to `0`.
- [ ] `logic_finding_verifier.py:130-135` — replace `except (TypeError, ValueError): pass` with a
      model-level validator and a warning.
- [ ] Unify the data-flow fenced-JSON parsing (`internal_flows/llm_conversation.py:24`, the three
      analyzer regexes) on `llm/json_extract.py` + the Phase 1.1 tool extractor.

### Tests

| Item | Test file | Cases |
|---|---|---|
| 3.1 | `hindsight/tests/llm/tools/test_tool_models.py` (new) | Parametrized over every `TOOL_DEFINITIONS` entry: model generated; required/optional/enum/default honored; aliases map to canonical names; wrong type rejected with a readable message; unknown keys ignored and logged. |
| 3.1 | `hindsight/tests/llm/tools/test_tool_models.py` | `get_openai_function_schema(name)` equals `Model.model_json_schema()`-derived schema (no drift). |
| 3.1 | `hindsight/tests/llm/test_tools.py` | Invalid args return the validation error to the LLM as the tool result. |
| 3.2 | `hindsight/tests/llm/test_output_models.py` (new) | Each model accepts the Phase 0 golden valid responses; tolerant wrappers (`results` / `issues` / `findings`, array-wrapped dict) normalize; per-item drop of an invalid issue keeps the rest and increments the counter. |
| 3.2 | `hindsight/tests/llm/test_iterative_runner.py` | Invalid output triggers a retry whose nudge contains the pydantic error; valid on retry → success; exhausts retries → stage failure surfaced. |
| 3.2 | `hindsight/tests/core/schema/` | `CodeAnalysisResultValidator` and `output_models.Issue` agree on a shared fixture set. |
| 3.3 | `hindsight/tests/orchestration/test_pipeline_diff.py` | Malformed Da/Db output is retried instead of returning `None` / `[]`. |
| 3.3 | `test_contract_schema.py`, `test_logic_flow_checker.py`, `test_logic_finding_verifier.py`, `test_finding_deduper.py` | Pydantic versions keep existing passing cases; dropped items logged with reason; bad line number rejected (not coerced to `0`); bad confidence warns. |
| 3.3 | `hindsight/tests/analyzers/data_flow/internal_flows/test_llm_conversation.py` (new) | Shared extractor handles the same fenced-JSON cases the old regex did, plus `}` in strings. |

**Acceptance:** Golden-output tests from Phase 0 show no regressions on valid responses; malformed
responses produce a retry with a pydantic error message; no pipeline parses the same payload twice.

---

## Phase 4 — Native Tool Calling (Feature-Flagged)

The gateway response shape is OpenAI-compatible (`choices[0].message`, see `client.py:284-309`), so
native calling means sending `tools=[...]` and reading `message.tool_calls`.

- [ ] **Verify gateway support first.** Confirm that the Apple GenAI gateway / Bedrock route and the
      Ollama provider (`plans/OLLAMA_LOCAL_PROVIDER_PLAN.md`) accept `tools` and return `tool_calls`.
      Record the result here before implementing.
- [ ] Add `LLMClientConfig.native_tools: bool` (default `False`) and a CLI/config switch.
- [ ] `llm/bedrock.py:build_payload` — when enabled, include `tools` built from the Phase 3.1 schemas,
      filtered to `stage.supported_tools`, and `tool_choice="auto"`.
- [ ] `AsyncLLMClient.send` — return a structured `LLMResponse(text, tool_calls, usage)` instead of
      only text. `_extract_text` stays for the text path.
- [ ] `llm/iterate.py` — when `tool_calls` are present, build `ToolCall`s from them (arguments are a JSON
      string; parse once, validate with the Phase 3.1 model) and append `role="tool"` messages with
      `tool_call_id`. Otherwise fall back to `extract_tool_requests`.
- [ ] Optionally define a terminal `submit_result` tool whose schema is the stage's `output_model`, so
      the final answer is also schema-constrained instead of text-extracted.
- [ ] Remove `shared/toolCallFormat.md` from system prompts when native mode is on.
- [ ] A/B run on a fixed repo set: compare issue counts, tool-call failure rate, iterations per
      function, and tokens per function between text and native modes before changing the default.

### Tests

| Item | Test file | Cases |
|---|---|---|
| Payload | `hindsight/tests/llm/test_bedrock_payload.py` (new) | `native_tools=False` → no `tools` key (payload byte-identical to today); `True` → `tools` filtered to `stage.supported_tools`, `tool_choice="auto"`. |
| Response | `hindsight/tests/llm/test_client.py` | `LLMResponse` parses `message.tool_calls` (OpenAI shape) and plain text; missing/malformed `tool_calls` falls back to text. |
| Loop | `hindsight/tests/llm/test_iterative_runner.py` | Native tool calls executed, `role="tool"` messages carry `tool_call_id`; invalid args rejected by Phase 3.1 model; text fallback still works when `tool_calls` absent; `submit_result` terminates the loop with a validated value. |
| Prompts | `hindsight/tests/core/prompts/test_prompt_builder.py` | `toolCallFormat.md` omitted only in native mode. |
| A/B | `hindsight/tests/integration/` (opt-in marker, not default CI) | Script that runs both modes on the fixed repo set and writes the comparison metrics. |

**Acceptance:** Native mode passes the full test suite and matches or beats text mode on the A/B
metrics; text mode remains as the fallback for providers without tool support.

---

## Phase 5 — Externalize Remaining Inline Prompts

Follow [PROMPT_STYLE_GUIDE.md](PROMPT_STYLE_GUIDE.md) and load through `core/prompts/prompt_files.py`.

| Location | Inline content | Target file |
|---|---|---|
| `analyzers/sink_analyzer.py:536` | `_SINK_CATEGORIES_DESCRIPTION` | `core/prompts/data_flow/sinkCategories.md` |
| `analyzers/sink_analyzer.py:693` | `_BATCH_SYSTEM_PROMPT` | `core/prompts/data_flow/sinkBatchSystem.md` |
| `analyzers/sink_analyzer.py:754` | `_SINGLE_SYSTEM_PROMPT_PREFIX` | `core/prompts/data_flow/sinkSingleSystem.md` |
| `analyzers/sink_analyzer.py:97,299` | f-string user prompts | `sinkBatchUser.md`, `sinkSingleUser.md` |
| `orchestration/pipeline_diff.py:933-1085` | Stage Da user message incl. "CRITICAL JSON OUTPUT REMINDER" | `core/prompts/diffContextUser.md` |
| `orchestration/pipeline_diff.py:898-909` | Stage Db user message | `core/prompts/diffAnalysisUser.md` |
| `llm/iterate.py:302-316` | Retry / nudge messages | `core/prompts/shared/iterationNudges.md` |
| `llm/stages.py` `_fallback_*` | Per-stage fallback text | Keep minimal fallbacks in `core/prompts/fallback_prompts.py` only |
| `issue_filter/response_challenger.py:586-614` | f-string fallback prompt | Move to `fallback_prompts.py` |

- [ ] Use named placeholders (`{function_name}`) filled via `str.format_map` with a strict mapping that
      raises on missing keys; keep code to assembling data, not instructions.
- [ ] Add a unit test that scans `hindsight/` for triple-quoted strings longer than ~400 characters
      containing "You are" / "Return ONLY" outside `fallback_prompts.py`, to prevent regressions.

### Tests

| Item | Test file | Cases |
|---|---|---|
| Snapshots | `hindsight/tests/core/prompts/test_prompt_snapshots.py` (new) | Before moving each prompt, capture the rendered output for fixed inputs (sink batch/single, Da/Db user messages, nudges, challenger fallback); after the move, assert byte-identical. |
| Loading | `hindsight/tests/core/prompts/test_prompt_files.py` | Every new `.md` file exists, loads via `prompt_files.py`, and resolves its `<!-- include -->` directives. |
| Placeholders | `hindsight/tests/core/prompts/test_prompt_files.py` | Strict `format_map` raises on a missing key; unused-placeholder check. |
| Guard | `hindsight/tests/core/prompts/test_no_inline_prompts.py` (new) | AST scan described above; fails with file:line on a new inline prompt. |

**Acceptance:** Rendered prompts are byte-identical before and after the move (snapshot test).

---

## Phase 6 — Data-Flow Knowledge Gaps

**Decision:** Do not build new FTS5 support for the data-flow analyzer — it already has it. Close the
gaps in how it is used.

`data_flow_analyzer.py:1322` opens the same per-repo `{artifacts}/{repo}/knowledge.db` as
`AnalysisSession._open_knowledge_store` (`orchestration/session.py`), and `KnowledgeToolset`
(`analyzers/data_flow/knowledge_toolset.py`) stores under the `"code"` subject, so function summaries are
already shared with the code analyzer.

| Stage | FTS5 tools | Prior-knowledge injection | Usage guidance in prompt |
|---|---|---|---|
| Internal flows (contracts, logic check, verification) | ✅ via `InternalFlowNavigationServer` | ❌ | ❌ |
| Flow vulnerability | ✅ `data_flow_analyzer.py:1042` | ❌ | ❌ |
| External input classification | ❌ | ❌ | ❌ |
| Sink classification | ❌ | ❌ | ❌ |
| CWE catalog (66 entries) / logic-bug catalog (10 categories) | YAML substring match | — | — |

### 6.1 Inject prior knowledge (high value)

- [ ] Flow vulnerability (`analyzers/flow_vulnerability_analyzer.py`): before each flow, call
      `format_prior_knowledge_for_functions` (`orchestration/prior_knowledge.py`) for every function on
      the path and add the block to the user prompt. Same pattern as the code, diff, and trace
      pipelines; no extra LLM turns.
- [ ] Logic check and finding verification (`internal_flows/logic_flow_checker.py`,
      `internal_flows/logic_finding_verifier.py`): inject knowledge for the functions in the work unit.
- [ ] Run the recall in `asyncio.to_thread` (see Phase 1.2). Respect the existing 12-entry cap.

### 6.2 Add knowledge-store guidance to prompts

- [ ] Add `<!-- include: shared/knowledgeStore.md -->` to `core/prompts/data_flow/flowVulnerabilitySystem.md`
      and the `core/prompts/internal_flows/*System.md` prompts. Every other pipeline includes it; data
      flow currently offers the tools without the "look up before reading" / "never store an issue" rules.
- [ ] Move `_TOOL_DESCRIPTIONS` out of `knowledge_toolset.py` into a prompt file (ties into Phase 5).

### 6.3 Preserve the shared DB on `--clean` (bug)

- [ ] `_clean_repo_artifacts` (`data_flow_analyzer.py:1149-1165`) runs `shutil.rmtree` on the whole repo
      artifacts directory, which deletes `knowledge.db` — wiping everything the code, diff, and trace
      analyzers learned for that repo. Preserve `knowledge.db` (and its `-wal` / `-shm` files) during
      clean, and add an explicit `--clean-knowledge` flag for a full reset.

### 6.4 Summaries for classification stages (medium value)

- [ ] External input and sink analyzers: inject stored function summaries (when present) into the batch
      user prompt. Do **not** add knowledge tools here — batch classification makes tool round trips
      expensive — and do not store classification verdicts as learnings (they have their own results
      cache and are verdicts, not code facts).

### 6.5 Deferred: catalogs in FTS5

- [ ] Not worth a persistent table at 66 + 10 entries. If keyword matching quality becomes a problem
      (no stemming, no BM25), load the YAML into an in-memory sqlite FTS5 table at startup and keep YAML
      as the source of truth.
- [ ] Separately, route CWE / logic-bug lookups through the shared `ToolRegistry` instead of each store's
      own `execute_tool()`, so they get Phase 3 argument validation and `to_thread` dispatch.

Out of scope but noted: the three ChromaDB stores (issue dedupe, radar dedupe, FP CSV) embed one item at a
time (`dedupers/issue_deduper/duplicate_detector.py:106,153-155`). Batch embeddings in a separate change.

### Tests

| Item | Test file | Cases |
|---|---|---|
| 6.1 | `hindsight/tests/analyzers/test_flow_vulnerability_analyzer.py` | Seeded `KnowledgeStore` (tmp path) with entries for path functions → captured user prompt contains the prior-knowledge block; empty store / `None` store → no block; 12-entry cap respected. |
| 6.1 | `test_logic_flow_checker.py`, `test_logic_finding_verifier.py` | Same injection checks for internal-flow work units. |
| 6.2 | `hindsight/tests/core/prompts/test_prompt_files.py` | Rendered data-flow / internal-flow system prompts contain the `knowledgeStore.md` text when the knowledge toolset is enabled. |
| 6.3 | `hindsight/tests/analyzers/data_flow/test_clean_artifacts.py` (new) | `--clean` deletes other artifacts but keeps `knowledge.db`, `-wal`, `-shm`; `--clean-knowledge` deletes them; protected-directory guard still raises. |
| 6.4 | `test_external_input_analyzer.py`, `test_sink_analyzer.py` | Stored summaries appear in the batch prompt; no knowledge tools offered; no `record_learning` calls. |
| 6.5 | `hindsight/tests/core/knowledge/test_cwe_catalog.py`, `hindsight/tests/analyzers/data_flow/internal_flows/test_logic_bug_catalog.py` | (Only if implemented) in-memory FTS5 matches plural/stemmed queries and ranks results; existing cases unchanged. |

**Acceptance:** Flow-vulnerability and logic-check prompts contain a prior-knowledge block when the store
has entries for path functions; a `--clean` data-flow run leaves `knowledge.db` intact; existing
`hindsight/tests/analyzers/data_flow/test_knowledge_toolset.py`,
`hindsight/tests/core/knowledge/test_cwe_catalog.py`, and
`hindsight/tests/analyzers/data_flow/internal_flows/test_logic_bug_catalog.py` pass.

---

## Phase 7 — Cleanup

- [ ] Remove or wire up dead trace modules: `issue_filter/trace_relevance_filter.py` (imported at
      `trace_analyzer.py:25`, never used), `issue_filter/trace_response_challenger.py`,
      `core/trace_util/trace_signature_cache.py`, `core/trace_util/stack_trace_source_enricher.py`.
- [ ] Delete `core/proj_util/project_summary_generator.py` (imports a nonexistent module; unused).
      `analyzers/llm_based_analyzer.py` is used only by `perf_analyzer.py` — leave it unless the perf
      analyzer is migrated too.
- [ ] Worker defaults: delete unused `DIFF_ANALYZER_DEFAULT_WORKERS` or use it in
      `orchestration/context.py:147`; align the `--max-analysis-workers` CLI default
      (`git_simple_diff_analyzer.py:1667`, currently `1`) with the config default.
- [ ] Deduplicate the 60-second retry blocks in `data_flow_analyzer.py:500-516` and `:711-727`.

### Tests

| Item | Test file | Cases |
|---|---|---|
| Dead modules | `hindsight/tests/analyzers/test_analyzer_imports.py` | All analyzer entry points still import after deletions; delete tests that only covered removed modules. |
| Worker defaults | `hindsight/tests/orchestration/test_context.py`, `hindsight/tests/diff_analyzers/test_cli_args.py` (new) | CLI default and config default resolve to the same worker count. |
| Retry helper | `hindsight/tests/analyzers/data_flow/test_retry_failed.py` (new) | Shared helper retries only failed items, waits once (patched sleep), and merges results. |

---

## Phase 8 — Exception Handling and Resource Cleanup

**Summary:** The async layer (`orchestration/`, `llm/`, `internal_flows/`) manages resources well —
`async with AnalysisSession.create(...)` in every analyzer, idempotent `aclose()`, `asynccontextmanager`
in `pipeline_security.py`, `AsyncExitStack` in `lazy_llm.py`, and `CancelledError` re-raised in
`orchestration/worker.py:104` and every pipeline. The older sync code (AST build, git/diff utilities,
dedupe, analyzer entry points) relies on manual cleanup that is skipped on error paths, and exception
handling is broad and drops tracebacks.

| Metric (274 non-test files) | Count |
|---|---|
| `except Exception` | 698 |
| …followed by `logger.error/warning` / of those with traceback | 347 / 26 (7%) |
| …followed by `logger.debug` only | 67 |
| `except …:` + `pass`/`continue` | 132 |
| Bare `except:` | 10 |
| `raise … from` | 6 |
| `contextlib` imports | 6 |
| Bare `open()` outside `with` | 0 |

### 8.1 Stop orphaning `caffeinate` (XS)

- [ ] `utils/sleep_util.py:36-49` — append `-w`, `str(os.getpid())` to the `caffeinate` args so it exits
      with the parent. Today it runs with no command or `-w`, so on SIGTERM / SIGKILL (no `finally`) the
      Mac is kept awake indefinitely.

### 8.2 Close dedupe stores (S)

- [ ] Use `with IssueDeduper(...) as deduper:` (already supported, `dedupers/issue_deduper/deduper.py:291`)
      at `analyzers/code_analyzer.py:1018`, `diff_analyzers/git_simple_diff_analyzer.py:1210`,
      `analyzers/trace_analyzer.py:750`, `analyzers/spindump_analyzer.py:922`. None close it today.
- [ ] Add `__enter__/__exit__` to `dedupers/common/vector_store.py:VectorStore` and use `with` for the radar
      dedupe store (`code_analyzer.py:1266-1320`, `trace_analyzer.py:906-960`), which is closed manually on
      two return paths but not when the radar network calls in between raise.

### 8.3 Harden the AST subprocess (S)

`core/lang_util/ast_process_manager.py:256-312`:

- [ ] The `readline()` loop blocks until the child closes stdout, so `process.wait(timeout=3600)` runs only
      after exit — **the timeout never fires** and a hung clang worker hangs the run. Enforce a deadline
      inside the loop (e.g. read on a daemon thread and `join(timeout)` / check `time.monotonic()`), or use
      `communicate(timeout=…)` and stream from the result.
- [ ] Use `with subprocess.Popen(...) as process:` so the pipe is closed, and kill the child in `finally`
      so `KeyboardInterrupt` (not caught by `except Exception`) does not orphan it.
- [ ] Replace the bare `except: pass` at `:300` and `:310` with `except OSError` and a warning.

### 8.4 Subprocess timeouts (S)

- [ ] Add `timeout=` (configurable, default e.g. 120 s for git, 600 s for Swift AST) to every
      `subprocess.run` lacking one: `diff_analyzers/base_diff_analyzer.py:145,161,169,188,213,237,288,379`,
      `diff_analyzers/git_simple_diff_analyzer.py:119,130`, `repo_util/repository_manager.py:63,110`,
      `utils/diff_enhancement_util.py:107`, `core/lang_util/swift_ast_util.py:126`,
      `core/lang_util/python_ast_util.py:46,502`, `core/lang_util/Environment.py:29`.
- [ ] Convert `subprocess.TimeoutExpired` / `CalledProcessError` into `GitOperationError` (8.6) with
      `raise … from exc`.

### 8.5 No `sys.exit()` outside `main()` (S)

- [ ] Replace `sys.exit(1)` in library methods with typed exceptions; map them to exit codes only in
      `main()`. Sites: `CodeAnalysisRunner.run` (`code_analyzer.py:1863,1868,1879,1884,1894,1897,2031,2110,2117`),
      `_run_generate_from_text_file` (`:2220-2235`), `TraceAnalysisRunner.run` (`trace_analyzer.py:1215,1222`),
      `DataFlowAnalyzer.run` (`data_flow_analyzer.py:1442,1448`).
- [ ] Rationale: `SystemExit` bypasses `except Exception` and would terminate a worker in the planned
      FastAPI service (`plans/FASTAPI_INTEGRATION_PLAN.md`, `AnalysisSession.events()`).

### 8.6 One exception hierarchy (M)

- [ ] `llm/errors.LLMError` (raised by the client) and `core/exceptions.LLMError` (a `HindsightError`)
      are unrelated classes with the same name; `core/exceptions.LLMConnectionError`,
      `LLMRateLimitError`, `LLMResponseError` are never raised. Make `llm.errors.LLMError` subclass
      `core.exceptions.HindsightError` and delete the duplicates from `core/exceptions.py`.
- [ ] Clarify the split between `core/errors.py` (error codes + `AnalysisResult`) and
      `core/exceptions.py` (exception classes); document it in the module docstrings.
- [ ] Add `ValidationError` subclasses here for Phase 3 (tool argument / stage output validation).

### 8.7 Keep tracebacks (M, mechanical)

- [ ] Where a handler is the final stop (logs and continues/returns a default), use
      `logger.exception(...)` or `exc_info=True`. Priority sites on the analysis path:
      `flow_vulnerability_analyzer.py:455-456`, `sink_analyzer.py:449-457`, `external_input_analyzer.py`
      worker handlers, `pipeline_security.py:85-87`, `orchestration/worker.py:107-110`, the issue-filter
      stages, and `prior_knowledge.py:58-60` (debug-only today).
- [ ] When translating exceptions, use `raise NewError(...) from exc`.
- [ ] Review the 132 `except …: pass/continue` sites; keep only those with a comment explaining why
      silence is correct, otherwise log at `warning`.
- [ ] Enable ruff `BLE001` (blind except), `E722` (bare except), `B904` (raise-without-from inside
      except), and `TRY400` (error instead of exception) in CI; existing intentional sites keep
      `# noqa: BLE001` with a reason.

### 8.8 Structured concurrency in data-flow workers (S)

- [ ] Replace `create_task` + `gather` in `flow_vulnerability_analyzer.py:507-511`,
      `sink_analyzer.py:484-489`, and `external_input_analyzer.py:492` with `asyncio.TaskGroup` (as
      `internal_flows/worker_pool.py` already does) so a worker that escapes its own handler cancels its
      siblings instead of leaving them running unsupervised.

### 8.9 Smaller items

- [ ] Narrow the 8 bare `except:` in `core/lang_util/cast_util.py` (`:1369,1404,2974,3597,4754,4812,4985,5000`)
      to the expected libclang exceptions; they currently swallow Ctrl-C during the longest stage.
- [ ] `git_simple_diff_analyzer.py:300-306` — unlink each temp file in its own guarded block, initialize
      `temp_output_path = None` before the `try`, or use `tempfile.TemporaryDirectory()` for both files.
- [ ] `KnowledgeStore`: add `__enter__/__exit__`; close the connection if schema setup in `__init__` raises.
- [ ] `accounting/analytics_metrics.py`: replace the seven `try/finally: conn.close()` blocks with one
      `@contextmanager _connect()` helper (behavior unchanged).
- [ ] `results_store/file_system_results_cache.py:44-60`: `_timeout_context` starts a `threading.Timer`
      per lookup but never interrupts the lookup — remove it or replace with a real deadline check.

### Tests

| Item | Test file | Cases |
|---|---|---|
| 8.1 | `hindsight/tests/utils/test_sleep_util.py` (new) | Args include `-w <os.getpid()>` (patch `subprocess.Popen`, assert argv); `stop()` terminates, then kills on `TimeoutExpired`; macOS-only integration case (`skipif` non-Darwin) spawns a child Python that starts prevention, kills it with SIGKILL, asserts `caffeinate` exits. |
| 8.2 | `hindsight/tests/dedupers/test_common_modules.py`, `test_issue_deduper.py` | `VectorStore` context manager closes on normal exit and on exception; analyzers' dedupe step closes the deduper when dedupe raises (patch `IssueDeduper.close`, assert called). |
| 8.3 | `hindsight/tests/core/lang_util/test_ast_process_manager.py` (new) | Fake worker script that sleeps forever → call returns `False` within a small configured timeout and the child is reaped (`process.poll() is not None`); `KeyboardInterrupt` raised mid-read → child killed and pipe closed; non-zero exit → `False` with output logged. |
| 8.4 | `hindsight/tests/diff_analyzers/test_base_diff_analyzer.py` (new), `hindsight/tests/utils/test_subprocess_timeouts.py` (new) | Every listed call passes `timeout=` (patch `subprocess.run`, assert kwarg); `TimeoutExpired` / `CalledProcessError` become `GitOperationError` with `__cause__` set. |
| 8.5 | `hindsight/tests/analyzers/test_entrypoint_errors.py` (new) | `run()` raises typed exceptions (no `SystemExit`) for bad config / missing files; `main()` maps each to the current exit code (`pytest.raises(SystemExit)` with `.code`). Plus an AST check that no `sys.exit` call exists outside functions named `main`. |
| 8.6 | `hindsight/tests/core/test_exceptions.py` (new) | `issubclass(llm.errors.LLMError, HindsightError)`; removed duplicates no longer importable from `core.exceptions`; `except HindsightError` catches client errors. |
| 8.7 | `hindsight/tests/analyzers/test_flow_vulnerability_analyzer.py`, `test_sink_analyzer.py`, `hindsight/tests/orchestration/test_core.py` | Forced failures produce log records with `exc_info` (`caplog.records[i].exc_info is not None`). CI runs `ruff check --select BLE001,E722,B904,TRY400`. |
| 8.8 | `test_flow_vulnerability_analyzer.py`, `test_sink_analyzer.py`, `test_external_input_analyzer.py` | A worker that raises outside its handler cancels siblings (sibling records `CancelledError`) and the error propagates as an `ExceptionGroup`. |
| 8.9 | `hindsight/tests/core/knowledge/test_knowledge_store.py`, `hindsight/tests/accounting/test_analytics_metrics.py` (new), `hindsight/tests/diff_analyzers/test_git_simple_diff_analyzer.py` (new), `hindsight/tests/results_store/` | `KnowledgeStore` context manager closes the connection; failed schema setup closes it too; analytics helper closes on exception; diff temp files removed even if expansion raises. |

**Acceptance:** `caffeinate` exits when the analyzer process is killed; a test with a hung fake AST
worker fails within the configured timeout and leaves no child process; a resource-warning run
(`python -W error::ResourceWarning`) of the integration tier passes; no `sys.exit` outside `main()`;
ruff rules from 8.7 pass in CI.

---

## Testing Strategy

| Layer | Tests |
|---|---|
| Unit | Tool extraction edge cases; pydantic tool/output models; prompt rendering snapshots; FTS5 query sanitization |
| Integration | Each pipeline against a recorded-response fake LLM (`httpx.MockTransport`), asserting client count, retries on invalid output, and no blocking callbacks |
| End-to-end | Existing `tests/analyzers/data_flow/internal_flows/test_end_to_end*.py` plus one small fixture repo per analyzer |
| A/B (Phase 4) | Fixed repo set, text vs native tool mode |
| Resource (Phase 8) | Hung fake AST worker and git command hit their timeouts; no orphaned child processes (`psutil` child check); `-W error::ResourceWarning` on the integration tier |

Run the event-loop checks with `PYTHONASYNCIODEBUG=1` in CI for the integration tier.

## Risks

| Risk | Mitigation |
|---|---|
| Stricter validation drops issues that were previously accepted | Per-item validation with logged drops and counters; compare golden outputs before enabling |
| Shared client becomes a bottleneck at higher concurrency | Size `httpx.Limits` from `max_workers`; monitor pool timeouts |
| Gateway does not support native `tools` | Phase 4 is flag-gated; text protocol remains the default |
| Moving filters to async changes ordering of log output / results | Results keyed by function; ordering not relied on downstream — verify in integration tests |
| Removing `sys.exit` from `run()` changes CLI exit codes | Map each new exception type to the current exit code in `main()`; add CLI exit-code tests |
| Subprocess timeouts abort legitimately slow runs on very large repos | Make timeouts configurable; log the command and elapsed time on timeout |

## Open Questions

1. Does the Apple GenAI gateway pass `tools` / `tool_calls` through for the configured models?
2. Should `--clean` ever delete `knowledge.db`, or only through the new `--clean-knowledge` flag (Phase 6.3)?
3. Should dead trace-specific filters be deleted, or re-enabled with `enable_llm_filtering=True` for traces?
