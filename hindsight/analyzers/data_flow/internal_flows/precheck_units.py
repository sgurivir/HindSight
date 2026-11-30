"""
Phase 6 check: `units_mismatch`.

Two writers of the same data item disagree about its units, scale, or format:
different literal scale factors in their snippets (`* 1000`, `/ 1000`, `1000.0`,
`timeIntervalSince1970` alone vs `timeIntervalSince1970 * 1000`), one writer scaling
while another stores the value unscaled, or different `units`/`format` in their
Phase 4 contracts. A writer that stores a plain literal (`x = 0`, `x = nil`) is a
reset and takes no side.
"""

import re
from typing import Any, Dict, List, Optional, Set

from .models import ACCESS_MUTATE, ACCESS_WRITE
from .precheck_common import evidence, filtered_items, make_candidate

CHECK_NAME = "units_mismatch"
_WRITE_KINDS = (ACCESS_WRITE, ACCESS_MUTATE)

# A snippet that multiplies by 1000 turns seconds into milliseconds; one that divides
# by 1000, or reads `timeIntervalSince1970` with no scaling, keeps seconds.
_MULTIPLIES_BY_1000 = re.compile(r"[*]\s*1000(?:\.0+)?\b")
_DIVIDES_BY_1000 = re.compile(r"/\s*1000(?:\.0+)?\b")
_TIME_INTERVAL_SINCE_1970 = re.compile(r"timeIntervalSince1970")
# `x = 0;`, `self.x = 0.0`, `_x = nil;`: a reset, not a value with units.
_LITERAL_ASSIGNMENT = re.compile(r"=\s*(?:-?\d+(?:\.\d+)?|nil|NULL|@0)\s*;?\s*$")
_UNSCALED = "unscaled"


def check_units_mismatch(
    graph, contracts: Dict[str, Any], item_ids: Optional[Set[str]] = None
) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    for item_id, item in filtered_items(graph, item_ids):
        writers = sorted(set(item.writers) | set(item.mutators))
        if len(writers) < 2:
            continue

        scale_tags = {w: _scale_tag(graph, item_id, w) for w in writers}
        distinct_tags = {tag for tag in scale_tags.values() if tag is not None}
        # Only a mix that includes a scaled writer is suspicious; all-unscaled writers agree.
        if len(distinct_tags) > 1 and distinct_tags != {_UNSCALED}:
            candidates.append(_mismatch_candidate(graph, item_id, writers, scale_tags, "scale factor"))
            continue

        units = {w: _contract_field(contracts, w, item_id, "units") for w in writers}
        distinct_units = {u for u in units.values() if u}
        if len(distinct_units) > 1:
            candidates.append(_mismatch_candidate(graph, item_id, writers, units, "declared units"))
            continue

        formats = {w: _contract_field(contracts, w, item_id, "format") for w in writers}
        distinct_formats = {f for f in formats.values() if f}
        if len(distinct_formats) > 1:
            candidates.append(_mismatch_candidate(graph, item_id, writers, formats, "declared format"))
    return candidates


def _mismatch_candidate(
    graph, item_id: str, writers: List[str], labels: Dict[str, Optional[str]], what: str
) -> Dict[str, Any]:
    described = ", ".join(f"{w}={labels[w]}" for w in writers if labels.get(w))
    summary = f"writers of {item_id} disagree on {what}: {described}"
    evidence_list = [evidence(graph, item_id, w, _WRITE_KINDS, "writer") for w in writers]
    return make_candidate(CHECK_NAME, item_id, summary, evidence_list)


def _scale_tag(graph, item_id: str, writer: str) -> Optional[str]:
    snippets = (
        access.snippet
        for access in graph.accesses_to(item_id)
        if access.function == writer and access.kind in _WRITE_KINDS
    )
    tag = None
    for snippet in snippets:
        if _MULTIPLIES_BY_1000.search(snippet):
            return "milliseconds"
        if _DIVIDES_BY_1000.search(snippet) or _TIME_INTERVAL_SINCE_1970.search(snippet):
            return "seconds"
        if not _LITERAL_ASSIGNMENT.search(snippet.strip()):
            tag = _UNSCALED
    return tag


def _contract_field(contracts: Dict[str, Any], function: str, item_id: str, field: str) -> str:
    contract = contracts.get(function) or {}
    for write in contract.get("state_writes", []):
        if write.get("data_item") == item_id:
            return write.get(field, "") or ""
    return ""
