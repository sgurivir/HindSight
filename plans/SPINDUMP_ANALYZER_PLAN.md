# Spindump Analyzer Implementation Plan

**Status:** 📋 PLANNED — not started
**Scope:** New `spindump_analyzer` modeled on `trace_analyzer`, consuming macOS/iOS spindump text files
**Out of scope:** Changes to `trace_analyzer` behavior, AST generation internals, the HTML report template, dedupers
**Created:** 2026-07-27

---

## Goal

Add an analyzer that reads a spindump text file (e.g. `/Users/sgurivireddy/bugs/spindumps/spindump.4.txt`),
selects the processes named in a JSON config's `processes` list, and sends each of their thread
callstacks to the LLM to look for speed/performance improvement opportunities.

It mirrors `trace_analyzer` end to end: JSON config → async multi-stage LLM pipeline with tools →
knowledge store read/write → publisher/subscriber results → directory-organized HTML report.

Finding nothing on a given callstack is an expected, non-error outcome.

---

## Locked decisions

| Decision | Choice | Rationale |
|---|---|---|
| LLM work unit | **One per thread** (whole frame tree, sample counts preserved) | Matches how an engineer reads a spindump; the LLM sees where samples branch and picks the hot subtree itself. ~1951 threads across the sample file, ~7.8 frames each — trees stay small. |
| Repo binding | **`--repo` required**, same as `trace_analyzer` | Needed for the file index, LLM code-search tools, per-repo knowledge store, and the directory-organized report. |
| Code navigation | **LLM tools only — no AST generation** | Per request. The LLM greps/reads the repo via existing tools and uses the knowledge store; the expensive AST call-graph build is skipped entirely. |
| Frame → repo file | **Deterministic resolver over the file index, no LLM call** | Measured: spindump frames contain **0 filenames**, so `trace_analyzer`'s LLM-based `FileNameExtractorFromTrace` returns `[]` on this input. See section 4. |
| Knowledge subject | **New `'spindump'` subject** | Keeps system-frame/daemon-idle learnings out of repo trace analysis; lets one be wiped without the other. |
| Default workers | **2** (`--max-analysis-workers`, default `2`) | Per request. |
| Async model | `asyncio` + `bounded_gather`, same as `TracePipeline` | Consistent with the rest of the orchestration layer. |
| Idle threads | **Filtered by default** (`skip_idle_threads: true`) | Confirmed. Most of the 1951 threads are parked in `mach_msg_overwrite`; sending them is wasted spend. See "Idle-thread filtering". |

---

## What the input actually looks like

Verified by parsing the sample file (`/tmp/probe_spindump.py`, 0 unmatched lines):

```
Process:          abm-helper [208]
UUID:             1D1106B1-...
Path:             /System/Library/PrivateFrameworks/ABMHelper.framework/Support/abm-helper
Identifier:       com.apple.AccessibilityUIServer      <- present on app-like processes only
Architecture:     arm64e
Num samples:      500 (1-500)
CPU Time:         0.012s (19.3M cycles, 22.2M instructions, 0.87c/i, 1.60GHz avg)
Num threads:      6

  Thread 0xcb3    DispatchQueue "com.apple.main-thread"(1)    500 samples (1-500)    priority 31 (base 31)    cpu time <0.001s (...)    last ran 0.319s ago
  500  start + 6616 (dyld + 21944) [0x19e4df5b8]
    500  ??? (abm-helper + 4604) [0x1022511fc]
      500  CFRunLoopRun + 64 (CoreFoundation + 908320) [0x19e730c20]
        498  __CFRunLoopRun + 596 (CoreFoundation + 238500) [0x19e68d3a4]
           *498  ipc_mqueue_receive_continue + 0 (mach.development.t8150 + 244896) [0x...]
        2    __CFRUNLOOP_IS_SERVICING_THE_MAIN_DISPATCH_QUEUE__ + 16 (CoreFoundation + 300812) [0x...]
          2    abm::HelperServerInternal::isBusy() + 208 (ABMHelper + 7612) [0x...]

  Binary Images:
           0x102250000 -        0x10225bfff  abm-helper (1583)  <UUID>  /System/.../abm-helper
```

Measured facts the parser depends on:

- **Indent is exactly 2 spaces per tree depth** — 0 odd-parity frames out of 15243.
- A leading `*` marks a kernel frame and **occupies one of the two indent columns**, so depth
  must be computed as `(len(whitespace) + (1 if kernel else 0) - 2) // 2`.
