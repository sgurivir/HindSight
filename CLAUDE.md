# CLAUDE.md

Guidance for Claude Code when working in the Hindsight repository.

## Project Overview

Hindsight is an LLM-powered static analysis tool that finds bugs and performance issues in Swift, Objective-C and other codebases. It analyzes code, diffs, hotspot traces, spindumps and data flows. See `README.md` for usage.

| Directory | Purpose |
| --- | --- |
| `hindsight/analyzers/` | CLI entry points, one per analysis kind (`code_analyzer`, `trace_analyzer`, `spindump_analyzer`, `perf_analyzer`, `data_flow_analyzer`, ...) |
| `hindsight/diff_analyzers/` | Diff analysis entry points (`git_simple_diff_analyzer`) |
| `hindsight/orchestration/` | Async pipelines per analysis kind (`pipeline_code.py`, `pipeline_diff.py`, `pipeline_trace.py`, `pipeline_perf.py`, `pipeline_spindump.py`, `pipeline_security.py`), sessions, workers, prior knowledge |
| `hindsight/llm/` | The async LLM client, conversation loop (`iterate.py`), stages, rate limiting, JSON extraction; `tools/` holds the tools the LLM calls |
| `hindsight/core/prompts/` | All prompt text (`*.md`, `outputSchema.json`), `prompt_builder.py` (assembles prompts), `fallback_prompts.py` |
| `hindsight/core/` | Language ASTs (`lang_util/`), call trees, trace and spindump parsing, knowledge store, constants |
| `hindsight/issue_filter/`, `hindsight/dedupers/` | LLM and non-LLM filters, challengers and dedupers of reported issues |
| `hindsight/report/`, `hindsight/results_store/` | Report generation and result persistence |
| `hindsight/example_configs/` | Example analysis configs |
| `hindsight/tests/` | pytest tests, mirroring the package layout |
| `dev/` | Developer scripts (config generation, hotspot download, inspection tools) |
| `docs/`, `hindsight/docs/` | Design and pipeline documentation |
| `plans/` | Progress files with task checklists for longer tasks (see Workflow) |

## Engineering Principles

These are the user's requirements and take priority over default behavior.

1. **Modularity is a key requirement.** Each type and file should have one clear responsibility. Prefer small, focused components with explicit interfaces over large multipurpose ones.
2. **One-way dependency flow.** Dependencies should flow in one direction as much as possible. Avoid cycles between modules, folders, or types; lower-level components should not know about higher-level ones (use protocols, interfaces, or callbacks to invert a dependency instead).
3. **Human readability is very important.** Write code for the human reader first: clear names, straightforward control flow, and comments where the intent is non-obvious.
4. **Never read binary code to understand existing behavior.** Do not disassemble, dump, or inspect compiled binaries, build products, or object files. Understand behavior from source code, documentation, and tests only.
5. **Simpler designs are preferred.** Choose the simplest solution that meets the requirement. Avoid speculative abstraction, extra configuration, and premature generalization.
6. **No backward compatibility unless explicitly asked.** Do not add migration shims, deprecated aliases, legacy code paths, or compatibility layers by default. If a change would break backward compatibility (e.g., persisted data formats, schemas, config keys, APIs), **ask the user first** before proceeding.
   - Do not add backward compatibility code unless explicitly asked to.
   - Do not add comments or references to deleted code or to backward compatibility (e.g., "removed X", "formerly Y", "kept for compatibility").
