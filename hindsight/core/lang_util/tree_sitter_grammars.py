#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tree_sitter_grammars.py — tree-sitter grammar lookup for the languages Hindsight parses.

Replaces the abandoned `tree_sitter_languages` package, which ships no wheels
past CPython 3.12. Each grammar now comes from its own official package, so
grammars are resolved at import time with no runtime downloads.
"""

from __future__ import annotations

from typing import Callable, Dict

import tree_sitter_go
# import tree_sitter_java  # Java analysis disabled; dependency removed from requirements.txt
import tree_sitter_javascript
import tree_sitter_kotlin
import tree_sitter_typescript
from tree_sitter import Language, Parser

# Each grammar package exposes a function returning the compiled grammar.
# TypeScript ships two: one for .ts and one for .tsx.
_GRAMMAR_ENTRY_POINTS: Dict[str, Callable[[], object]] = {
    "go": tree_sitter_go.language,
    # "java": tree_sitter_java.language,  # disabled, see import above
    "javascript": tree_sitter_javascript.language,
    "kotlin": tree_sitter_kotlin.language,
    "typescript": tree_sitter_typescript.language_typescript,
    "tsx": tree_sitter_typescript.language_tsx,
}

_language_cache: Dict[str, Language] = {}


def get_language(name: str) -> Language:
    """Return the tree-sitter Language for a supported grammar name."""
    if name not in _GRAMMAR_ENTRY_POINTS:
        supported = ", ".join(sorted(_GRAMMAR_ENTRY_POINTS))
        raise ValueError(f"Unsupported tree-sitter grammar '{name}'. Supported: {supported}")

    if name not in _language_cache:
        _language_cache[name] = Language(_GRAMMAR_ENTRY_POINTS[name]())
    return _language_cache[name]


def get_parser(name: str) -> Parser:
    """Return a new tree-sitter Parser configured for a supported grammar name.

    Parsers are not shared: a Parser holds mutable per-parse state, so callers
    that parse concurrently need their own.
    """
    return Parser(get_language(name))
