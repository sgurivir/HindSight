"""
Selector Edges - adds call graph edges for selector references.

The AST call graph only records direct calls. A method reached through a
selector (`performSelector:`, target-action, `NSNotificationCenter
addObserver:selector:`, `NSTimer`, `#selector(...)` in Swift) has no incoming
edge, so path discovery cannot follow untrusted data into it.

This module scans each function body for selector references and adds an edge
from the function to every repository method with that selector:

    @selector(handleRequest:)            → Class::handleRequest:
    #selector(handle(_:))                → Class::handle(_:)
    #selector(Foo.refresh)               → Class::refresh / Class::refresh()
    NSSelectorFromString(@"process:")    → Class::process:

The edge is an approximation: it goes from the function that registers the
selector to the target method, not from the code that later invokes it.
"""

import logging
import os
import re
from typing import Any, Dict, List, Optional, Set

from ...core.lang_util.call_graph_util import CallGraph

logger = logging.getLogger(__name__)

# `@selector(name:)` (Objective-C) and `#selector(Type.name(_:))` (Swift).
_SELECTOR_REFERENCE = re.compile(r"[@#]selector\(\s*([^()]*(?:\([^)]*\))?)\s*\)")
# `NSSelectorFromString(@"name:")` and `NSSelectorFromString("name:")`.
_SELECTOR_FROM_STRING = re.compile(r'NSSelectorFromString\(\s*@?"([^"]+)"\s*\)')
# `#selector(getter: Foo.bar)` / `#selector(setter: Foo.bar)`.
_ACCESSOR_PREFIX = re.compile(r"^(?:getter|setter)\s*:\s*")


def add_selector_edges(graph: CallGraph, call_graph_data: List[Dict[str, Any]], repo_path: str) -> int:
    """
    Add an edge from each function to the methods its selector references name.

    Args:
        graph: Call graph to augment in place.
        call_graph_data: Parsed `merged_call_graph.json` (list of
            `{file, functions: [{function, context: {start, end}}]}`).
        repo_path: Repository root, used to read function bodies.

    Returns:
        Number of edges added.
    """
    methods_by_selector = _index_methods_by_selector(graph.nodes)
    file_lines: Dict[str, Optional[List[str]]] = {}
    added = 0

    for file_entry in call_graph_data if isinstance(call_graph_data, list) else []:
        file_path = file_entry.get("file", "")
        if not file_path:
            continue
        if file_path not in file_lines:
            file_lines[file_path] = _read_lines(repo_path, file_path)
        lines = file_lines[file_path]
        if lines is None:
            continue

        for func_entry in file_entry.get("functions", []):
            caller = func_entry.get("function", "")
            context = func_entry.get("context", {})
            start, end = context.get("start"), context.get("end")
            if not caller or not isinstance(start, int) or not isinstance(end, int):
                continue

            body = "".join(lines[max(start - 1, 0):end])
            for selector in find_selector_references(body):
                for target in _lookup(methods_by_selector, selector):
                    if target != caller and target not in graph.get_outgoing_edges(caller):
                        graph.add_edge(caller, target)
                        added += 1

    logger.info(f"Selector edges: added {added} edges for @selector/#selector references")
    return added


def find_selector_references(body: str) -> Set[str]:
    """Return the normalized selector names referenced in a function body."""
    selectors: Set[str] = set()
    for match in _SELECTOR_REFERENCE.finditer(body):
        selectors.add(_normalize_selector(match.group(1)))
    for match in _SELECTOR_FROM_STRING.finditer(body):
        selectors.add(_normalize_selector(match.group(1)))
    selectors.discard("")
    return selectors


def _normalize_selector(raw: str) -> str:
    """
    Reduce a selector expression to the method name part used in node names.

    `getter: Foo.bar` → `bar`, `Foo.handle(_:)` → `handle(_:)`, `handle:` → `handle:`.
    """
    text = _ACCESSOR_PREFIX.sub("", raw.strip())
    base, paren, args = text.partition("(")
    base = base.rsplit(".", 1)[-1].strip()
    return f"{base}{paren}{args}".replace(" ", "")


def _method_part(node_name: str) -> str:
    """`Class::handle(_:)` → `handle(_:)`; a free function name is returned unchanged."""
    return node_name.rsplit("::", 1)[-1]


def _index_methods_by_selector(nodes: Set[str]) -> Dict[str, Set[str]]:
    """Map each method name part (and its base name before `(`) to node names."""
    index: Dict[str, Set[str]] = {}
    for node in nodes:
        method = _method_part(node)
        index.setdefault(method, set()).add(node)
        base = method.split("(", 1)[0]
        if base != method:
            index.setdefault(f"{base}(", set()).add(node)
    return index


def _lookup(index: Dict[str, Set[str]], selector: str) -> Set[str]:
    """
    Find methods for a selector. A Swift selector without an argument list
    (`#selector(refresh)`) matches every overload of that base name.
    """
    exact = index.get(selector, set())
    if "(" in selector or selector.endswith(":"):
        return exact
    return exact | index.get(f"{selector}(", set())


def _read_lines(repo_path: str, file_path: str) -> Optional[List[str]]:
    path = file_path if os.path.isabs(file_path) else os.path.join(repo_path, file_path)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.readlines()
    except OSError:
        return None
