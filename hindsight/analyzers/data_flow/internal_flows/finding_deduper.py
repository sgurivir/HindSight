"""
De-duplicates Phase 7 findings that report the same problem.

Two findings are duplicates when they share the same data item, category and
location (file, line). Among duplicates, the one with the best evidence (most
evidence entries, then highest confidence) is kept; the other duplicates'
locations are merged into it, so every returned issue carries a `locations`
list (at least its own) and a `merged_count`.

A finding whose `line` cannot be parsed as an integer is dropped (with a
warning) rather than silently grouped under line `0`, since that would merge
it with unrelated findings at the top of the file.
"""

from typing import Any, Dict, List, Optional, Tuple

from ....utils.log_util import get_logger

logger = get_logger(__name__)


def _dedupe_key(finding: Dict[str, Any], line: int) -> Tuple[str, str, str, int]:
    return (
        str(finding.get("data_item", "")),
        str(finding.get("category", "")),
        str(finding.get("file", "")),
        line,
    )


def _parse_line(finding: Dict[str, Any]) -> Optional[int]:
    """The finding's `line` as an int, or None if it is present but unparseable."""
    try:
        return int(finding.get("line", 0))
    except (TypeError, ValueError):
        return None


def _evidence_count(finding: Dict[str, Any]) -> int:
    evidence = finding.get("evidence")
    return len(evidence) if isinstance(evidence, list) else 0


def _best_first(group: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Order a group of duplicates: most evidence first, ties broken by highest confidence."""

    def rank(finding: Dict[str, Any]) -> Tuple[int, float]:
        try:
            confidence = float(finding.get("confidence", 0))
        except (TypeError, ValueError):
            confidence = 0.0
        return (-_evidence_count(finding), -confidence)

    return sorted(group, key=rank)


def deduplicate_findings(findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Merge findings that share data item, category and location (file, line).

    Returns one issue per group, built from the best-evidenced finding, with
    `locations` (the distinct file/line pairs of the group) and `merged_count`
    (the group size) added.
    """
    groups: Dict[Tuple[str, str, str, int], List[Dict[str, Any]]] = {}
    order: List[Tuple[str, str, str, int]] = []
    for finding in findings:
        line = _parse_line(finding)
        if line is None:
            logger.warning(
                f"Dropping finding with an unparseable line {finding.get('line')!r} "
                f"(data_item={finding.get('data_item', '')!r}, file={finding.get('file', '')!r})"
            )
            continue
        key = _dedupe_key(finding, line)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(finding)

    merged: List[Dict[str, Any]] = []
    for key in order:
        group = _best_first(groups[key])
        best = group[0]
        locations: List[Dict[str, Any]] = []
        seen = set()
        for finding in group:
            location = {"file": finding.get("file", ""), "line": _parse_line(finding)}
            loc_key = (location["file"], location["line"])
            if loc_key not in seen:
                seen.add(loc_key)
                locations.append(location)
        merged.append({**best, "locations": locations, "merged_count": len(group)})
    return merged
