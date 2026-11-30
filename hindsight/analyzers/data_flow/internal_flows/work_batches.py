"""
Batches of Phase 7 work units for `--check-data-flows`.

The pipeline plans all units once, then runs Phases 4, 6, 7 and 8 one batch at
a time and writes the issues found so far after each batch, so a run stopped
early still leaves a report's worth of issues. These helpers decide what a
batch contains and which of its units this run checks.
"""

from typing import List, Optional, Set, Tuple

from .work_units import WorkUnit


def split_into_batches(units: List[WorkUnit], batch_size: int) -> List[List[WorkUnit]]:
    """`units` in order, in consecutive batches of at most `batch_size` (at least 1)."""
    size = max(1, batch_size)
    return [units[start:start + size] for start in range(0, len(units), size)]


def select_units_to_check(
    batch: List[WorkUnit], analyzed_keys: Set[str], max_new_units: Optional[int]
) -> Tuple[List[WorkUnit], List[WorkUnit]]:
    """
    Split `batch` into the units this run checks and the units it leaves for a
    later run.

    Units checked in an earlier run (`analyzed_keys`) are always kept, because
    their cached results are reused. Of the others, the first `max_new_units`
    are kept (None means no limit). Both lists keep the order of `batch`.
    """
    to_check: List[WorkUnit] = []
    left_for_later: List[WorkUnit] = []
    new_count = 0
    for unit in batch:
        if unit.key in analyzed_keys:
            to_check.append(unit)
        elif max_new_units is None or new_count < max_new_units:
            to_check.append(unit)
            new_count += 1
        else:
            left_for_later.append(unit)
    return to_check, left_for_later


def contract_functions_for(units: List[WorkUnit], allowed_functions: List[str]) -> List[str]:
    """
    The functions of `units` that may get a contract, in the order of
    `allowed_functions` (the functions selected for contracts that pass the
    directory/file filters).
    """
    needed = {function for unit in units for function in unit.functions}
    return [function for function in allowed_functions if function in needed]