- Frame line grammar: `<count>  <symbol> + <offset> (<binary> + <offset>) [<address>]`, with
  variants: `???` for unsymbolicated (1055 occurrences), trailing `(runnable)` (43),
  `(blocked ...)` (28), `<truncated>` (1).
- Sibling frames under one parent are the branch points; the count on a frame is how many of the
  500 samples were in it.
- `Binary Images:` terminates the frame region for a process.
- Process headers may carry a suffix: `Process:  AlchemistInferenceProvider [3090] (suspended)`.

---

## Design overview

```
                        repo ──> FileContentProvider (name -> paths index; NO AST)
                                              │
spindump.txt ──> SpindumpParser ──> Process[] ──select by config.processes──> Thread[]
                                                                                  │
                                                              idle_filter (drops ~41%)
                                                                                  │
                                            frame_file_resolver ──uses index──> resolved repo files
                                                                                  │  (drops threads
                                                                                  │   with no overlap)
                                                                    SpindumpPromptBuilder
                                                                                  │
                                                                            SpindumpWork[]
                                                                                  │
                                               SpindumpPipeline (Stage Sa → Sb → Sc, 2 workers)
                                               tools: readFile / grep / list_files / checkFileSize
                                                      + lookup_knowledge / store_knowledge
                                                                                  │
                                                  publish_callback ──> Publisher ──> FS subscriber
                                                                                  │
                                                                     dedupe → organize → HTML report
```

Stage split intentionally mirrors `pipeline_trace.py`:

| Stage | Prompt | Output |
|---|---|---|
| **Sa** — context collection | `spindumpContextCollectionProcess.md` | JSON bundle with a `call_path` key |
| **Sb** — performance analysis | `spindumpAnalysisProcess.md` | JSON array of issue dicts |
| **Sc** — solution validation | `spindumpSolutionValidator.md` | `{valid, low_confidence, reason}` per issue |

Sc keeps the trace pipeline's conservative posture: any validator error keeps the issue annotated
`validation.low_confidence = true` rather than dropping it.

---

## Files to create

### 1. `hindsight/core/spindump_util/__init__.py`
### 2. `hindsight/core/spindump_util/spindump_parser.py`
Pure, dependency-free text parser. No LLM, no I/O beyond reading the file.

```python
@dataclass(frozen=True)
class SpindumpFrame:
    symbol: str            # "CFRunLoopRun", or "???" when unsymbolicated
    binary: str            # "CoreFoundation"
    samples: int
    depth: int
    is_kernel: bool        # leading '*'
    raw: str               # original line, kept for the prompt + report
    children: Tuple["SpindumpFrame", ...]

@dataclass(frozen=True)
class SpindumpThread:
    tid: str               # "0xcb3"
    name: Optional[str]    # Thread name "..." if present
    dispatch_queue: Optional[str]
    samples: int
    priority: Optional[int]
    cpu_time_seconds: Optional[float]
    last_ran_seconds_ago: Optional[float]
    root_frames: Tuple[SpindumpFrame, ...]

@dataclass(frozen=True)
class SpindumpProcess:
    name: str; pid: int
    identifier: Optional[str]; path: Optional[str]
    suspended: bool
    num_samples: Optional[int]
    cpu_time_seconds: Optional[float]
    threads: Tuple[SpindumpThread, ...]
    binary_images: Mapping[str, str]   # binary name -> on-disk path

@dataclass(frozen=True)
class SpindumpReport:
    header: Mapping[str, str]          # Date/Time, OS Version, Duration, Steps, ...
    processes: Tuple[SpindumpProcess, ...]
```

Public API:

- `parse_spindump(path) -> SpindumpReport`
- `SpindumpReport.select_processes(names: Sequence[str]) -> List[SpindumpProcess]` —
  case-insensitive match against process **name**, **identifier**, or **basename of path**.
  Unmatched config names are logged at WARNING with the closest available names, so a typo in the
  config surfaces immediately instead of silently analyzing nothing.

Depth reconstruction uses an explicit stack keyed on computed depth; the parser is tolerant —
any line it cannot classify inside a frame region is logged at DEBUG and skipped rather than
raising, so a spindump variant from another OS build degrades instead of crashing.

### 3. `hindsight/core/spindump_util/idle_filter.py`

`filter_idle_threads(process, *, skip_idle, min_samples) -> Tuple[List[SpindumpThread], IdleFilterStats]`.