7. **File-level modularity is preferred; keep file sizes small.** More, smaller files are better than fewer, larger ones. When a file accumulates multiple responsibilities, split it.
8. **Directory-level modularity is strongly recommended and preferred.** Group related files into a directory (a subpackage) that forms one cohesive module with a clear purpose, rather than leaving them flat in a parent directory. When a directory collects several distinct concerns, or a group of its files is only used together, move that group into its own subdirectory. Keep dependencies between directories one-way, the same as between files.
9. **Keep file sizes under 1500 lines** whenever possible. If an edit would push a file past this limit, split it into focused files instead.
10. **Prompts live in their own files, not in Python code.** System prompts, user-content templates and challenger/filter prompts belong in Markdown files in `hindsight/core/prompts/`, loaded at runtime (`prompt_builder.py`). Do not embed multi-sentence prompt text as Python string literals, f-strings or concatenations. Python may fill in placeholders in a loaded template, but the wording stays in the file. Short, schema-bound metadata (one-line tool descriptions) may stay inline. When you change a prompt that has a fallback in `fallback_prompts.py`, keep the two consistent.
11. **Never write output artifacts inside the git checkout.** Scripts, tests, tools and ad-hoc commands must not create output files (downloads, logs, reports, caches, scratch data) anywhere in the repository tree, not even in git-ignored paths. Unit tests write to pytest's `tmp_path`.

## LLM Pipelines

The LLM orchestration layer (`hindsight/llm/`, `hindsight/orchestration/`) is async.

1. **Async all the way down.** LLM calls, tools and I/O in the orchestration layer are `async def`. Use async libraries (`httpx.AsyncClient`, `asyncio.create_subprocess_exec`). Never block the event loop: no `time.sleep`, no sync HTTP, no long CPU work inline. Wrap unavoidable blocking calls (SQLite, AST parsing, sync-only libraries) in `asyncio.to_thread`. Only the analyzer CLI entry points call `asyncio.run()`.
2. **Interface-agnostic core.** Pipeline code takes typed inputs and returns typed results. It never parses `argv`, prints to stdout/stderr, reads stdin, or calls `sys.exit`; that belongs to the CLI entry points.
3. **Support concurrency.** Pipelines must be safe to run concurrently in one process. Use structured concurrency (`asyncio.TaskGroup`) and bound fan-out with configured limits and the rate limiter. No unbounded `asyncio.gather` over input-sized lists, and no fire-and-forget tasks without an owner that awaits or cancels them.
4. **No process-global mutable state.** Per-run state lives in objects passed explicitly. Do not add module-level mutable singletons or caches, `os.chdir`, runtime `os.environ` changes, or global logging/console configuration outside the CLI entry points.
5. **Cancellation and timeouts are first-class.** Every long-running operation must stop cleanly when canceled: let `asyncio.CancelledError` propagate (never swallow it in a broad `except`), release resources in `finally` / `async with`, and leave artifacts in a resumable state (atomic writes). Use `asyncio.timeout` for deadlines.

## Workflow

1. **Restate the prompt in ASD-STE100 before you change code.** Before any code change, rewrite the user's prompt in ASD-STE100 Simplified Technical English (short sentences, one instruction per sentence, active voice, imperative verbs, approved words with one meaning each) and show it to the user. Then ask the user to confirm that the rewritten prompt is correct, and do not make code changes until they confirm. If the user corrects it, show the corrected version and ask again.
2. **Plan before you change anything.** Before editing code, read the relevant source, tests and docs, then write a short plan: which files change, what each change is, how the change keeps the dependency direction, and how it will be tested. For anything beyond a trivial edit, share the plan with the user before starting.
3. **Track longer tasks in a progress file in `plans/`.** When a task has several steps or may span more than one session, create `plans/<SHORT_TASK_NAME>.md` before starting. It should contain the goal, the plan, and a Markdown checklist (`- [ ]` / `- [x]`) of concrete tasks. Tick items off as each one is finished, and record decisions, open questions and deviations from the plan as you go. When you resume work, read this file first; it is the source of truth for what is done and what remains.
4. **Use sub-agents for large tasks.** Split large tasks (wide codebase searches, multi-module changes, independent pieces of work, reviews) into focused pieces and hand them to sub-agents, running independent ones in parallel. Give each sub-agent a self-contained brief: the goal, the relevant files, the constraints in this file, and what it should report back. Check what they return before building on it, and keep the progress file in `plans/` up to date with their results.
5. **Check for a git repository before any git operation.** Before you run any git command (status, diff, log, commit, branch, etc.), confirm that the working directory is inside a git repository (e.g., `git rev-parse --is-inside-work-tree`). If it is not, do not run git commands; tell the user instead.
6. **Keep all analyzers working.** When you make a change, make sure that all analyzers continue to work: `code_analyzer`, `git_simple_diff_analyzer`, `trace_analyzer` and `data_flow_analyzer`.

