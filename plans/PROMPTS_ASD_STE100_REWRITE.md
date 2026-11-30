# Prompts ASD-STE100 Rewrite

**Status:** In progress
**Started:** 2026-11-08

## Goal

Rewrite the LLM prompts in `hindsight/core/prompts/` in ASD-STE100 Simplified Technical English. Remove duplicated prompt text. Move prompt text out of Python files into `.md` files (CLAUDE.md rule 10).

## Constraints

- Do not change JSON keys, category and severity values, placeholders (`{json_content}`, `{output_schema}`, `{context_section}`, `{issue_details_json}`, `{file_path}`, `{line_number}`, `{relative_path}`), tool names, tool-call JSON format, or the `// Code to ANALYZE` marker that `prompt_builder.py` searches for.
- `directoryAnalysis.md` and `fileSummaryPrompt.md`: their loaders skip the first (title) line. Keep a title on line 1.
- The repository is not under git. Backup of the original files: `~/.hindsight-backup/2026-11-08/` (`prompts/` and `py/`).
- Baseline tests: `LIBCLANG_PATH=<Xcode toolchain>/usr/lib/libclang.dylib .venv/bin/python -m pytest hindsight/tests` → 1362 passed, 10 skipped.
- Tests check that prompts load and are put together. Tests cannot show model quality. Run analyzers on a reference repo before and after to compare findings.

## Decisions

- 8 prompt files that no code loads are deleted (user decision): `analysisTools.md`, `analyzeSpecificFunction.md`, `analyzeTrace.md`, `behaviorChangeChallenger.md`, `diffAnalysisPrompt.md`, `doubleCheck.md`, `functionDiffAnalysisPrompt.md`, `systemPromptTrace.md`. Copies are in the backup.
- `generateEnhancedFileSummary.md` is in use: `project_summary_generator.py:677` builds its file name at runtime. Kept.
- `build_complete_prompt` had no callers outside tests. Deleted with the methods only it used (`build_system_prompt`, `build_user_prompt`, `build_json_output_guidance`, `_build_summary_context`, `_apply_code_context_pruning`, `_extract_file_path_from_json`), their test classes, `FALLBACK_CODE_ANALYSIS_SYSTEM`, unused file-name constants, and 6 prompts: `systemPrompt.md`, `genericIssueCategory.md`, `analyzeEntireFile.md`, `analyzeSpecificFunctionSimple.md`, `jsonOutputGuidance.md`, `detailedAnalysisProcess.md` (user decision).
- `memory` (code analysis) and `memoryManagement` (spindump) stay different. They are two pipelines; `pipeline_spindump.py` maps `memory` → `memoryManagement`.
- Shared blocks live in `hindsight/core/prompts/shared/`. A prompt includes one with the line `<!-- include: shared/<name>.md -->`. One loader, `prompt_files.read_prompt_file`, expands includes for every caller.
- STE rules and glossary: `docs/PROMPT_STYLE_GUIDE.md` (a maintainer document; not sent to the model). "issue" = a reported problem (matches the JSON key). "function" includes methods. US spelling ("analyze").
- The perf pipeline may suggest caches ("missing caches" is a perf issue type). `shared/cachingBan.md` goes only in code, trace, and spindump prompts.
- `getFileContent` is a registered alias of `getFileContentByLines`. Prompts name only `getFileContentByLines`.

## Tasks

### A. Backup and defect fix
- [x] Back up prompts and Python files outside the repo
- [x] Record baseline tests
- [x] Fix the missing tool names in `detailedAnalysisProcess.md` (file later deleted as dead code)
- [x] Delete the 8 unused prompt files
- [x] Delete the dead `build_complete_prompt` chain and its 6 prompts

### B. Shared blocks and one loader
- [x] Add `prompt_files.py` (`read_prompt_file`, include expansion) and tests
- [x] Point every prompt loader at `read_prompt_file`
- [x] Write `docs/PROMPT_STYLE_GUIDE.md` and the shared blocks (repository boundary, knowledge store, tool-call format, output language, memory safety, caching ban)
- [ ] Replace the duplicated blocks with include lines (done per family in C)
- [x] Run tests

### C. STE rewrite (one family at a time; run tests after each)
- [ ] Code analysis: `analysisProcess.md`, `contextCollectionProcess.md`, `outputRequirements.md`, `outputSchema.json` descriptions
- [ ] Diff: `diffAnalysisProcess.md`, `diffContextCollectionProcess.md`
- [ ] Call tree: `callTreeAnalysisProcess.md`, `callTreeContextCollectionProcess.md`, `diffCallTreeAnalysisProcess.md`
- [ ] Trace: `traceAnalysisProcess.md`, `traceContextCollectionProcess.md`, `traceSolutionValidator.md`, `traceRelevanceFilterPrompt.md`, `traceResponseChallenger.md`
- [ ] Spindump: `spindumpAnalysisProcess.md`, `spindumpContextCollectionProcess.md`, `spindumpSolutionValidator.md`
- [ ] Perf: `perfAnalysisProcess.md`, `perfContextCollectionProcess.md`
- [ ] Filters: `responseChallenger.md`, `responseChallengerUserPrompt.md`, `responseChallengerUserPromptNoContent.md`, `trivialIssueFilterPrompt.md`
- [ ] Summaries and other: `fileSummaryPrompt.md`, `fileSummaryUserPrompt.md`, `directoryAnalysis.md`, `systemPromptFileNameExtraction.md`, `generateEnhancedFileSummary.md`
- [ ] `fallback_prompts.py`: match the rewritten wording

### D. Inline prompts → `.md`
- [ ] `analyzers/sink_analyzer.py` (two near-duplicate constants)
- [ ] `analyzers/external_input_analyzer.py`
- [ ] `analyzers/flow_vulnerability_analyzer.py`
- [ ] `llm/iterate.py` (final-iteration and limit-warning messages)
- [ ] `llm/stages.py` (inline prompt text)
- [ ] Inline fallbacks → `fallback_prompts.py`: `pipeline_perf.py`, `project_summary_generator.py`, `file_name_extractor_from_trace.py`
- [ ] Run tests; update this file to Complete

## Log

- 2026-11-08: Plan confirmed by user. Backup made. Baseline 1362 passed, 10 skipped.
- 2026-11-08: A, B done. Six files edited in B were not in the first backup; their pre-edit text was rebuilt into the backup by reversing the exact edits.
- 2026-11-08: `test_pipeline_code.py::test_per_function_failure_isolated` is flaky on the original code too (3 of 8 runs fail): two functions run concurrently and pop one shared response queue. Not caused by this work.
- 2026-11-08: The fake LLM in `test_pipeline_code.py` and `test_pipeline_code_knowledge.py` routes by words in the system prompt ("context", "diff", "trace", "perf", "call tree", "call-tree", "context collection"). A rewrite of `contextCollectionProcess.md`, `analysisProcess.md`, `callTreeAnalysisProcess.md`, or `callTreeContextCollectionProcess.md` must keep the same set of these words present and absent.