Pure function over parsed data — no config object, no I/O — so it is directly testable against the
real spindump. Holds the three frozensets (`PARKED_LEAF_SYMBOLS`, `EVENT_WAIT_FRAMES`) and the
branch-enumeration helper. See "Idle-thread filtering" for the derived rule and its measurements.

### 4. `hindsight/core/spindump_util/frame_file_resolver.py`

**The key difference from `trace_analyzer`, and the reason its `FileNameExtractorFromTrace` cannot
be reused as-is.**

#### How trace_analyzer narrows frames to repo files

Three steps, in `FileNameExtractorFromTrace.get_all_file_paths`
([file_name_extractor_from_trace.py:275](hindsight/core/trace_util/file_name_extractor_from_trace.py#L275)):

1. **LLM extraction** — one `one_shot_text_sync` call with
   `systemPromptFileNameExtraction.md`, which pulls *literal filename tokens* out of the trace text
   (`main.cpp`, `helper.h`) and returns them as a JSON array.
2. **Index lookup** — `FileContentProvider.all_candidates_for(name)` against the
   name→absolute-paths map built by one `rglob` walk of the repo.
3. **Repo-relative filter** — candidates are made relative to `repo_path`; anything outside is
   kept as absolute. Names absent from the index simply vanish.

Step 2 *is* the narrowing: hotspot traces name hundreds of files, and only those present in the
index survive. The survivors are passed to Stage Ta as "Known File Paths"
([pipeline_trace.py:644](hindsight/orchestration/pipeline_trace.py#L644)).

#### Why that breaks on spindumps — measured

| Measurement over `spindump.4.txt` | Result |
|---|---|
| Frame lines containing a source-filename token (`.c/.cpp/.m/.mm/.swift/.h/...`) | **0 of 23846 (0.00%)** |
| Binary-image paths rooted in `/usr/lib` or `/System/Library` | 2337 of ~2466 |

**A spindump contains no filenames at all.** Frames carry `symbol + offset (Binary + offset)
[address]` and nothing else. Run `FileNameExtractorFromTrace` unchanged and step 1 returns `[]`
for every thread, so step 2 has nothing to look up and every thread reaches the LLM with zero
known files. The extractor is not wrong — its input simply has no filenames in it.

#### What is recoverable — measured

Symbols still carry type names, which the file index can resolve:

| Measurement | Result |
|---|---|
| Symbolicated frames | 20218 |
| …in non-system binaries | 4921 (**24%**) |
| …yielding a class/namespace name | 2762 (**56%** of non-system) |
| Distinct class names | 627 |

The 24% figure confirms the premise: **roughly three of every four frames can never map to the
repo** and must not be sent to the LLM as if they could.

#### The resolver

Deterministic, **no LLM call** — a filename-shaped guess is a lookup, not a judgement:

1. **Drop system frames.** Skip binaries matching `SYSTEM_BINARY_PREFIXES` (`libsystem_*`,
   `libdispatch`, `libobjc`, `dyld`, `CoreFoundation`, `Foundation`, `libxpc`, `IOKit`,
   `mach.development.*`, …) and all kernel (`*`) frames. Removes ~76% of frames up front.
2. **Extract identifiers** from each surviving symbol:
   - Objective-C `-[AXEventProcessor _runHIDEventReceiveThread]` → `AXEventProcessor`
   - C++ `abm::HelperServerInternal::isBusy()` → `HelperServerInternal` (and the `abm` namespace)
   - Swift mangled `$s…` → demangle via `swift demangle` when on PATH, else skip
   - Plain C `SASampleStoreAppend` → the whole symbol, as a grep seed only
3. **Reject noise identifiers** — a stop-list (`std`, `swift`, `CA`, `AG`, `AGX`, …). The census
   shows `CA` alone accounts for 708 frames; without this, the top lookups are all garbage.
4. **Index lookup** — for each identifier try `<Name>.{m,mm,cpp,cc,swift,c,h,hpp}` via
   `FileContentProvider.all_candidates_for`, exactly as trace_analyzer's step 2. Hits become
   repo-relative paths.
5. **Return `FrameResolution`** per thread: `resolved_files`, `unresolved_identifiers` (grep seeds
   for the LLM), and `system_frame_count`.

`resolved_files` feeds the Sa prompt's "Known File Paths" block, mirroring
`_build_stage_ta_user_prompt`. `unresolved_identifiers` feeds a separate "Symbols with no file
match — grep for these" block.

#### Threads with zero resolved files

Expected and common — most processes in a system-wide spindump are not the repo under analysis.
Policy, config-controlled by `require_repo_files` (default `true`): **skip the thread before any
LLM call** when it resolves no files *and* has no non-system identifiers. Logged per process as
`skipped N threads with no repo-file overlap`. Set `false` to send them anyway (useful when the
repo builds into a differently-named binary). This is a pure cost control on top of the idle
filter — the two are independent and compose.

### 5. `hindsight/core/spindump_util/spindump_prompt_builder.py`

`SpindumpPromptBuilder`, the analogue of `TraceAnalysisPromptBuilder` — but much smaller,
because there is no hotspot-JSON schema to normalize.

- `build_thread_prompt(process, thread) -> str` — renders the process header facts
  (name, pid, path, CPU time, total samples) followed by the indented frame tree with sample
  counts, preserving branch structure.
- `thread_signature(process, thread) -> str` — one-frame-per-line canonical text used as the
  `AnalyzedRecordsRegistry` cache key and as the report's `Callstack` field. Excludes volatile
  fields (addresses, `last ran Ns ago`) so re-running against a fresh spindump of the same
  workload hits the cache.
- `extract_symbol_hints(thread) -> Tuple[str, ...]` — de-duplicated non-`???`, non-system symbol
  names, handed to the LLM as grep seeds.
- `thread_display_data(process, thread) -> dict` — structured payload attached to each issue as
  `original_callstack`, which is what `enhanced_report_generator.extract_callstack_data` already
  consumes to build the report's callstack overlay.

Symbol hints filter out frames from known-system binaries (`libsystem_*`, `CoreFoundation`,
`libdispatch`, `dyld`, `mach.development.*`) via a module-level `SYSTEM_BINARY_PREFIXES` tuple,
so the LLM's grep seeds point at product code.

### 6. `hindsight/orchestration/pipeline_spindump.py`

Close structural copy of `pipeline_trace.py`. `SpindumpWork` replaces `TraceWork`:

```python
@dataclass(frozen=True)
class SpindumpWork:
    process_name: str
    pid: int
    thread_id: str
    thread_label: str            # thread name or dispatch queue, for progress display
    prompt_content: str
    callstack_data: Optional[Dict[str, Any]]
    symbol_hints: Tuple[str, ...]
    signature_text: str          # cache key
    spindump_id: str             # "spindump_abm-helper_0xcb3"
```

`SpindumpPipeline` exposes `analyze_threads(work) -> SpindumpRunSummary` and takes the same
injected `publish_callback` / `cache_check_callback` / `token_callback` as `TracePipeline`.
Prior knowledge is hydrated into the Sa and Sb system prompts via
`format_prior_knowledge_for_functions(store, subject="spindump", functions=...)`, fed from the
frame symbols.

Events reuse the existing types with `pipeline="spindump"`; `function_name` carries `spindump_id`.

### 6. Prompts in `hindsight/core/prompts/`

- `spindumpContextCollectionProcess.md` — adapted from `traceContextCollectionProcess.md`.
  Key edits: input is a **sample-count frame tree, not a linear path**; teach the model to follow
  the heavy branch; explain that `???` frames are unsymbolicated and should be resolved by
  grepping the binary's source; state that frames in system binaries are usually not actionable;
  bind the knowledge-store workflow to `subject='spindump'`.
- `spindumpAnalysisProcess.md` — adapted from `traceAnalysisProcess.md`. Emphasizes spindump-native
  signals: main-thread blocking (`_dispatch_group_wait_slow`, `ulock_wait`, `sem_wait`),
  synchronous IPC/XPC on a UI path, priority inversion (frame priority vs. base priority),
  busy polling, redundant wake-ups, work that belongs off the main thread. **Explicitly states
  that returning `[]` is the correct answer for an idle or blameless thread** — most threads in a
  spindump are parked in `mach_msg_overwrite`, and the model must not invent findings.
- `spindumpSolutionValidator.md` — adapted from `traceSolutionValidator.md`, plus a rule that a
  finding must be rejected when its only evidence is a system-framework frame with no product code
  in the stack.

### 7. `hindsight/analyzers/spindump_analyzer.py`

`SpindumpAnalyzer(BaseAnalyzer)` + `SpindumpAnalysisRunner(UnifiedIssueFilterMixin,
ReportGeneratorMixin, AnalysisRunner)`.

**No AST generation.** The analyzer never calls `_ensure_ast_files_exist` /
`_generate_ast_call_graph` / `_process_ast_call_graph`. Code navigation is done entirely by the
LLM through the existing tools (`readFile`, `getFileContentByLines`, `checkFileSize`, `list_files`,
`runTerminalCmd` grep, `getSummaryOfFile`) plus `lookup_knowledge` / `store_knowledge`. This drops
the single most expensive setup step in `trace_analyzer` and removes the `AstPreparationMixin`
extraction from this plan's scope (see "Files to modify").

What replaces AST is the **repo file index** (`FileContentProvider.from_repo`) — a
name→absolute-paths map built by one `rglob` walk. It is what makes frame→repo-file narrowing
possible and is required, per section 5.

`run(...)` sequence:

1. Load config (`load_config_tolerant`), stash `max_analysis_workers` (CLI-authoritative, default 2).
2. Configure `OutputDirectoryProvider` with `repo_path` + `out_dir`.
3. Directory structure index + enhanced directory analysis.
4. `AnalyzedRecordsRegistry(f"spindump_analysis_{repo_basename}")` under
   `{artifacts}/spindump_analysis/analyzed_records`.
5. Build the repo file index (`create_file_content_provider`). **No AST step.**
6. Parse spindump → select processes → idle-filter → per-thread frame→repo-file narrowing
   (section 5) → build `SpindumpWork` items.
7. Run the async pipeline.
8. Report generation.

Steps dropped relative to `TraceAnalysisRunner.run`: **AST files preparation** and
**summary generation / project summarization**. (`_run_summary_generation` is a no-op that only
logs — [analysis_runner.py:330](hindsight/analyzers/analysis_runner.py#L330) — and
`=== PROJECT SUMMARIZATION ===` at
[trace_analyzer.py:1186](hindsight/analyzers/trace_analyzer.py#L1186) is a banner with no body.
Neither is worth carrying forward.)

CLI:

```
python3 -m hindsight.analyzers.spindump_analyzer \
  --config  hindsight/example_configs/spindump_analysis/example.json \
  --repo    ~/src/my-project \
  --spindump /Users/sgurivireddy/bugs/spindumps/spindump.4.txt \
  --out-dir ~/llm_artifacts \
  --max-analysis-workers 2
```

Flags: `--config/-c` (req), `--repo/-r` (req), `--spindump/-s` (req unless
`--generate-report-from-existing-issues`), `--out-dir/-o` (default `~/llm_artifacts`),
`--num-threads-to-analyze/-n` (default 50, `0` = all), `--processes` (space-separated override
of the config list), `--max-analysis-workers` (default 2),
`--no-skip-idle-threads` (opt out of idle filtering, which is on by default),
`--generate-report-from-existing-issues`, `--issue-dedupe KEYWORD`.

### 8. `hindsight/example_configs/spindump_analysis/example.json`

```json
{
  "project_name": "ABMHelper",
  "description": "Baseband manager helper daemon",

  "api_end_point": "https://floodgate.g.apple.com/api/openai/v1/chat/completions",
  "model": "anthropic.claude-opus-4-7",
  "llm_provider_type": "aws_bedrock",
  "credentials": "",

  "processes": ["abm-helper", "com.apple.AccessibilityUIServer", "runningboardd"],

  "skip_idle_threads": true,
  "min_thread_samples": 1,
  "require_repo_files": true,
  "max_analysis_workers": 2,

  "exclude_directories": [".git", "Tests", "Test", "External", "Plugins", "ci_scripts"]
}
```

`processes` is the parameter requested. `skip_idle_threads`, `min_thread_samples`, and
`require_repo_files` are cheap non-LLM pre-filters (see "Idle-thread filtering" and section 4).
All three are spelled out here only to document their defaults — omitting any of them gives the
same behavior. There is no `astCallGraphDir` / AST key: this analyzer does not build one.

### 9. `hindsight/results_store/spindump_analysys_results_local_fs_subscriber.py`

Results land in `{out_dir}/{repo}/results/spindump_analysis/`. The trace publisher's shape
(`add_trace_result(repo_name, trace_id, callstack, result)`) already fits, so
`TraceAnalysisResultsPublisher` is reused as-is; only the on-disk subscriber differs.

`TraceAnalysysResultsLocalFSSubscriber` hardcodes `"trace_analysis"` in `initialize_repo`
([trace_analysys_results_local_fs_subscriber.py:40](hindsight/results_store/trace_analysys_results_local_fs_subscriber.py#L40)).
Change: promote that literal to a class attribute `ANALYSIS_SUBDIR = "trace_analysis"` and have
`SpindumpAnalysysResultsLocalFSSubscriber` subclass it with `ANALYSIS_SUBDIR = "spindump_analysis"`,
overriding `_generate_filename` to key on `spindump_id`. Existing trace behavior is unchanged.

---

## Files to modify

| File | Change |
|---|---|
| `hindsight/core/knowledge/knowledge_store.py` | `VALID_SUBJECTS` → add `"spindump"`; update the module docstring's subject list |
| `hindsight/llm/stages.py` | Add `stage_sa_spindump_context`, `stage_sb_spindump_analysis`, `stage_sc_spindump_validator`. Sa/Sb/Sc reuse the existing `_extract_dict_with_key("call_path", ...)`, `_extract_issue_array_with_named_keys(...)`, and `_extract_validator_verdict` helpers — only the stage `name` and fallback text differ |
| `hindsight/llm/__init__.py` | Export the 3 new stage factories |
| `hindsight/orchestration/__init__.py` | Export `SpindumpPipeline`, `SpindumpRunSummary`, `SpindumpWork` |
| `hindsight/analyzers/analysis_runner_mixins.py` | **No change.** The earlier draft extracted an `AstPreparationMixin`; with AST generation dropped, the new runner needs none of those helpers, so `trace_analyzer` is left untouched |
| `hindsight/analyzers/__init__.py` | Export `SpindumpAnalyzer`, `SpindumpAnalysisRunner` |
| `hindsight/results_store/trace_analysys_results_local_fs_subscriber.py` | Promote the `"trace_analysis"` literal to `ANALYSIS_SUBDIR` class attr (behavior-neutral) |
| `README.md` | Add a "Run spindump analysis" usage block |

---

## Idle-thread filtering

**Confirmed: on by default.** Most threads in a spindump are parked waiting for their next event.
Sending all 1951 to the LLM is mostly wasted spend. The filter is a cheap non-LLM pre-pass applied
**before** work items are built.

The rule was derived by measuring the real file, not assumed. Two candidate discriminators were
prototyped and compared:

| Rule | Dropped | Verdict |
|---|---|---|
| Leaf is a parked kernel symbol **and** stack has no non-system frame | 456 / 1951 (23%) | **Rejected** — too weak, and wrong for the right reason (below) |
| **Every root→leaf branch** ends in a parked kernel symbol **and** passes through an event-wait frame | 792 / 1951 (41%) | **Adopted** |

Why the first rule was rejected: it keeps a thread if *any* frame is non-system, but an idle
runloop in a product daemon still has product frames near the root (`main`, the daemon's own
`start`). It was retaining ~370 threads that are plainly parked. The event-wait test is the sharper
signal — a thread blocked in `__CFRunLoopServiceMachPort` or `__workq_kernreturn` is by definition
waiting for work, regardless of what called it.

### The rule

Drop a thread when **every** root→leaf branch satisfies all three:

1. The leaf frame symbol is a known parked-kernel wait —
   `ipc_mqueue_receive_continue`, `thread_suspended`, `_sleep_continue`, `psynch_cvcontinue`,
   `semaphore_wait_continue`, `workq_unpark_continue`, `machine_idle`, `idle_thread`,
   `thread_block_reason`, `machine_switch_context`, `thread_preempted`,
   `IOWorkLoop::threadMain()`. (Derived from the top-25 leaf-symbol census of the sample file.)
2. The branch passes through an **event-wait** frame —
   `__CFRunLoopServiceMachPort`, `__CFRunLoopRun`, `kevent`/`kevent_id`/`kevent_qos`,
   `_dispatch_event_loop_drain`, `__workq_kernreturn`, `start_wqthread`, `_pthread_wqthread`.
3. The leaf is **not** marked `(runnable)` — that marker means the thread was on-CPU at sample
   time, so it is never idle. This guard alone rescues 18 threads that rules 1-2 would have dropped.

"Every branch" is what makes this safe. A thread with one parked branch and one active branch is
kept, because the active branch is where a finding would live.

### Validation against known cases

The `abm-helper` main thread is the load-bearing test. It has two branches — 498 samples parked in
`ipc_mqueue_receive_continue`, and **2 samples in `abm::HelperServerInternal::isBusy()` →
`_dispatch_group_wait_slow` → `ulock_wait`**. That second branch is a real main-thread-blocking
finding, and `ulock_wait_continue` is deliberately **absent** from the parked-leaf list for exactly
this reason: a thread blocked on a lock or dispatch group is *stuck*, not idle. The rule correctly
returns KEEP. Its sibling thread (`ABM.Trace.RunLoop`, single parked branch) correctly returns DROP.

### Config

Skipping idle threads is the **default behavior**, including when the key is absent entirely.
Resolution order, highest priority first:

1. `--no-skip-idle-threads` CLI flag → analyze every thread.
2. `"skip_idle_threads": false` in the JSON config → analyze every thread.
3. **Key absent, or `true` → skip idle threads.** This is the path a config that never mentions
   the setting takes, so the example config's explicit `"skip_idle_threads": true` is documentation
   of the default, not what activates it. Implementation must read
   `config.get("skip_idle_threads", True)` — never `config.get("skip_idle_threads")`, which would
   silently flip the default to off for configs omitting the key.

- `min_thread_samples` (default `1`) — independent sample-count floor.

Both log a per-process count of what they dropped, so reduced coverage is never silent. Tests
assert the `abm-helper`-shaped case (mixed parked + blocked-on-product-code branches) is retained,
that a single-branch parked thread is dropped, and that **a config with no `skip_idle_threads` key
still filters**.

---

## Knowledge repository

Uses the existing unified `KnowledgeStore` at `{artifacts}/knowledge.db` — no new schema, no new
tables. The only change is admitting `'spindump'` to `VALID_SUBJECTS`.

The LLM gets the same two tools it already has in trace analysis, bound to the new subject at
registration time via `AnalysisSession.create(..., knowledge_subject="spindump")`:

- `lookup_knowledge(query, kind?, max_results?)` — FTS5 across summary/details/entity_key/
  function_name/file_path
- `store_knowledge(entity_key, summary, details?, behavior?, kind?, confidence?, tags?, ...)`

Value compounds the way it does for traces: hundreds of threads across a spindump repeatedly cross
the same frames. Once Sa characterizes `abm::HelperServerInternal::isBusy`, every later thread
through that frame reads the stored summary instead of re-grepping and re-reading source.
Prompts instruct the model to store **general technical knowledge only** (function contracts,
module roles, threading/lifecycle invariants) — never findings, which belong in analysis output.

Additionally the analyzer **seeds** the store once per run, before the pipeline starts, with a
`kind="invariant"` entry per selected process recording its path, bundle identifier, and the
binary-images map. That gives Stage Sa binary→disk-path resolution for free instead of making it
grep for every framework.

---

## Report

Reuses `generate_html_report_with_callstacks` + `calculate_stats` +
`organize_issues_complete`, exactly as `TraceAnalysisRunner._generate_report` does.

Each issue carries the keys the existing report already understands: `file_path`,
`function_name`, `line_number`, `severity`, `issue`, `description`, `suggestion`, `category`,
`issueType`, plus `Callstack` (the thread signature text) and `original_callstack` (the structured
thread payload) so the callstack overlay works with no template change.

Spindump-specific fields added to each issue for report context: `process_name`, `pid`,
`thread_id`, `thread_label`, `sample_count`.

Output: `{out_dir}/{repo}/reports/spindump_analysis_{project}_{timestamp}.html`, plus
`{results}/spindump_analysis/spindump_analysis_organized_issues.txt`.

Issue dedupe (`IssueDeduper`, `analyzer_type="spindump_analysis"`) and the optional radar
dedupe (`--issue-dedupe`) both carry over unchanged.

---

## Tests

| File | Coverage |
|---|---|
| `hindsight/tests/core/spindump_util/test_spindump_parser.py` | Frame-tree depth reconstruction incl. kernel `*` frames; `???` / `(runnable)` / `(blocked)` / `<truncated>` variants; process header with `(suspended)`; `Binary Images:` terminates frames; multi-process file; `select_processes` matches by name / identifier / path basename, case-insensitively; unknown config name warns and yields nothing |
| `hindsight/tests/core/spindump_util/test_spindump_prompt_builder.py` | Tree rendering preserves branch structure and sample counts; `thread_signature` is stable across volatile fields (addresses, `last ran`); `extract_symbol_hints` excludes system binaries |
| `hindsight/tests/orchestration/test_pipeline_spindump.py` | Modeled on `test_pipeline_trace.py`: Sa→Sb→Sc happy path; cache callback short-circuits all stages; Sc rejection; Sc `low_confidence` annotation; Sc failure keeps the issue; per-thread failure isolation; publish called once per success; token callback fires; empty work list; issue annotation stamps `spindump_id` + `Callstack` |
| `hindsight/tests/analyzers/test_spindump_analyzer.py` | Config `processes` filtering selects the right work items; `--processes` CLI overrides the config; registry pre-check skips already-analyzed threads |
| `hindsight/tests/core/spindump_util/test_idle_filter.py` | Single-branch parked thread → dropped; `abm-helper`-shaped thread (parked branch + branch blocked in product code via `ulock_wait`) → kept; `(runnable)` leaf → kept; **config omitting `skip_idle_threads` still filters** (guards the `.get(..., True)` default); `skip_idle_threads: false` and `--no-skip-idle-threads` each disable it; drop counts are logged per process |
| `hindsight/tests/core/spindump_util/test_frame_file_resolver.py` | System frames and kernel frames dropped; Obj-C `-[Class sel]`, C++ `ns::Class::method`, and plain-C symbols each yield the right identifiers; stop-list rejects `CA`/`std`/`swift` and retains `HelperServerInternal`/`SASampleStore`; index hit produces a repo-relative path; index miss lands in `unresolved_identifiers`; a thread with no overlap is skipped under `require_repo_files: true` and kept under `false`; **a real spindump thread yields `[]` from `FileNameExtractorFromTrace`-style filename scraping** (regression guard for the 0-filenames finding) |
| `hindsight/tests/core/knowledge/` (existing) | Extend for the `'spindump'` subject: isolation from `'trace'`, and `delete_subject('spindump')` |

A small fixture spindump (2 processes, 4 threads, one idle / one blocked / one branching /
one unsymbolicated) is checked in rather than depending on the 147k-line real file.

---

## Implementation order

1. **Parser + tests** — `spindump_parser.py`. Self-contained and the highest-risk piece; validate
   against the real 147k-line file before anything else.
2. **Idle filter + tests** — `idle_filter.py` alongside the parser; assert the measured 41% drop
   rate and the `abm-helper` retention case against the real file.
3. **Frame→file resolver + tests** — `frame_file_resolver.py`. Second-highest risk: the identifier
   extraction and stop-list are what decide whether the LLM gets real files. Validate the measured
   24% non-system / 56% class-name rates against the real file.
4. **Prompt builder + tests** — `spindump_prompt_builder.py`.
5. **Knowledge subject** — one-line `VALID_SUBJECTS` change + subject-isolation test.
6. **Stages** — 3 factories in `stages.py` + exports.
7. **Pipeline + tests** — `pipeline_spindump.py` + exports.
8. **Prompts** — the 3 `.md` files.
9. **Subscriber** — `ANALYSIS_SUBDIR` refactor + spindump subclass.
10. **Analyzer + CLI + example config + tests**.
11. **End-to-end run** against `spindump.4.txt` with a 2-3 process config and
    `--num-threads-to-analyze 5`; verify the HTML report renders callstack overlays.
12. **README** usage block.

Steps 1-4 and 5-8 are independent and can be built in either order; step 10 depends on all prior.

---

## Risks

| Risk | Mitigation |
|---|---|
| Spindump format varies across OS versions / `-timeline` mode | Parser is tolerant — unclassifiable lines log at DEBUG and are skipped. The plan targets the "Heavy format" header this file declares; a `-i -timeline` file would need a follow-up. Parser asserts the `Heavy format` banner and warns loudly if absent |
| Frame symbols don't map to repo files | **The common case — measured at ~76% of frames.** Handled structurally: the resolver drops system frames, unresolved identifiers become explicit grep seeds, `require_repo_files` skips threads with no overlap before any LLM call, and the Sb prompt instructs the model to return `[]` rather than speculate |
| Resolver's identifier stop-list is too narrow or too broad | The list is seeded from a measured census (`CA` alone spans 708 frames). Tests assert both directions: noise identifiers rejected, real ones (`HelperServerInternal`, `SASampleStore`) retained. Tune against the real file, not by intuition |
| No AST means the LLM must find code by grep alone | Accepted per request. Mitigated by the file index (exact name→path lookups, no guessing), resolved paths pre-supplied in the Sa prompt, and the knowledge store making repeat frames cheap after the first thread |
| High LLM spend on 1951 mostly-idle threads | `processes` config narrows to a handful of processes; `skip_idle_threads` drops a measured 41% of threads; `--num-threads-to-analyze` caps the run |
| False positives on system-framework frames | Sb prompt explicitly de-prioritizes system frames; Sc rejects findings whose only evidence is a system frame with no product code in the stack |
| `AstPreparationMixin` extraction regresses `trace_analyzer` | **Removed from scope** — AST generation is dropped, so `analysis_runner_mixins.py` and `trace_analyzer.py` are not touched at all |
