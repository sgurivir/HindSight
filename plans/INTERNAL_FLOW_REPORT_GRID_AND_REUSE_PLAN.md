# Internal Flow Report Grid and Rerun Reuse — Progress

## Goal

1. The `--check-internal-flows` HTML report uses the same Apple-style CSS, tile grid and pagination as the code_analyzer / trace_analyzer / vulnerability reports.
2. A rerun of the same command reuses the LLM results of earlier runs and does not redo LLM work.
3. CLAUDE.md has guidelines for future HTML report generation.

## Decisions (confirmed by the user, 2026-11-17)

- Report layout: directory sidebar, stat tiles, filter pills (All / Confirmed / Needs review / one per category), 2-column tile grid, 20 tiles per page. Replaces the tabs of the old internal-flow report.
- Shared CSS and pagination JS move out of `vulnerability_report/template.html` into `hindsight/report/shared_assets/`, inlined at render time. code_analyzer / trace_analyzer generators (CSS in Python strings) are not changed.
- Cache formats do not change; existing caches stay valid.

## Root cause of "rerun redoes LLM work" (found 2026-11-17)

Replay of the almanacapps artifacts with a stub LLM: a rerun made 15 LLM calls, all for items not in the caches. The prompt logs of the 09:27 run show those items were contracts that the LLM answered, but `validate_contract` rejected:

- `state_reads[i].assumes_non_nil: null` (unknown) — schema required a strict boolean, while `can_be_nil` already allows `null`.
- `returns.sentinel_values: [0]` — schema required strings.

A rejected contract is not cached, so it is retried on every run. When a retry sometimes passes, the contract hash of every logic-check unit that includes the function changes, those units are checked again, and their new findings are verified again. One schema mismatch cascades into Phase 7 and 8 LLM work.

## Plan

- `contract_schema.py`: `assumes_non_nil` is tri-state (`true`/`false`/`null`); `sentinel_values` accept strings and numbers. Prompt `contractSystem.md` says so.
- Reuse visibility: contract and verification phases log how many items were cached vs. sent to the LLM.
- Lazy LLM: `InternalFlowPipeline` opens the LLM client only when a phase has uncached work.
- `hindsight/report/shared_assets/`: `report_base.css`, `report_grid.js`, `pagination_controls.html`, loader `assets.py`. Vulnerability template uses them.
- `hindsight/report/internal_flow_report/`: new template and generator using the shared assets and the grid.
- CLAUDE.md "HTML Reports" section rewritten.
- Tests for each item.

## Tasks

- [x] Contract schema: tri-state `assumes_non_nil`, numeric sentinel values (+ prompt, tests)
- [x] Cache-hit logging for contracts and verification
- [x] Lazy LLM client opening (+ test: fully cached rerun makes no LLM connection)
- [x] Shared report assets; vulnerability template uses them
- [x] Internal-flow report: grid + pagination + sidebar + filters (+ tests)
- [x] CLAUDE.md HTML guidelines
- [x] Full test run, replay check against almanacapps artifacts copy

## Notes

- `~/Desktop/log.txt` cannot be read (macOS privacy protection).
- Shared JS file is `report_grid.js` (grid, sidebar, pagination and helpers together), plus `pagination_controls.html` and `assets.py` (`apply_shared_assets`, `script_safe_json`).
- `normalize_contract` still defaults a missing `assumes_non_nil` to `False` (unchanged; not needed for the fix).
- The 24 contract answers rejected in the almanacapps prompt logs all pass the fixed schema.
- Verified the real almanacapps report in JavaScriptCore with a DOM stub: 31 issues → page 1 has 20 tiles, page 2 has 11.
- Full suite: 1558 passed, 3 failed (pre-existing, need `LIBCLANG_PATH`).
