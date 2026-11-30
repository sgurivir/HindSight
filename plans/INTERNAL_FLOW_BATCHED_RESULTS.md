# Internal Flows: Batched Results

## Goal

Make `--check-internal-flows` produce issues while it runs, so a run on a large
repository can be stopped at any time and
`--generate-report-from-existing-issues --check-internal-flows` writes a report
from the issues found so far.

Before this change, Phase 4 (contracts) ran for every selected function, then
Phase 7 for every unit, then Phase 8; `internal_flow_issues.json` was written
only at the end. A stopped run left no reportable issues.

## Plan

Plan the work units once (their order and keys do not depend on contracts),
split them into batches of `batch_size`, and for each batch:

1. Phase 4: contracts for the functions of the batch's units (cached ones reused).
2. Phase 6: pre-checks with all contracts so far; attach contracts and hints to the batch's units.
3. Phase 7: logic checks for the batch (`--num-data-flows-to-analyze` budget carried across batches).
4. Phase 8: verify the batch's findings, then partition all verified findings so far
   (cached, no LLM) and write `internal_flow_issues.json` and the filtered findings.
5. Write `logic_check_skipped_units.json` = budget-skipped units + units not reached yet.

Phase 9 (HTML report) runs at the end, as before.

## Decisions

- Batch size: `INTERNAL_FLOW_BATCH_SIZE = 20`, config key `internal_flow_batch_size`.
- Contract scope: a batch summarizes only its units' functions (no secondary callers/callees),
  like `--num-data-flows-to-analyze` already did. Confirmed by the user.
- Pre-check hints for pair/hop units can lack contract-based hints when a writer's contract
  is in a later batch. Hints are not part of the cache key. Confirmed by the user.
- Cache keys are unchanged, so earlier contract and logic-check caches are reused.
- Security Steps 4-7 are not changed.
- Backup of the tree before the change: `~/Hindsight_backups/internal_flow_batches_2026-11-17/`.

## Tasks

- [x] `work_units.py`: `with_context()` and `units_to_dicts()`
- [x] `work_batches.py` (new): batch split, units to check per batch, contract functions per batch
- [x] `logic_flow_checker.py`: expose the keys of units checked by the last `check_all()`
- [x] `core/constants.py`: `INTERNAL_FLOW_BATCH_SIZE`
- [x] `pipeline.py`: batch loop; issues written after every batch
- [x] Tests: `test_work_batches.py`, `with_context`, end-to-end stop after batch 1 + regenerate, rerun reuse
- [x] Docs: `pipeline.py` docstring, `docs/DATA_FLOW_ANALYZER.md`
- [x] Full test suite run: no new failures (4 failures existed before the change; see below)

## Deviations and results

- `logic_flow_checker.py` gained `checked_unit_keys` (keys sent to the LLM by the last
  `check_all()`), so the `--num-data-flows-to-analyze` budget carries across batches.
- The report notice for skipped units now reads "were not checked (over the work-unit budget,
  or not reached by a stopped run)", because `logic_check_skipped_units.json` also lists units
  not reached yet.
- Full suite: 1612 passed, 4 failed. The 4 failures also fail on the pre-change backup
  (`test_base_analyzer.py` x3; `test_pipeline_code.py::test_per_function_failure_isolated` is flaky).
- Checked on a /tmp copy of the Puzzle8 artifacts with a fake LLM: batch 1 reused all 31 contracts
  and 20 logic checks and wrote 8 issues; batch 2 reused 19 of 20 units and stopped at the first
  uncached one.
