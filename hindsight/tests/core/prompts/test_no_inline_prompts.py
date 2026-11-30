"""Guard against prompt wording creeping back into Python source.

CLAUDE.md requires prompt text to live in `hindsight/core/prompts/*.md`, not in
Python string literals or f-strings. This scans the AST of every non-test
Python module under `hindsight/` for a string constant (plain or f-string)
that is long enough, and phrased enough, to be a prompt rather than a log
message or short label: longer than `_MIN_PROMPT_LENGTH` characters and
containing one of `_TRIGGER_PHRASES`.

`core/prompts/fallback_prompts.py` is the designated home for such text (used
only when a `.md` file fails to load), so it is excluded.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

HINDSIGHT_ROOT = Path(__file__).resolve().parents[3]

_MIN_PROMPT_LENGTH = 400
_TRIGGER_PHRASES = ("You are", "Return ONLY")

_EXCLUDED_PATHS = {
    HINDSIGHT_ROOT / "core" / "prompts" / "fallback_prompts.py",
}


def _is_excluded(path: Path) -> bool:
    if path in _EXCLUDED_PATHS:
        return True
    try:
        relative = path.relative_to(HINDSIGHT_ROOT)
    except ValueError:
        return True
    return relative.parts[0] == "tests"


def _python_files() -> list[Path]:
    return sorted(p for p in HINDSIGHT_ROOT.rglob("*.py") if not _is_excluded(p))


def _joined_str_literal_text(node: ast.JoinedStr) -> str:
    """Concatenate only the literal (non-interpolated) segments of an f-string.

    This is the part of an f-string whose wording a developer actually wrote,
    as opposed to a runtime-filled `{expression}`.
    """
    return "".join(
        part.value for part in node.values if isinstance(part, ast.Constant) and isinstance(part.value, str)
    )


def _offenders_in_file(path: Path) -> list[tuple[int, str]]:
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError:
        return []

    offenders: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
        elif isinstance(node, ast.JoinedStr):
            text = _joined_str_literal_text(node)
        else:
            continue

        if len(text) > _MIN_PROMPT_LENGTH and any(phrase in text for phrase in _TRIGGER_PHRASES):
            offenders.append((node.lineno, text[:80]))
    return offenders


def test_no_inline_prompts_outside_prompt_files():
    failures: list[str] = []
    for path in _python_files():
        for lineno, snippet in _offenders_in_file(path):
            relative = path.relative_to(HINDSIGHT_ROOT.parent)
            failures.append(f"{relative}:{lineno}: {snippet!r}...")

    assert not failures, "Inline prompt text found outside core/prompts/*.md:\n" + "\n".join(failures)