## Building and Testing

Python 3.14.6 (pinned in `.python-version`) in a project `.venv`. There is no build step.

```sh
./setup_venv.sh                                   # create/update .venv from requirements.txt (--recreate to start clean)
.venv/bin/python -m pytest hindsight/tests        # run all tests
.venv/bin/python -m pytest hindsight/tests/llm/test_iterative_runner.py -k name   # one file / one test
.venv/bin/python -m hindsight.analyzers.code_analyzer --config <config.json> --repo <repo>   # run an analyzer (see README.md for the others)
```

## HTML Reports

Every HTML report or page Hindsight generates follows these preferences:

1. **One look for all reports: reuse `hindsight/report/shared_assets/`.** It holds the Apple-style stylesheet of the code_analyzer / trace_analyzer reports (`report_base.css`), the grid, sidebar and pagination JavaScript (`report_grid.js`) and the pagination markup (`pagination_controls.html`). A template includes them with the `__SHARED_CSS__`, `__SHARED_JS__` and `__PAGINATION_CONTROLS__` placeholders, filled by `apply_shared_assets()`. Do not copy this CSS or JS into a template. Keep only report-specific styles and tile rendering in the template, and move anything that more than one report needs into `shared_assets/`. `vulnerability_report/` and `internal_flow_report/` are the reference templates.
2. **Lists of issues use the issue grid layout.** A fixed directory sidebar (`calculate_stats` + `generate_sidebar_items` from `report_generator.py`), a header with repository, date and Copy All, stat cards (`.stats-grid`), filter pills (`.filter-btn`) whose counts follow the selected directory, and a 2-column grid of issue tiles (`.issues-container` with `.issue` cards: `__head`, `__meta` with a `.kv` list, `__body` with `.callout` sections), 20 tiles per page. Call `initReportGrid({items, fileOf, matches, renderTile, onDirectoryChange})`; filter pills call `showFirstPage()`. Use tabs only for content that is not a list of issues.
3. **Templates are files, not Python strings.** Markup, CSS and JS go in a `template.html` beside a small `generator.py` that turns results into entries and fills `__UPPER_CASE__` placeholders. Apply the shared assets first and the data JSON last, so data text is never read as a placeholder. Embed data with `script_safe_json()`.
4. **Escape all data.** Code, file paths and LLM output are untrusted: escape every field with `escapeHtml()` in JS, or `html.escape()` (attribute values too) in Python.
5. **One self-contained HTML file.** Embed all CSS, JavaScript, images (inline SVG or `data:` URIs) and data in the single `.html` file, so it opens offline, can be attached or emailed, and needs nothing beside it.
6. **Vendor third-party JS and CSS; never link to it.** Do not use CDN `<script src>`/`<link href>` or other external URLs. Download the library once into a `third_party/<name>/` directory (pinned version, with a `README.md` giving the source URL, version and checksums) and inline it into the report at render time.
7. **Minimalistic and simple, with no verbose text.** Show only what the reader needs: short labels, headings and values. Leave out explanatory paragraphs, intros, instructions and repeated descriptions.
8. **Test every report.** Check that all placeholders are filled, counts and filters are present, and untrusted text cannot break out of the `<script>` element or an attribute.

## Code Style

- Match the naming, comment density, and idioms of surrounding code.
- Keep changes limited to what was requested.
- Use US English (`en_US`) everywhere: code, identifiers, comments, docs, prompts and report text (e.g. "color", "behavior", "analyze", "canceled").
