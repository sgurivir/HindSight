# Data flow analyzer: reproduction steps, filters, knowledge store, flow limit

## Goal

1. Give each issue in the data flow HTML reports (internal flows and CWE) a list of
   steps that reproduce it. Each step has a file name and a line range, when one applies.
2. Use `include_directories`, `exclude_directories` and `exclude_files` from the
   `--config` JSON in every step of the analysis.
3. Tell the LLM to use the FTS5 knowledge store (`lookup_knowledge`, `store_knowledge`)
   in the data flow LLM phases (same model as jeeves).
4. Add `--num-data-flows-to-analyze <int>`: the maximum number of new data flows the LLM
   analyzes in one run.

Backup before the change: `~/Hindsight_backups/repro_steps_2026-11-17_1029`.
Baseline tests: 1558 passed, 3 failed (`test_base_analyzer.py`, failing before this change).

## Decisions

- Knowledge is stored under the existing `code` subject in `<artifacts>/knowledge.db`
  (shared with code analysis).
- Reproduction steps and the flow limit apply to both modes (internal flows and Steps 4-7).
- Internal flows: a "data flow" is one Phase 7 work unit. CWE mode: one Step 7 candidate flow.
- Only flows with no cached result count against the limit. Cached results are still reported.

## Tasks

- [x] Reproduction steps: shared normalizer, prompts (logic check, verification, CWE), reports
- [x] Filters: fingerprint of the config filters, rebuild AST/call tree/candidate flows on change
- [x] Filters: filter Phase 4 contract functions; drop issues located in excluded files
- [x] Knowledge store: tools on the internal-flow navigation and CWE analyzers; prompt include
- [x] `--num-data-flows-to-analyze`: CLI, internal-flow units + contracts, CWE flows
- [x] Tests and docs (`docs/DATA_FLOW_ANALYZER.md`)

## Result

- Tests: 1591 passed, 3 failed (the same `test_base_analyzer.py` failures as the baseline).
- Report JS checked with `osascript -l JavaScript` (Node is not installed).
- Report regenerated from the real almanacapps artifacts (31 issues, no steps yet).
- Next real run: 34 of 265 cached logic-check units have findings without steps and are
  checked again; the AST is rebuilt once because no filters were recorded.
