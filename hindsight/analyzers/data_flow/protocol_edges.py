"""
Protocol Edges - adds call graph edges for protocol dispatch and XPC.

The AST call graph resolves a message send to the declaration clang sees. When
the receiver is typed as a protocol (`id<Delegate>`, `any Delegate`) or is an
NSXPC remote object proxy, that declaration has no body, so path discovery
dead-ends there instead of reaching the classes that implement the method.

This module adds an edge from the calling function to each conforming class's
implementation of the called method:

    [self.delegate didReceive:msg]   → Handler::didReceive:, Logger::didReceive:
    [[conn remoteObjectProxy] register:req]
                                     → IDSDXPCRegistration::register:   (XPC)
    delegate?.didReceive(msg)        → Handler::didReceive(_:)

Protocols, conformances and NSXPCInterface registrations are found by scanning
the repository's .h/.m/.mm/.swift sources; call sites by scanning function
bodies. Both scans are regex-based approximations, so:

- Calls on `self` / `super` (and Swift calls without a receiver) are skipped;
  clang already resolves those.
- A call site whose caller already has an edge to a concrete (non-protocol)
  implementation of the same method is skipped; clang resolved it.
- Selectors common to many unrelated protocols (`init`, `description`, ...)
  are ignored, and a call site with more than `fan_out_cap` implementations
  is skipped rather than connected to all of them.
"""

import logging
import os
import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from ...core.constants import PROTOCOL_EDGES_MAX_FAN_OUT
from ...core.lang_util.call_graph_util import CallGraph
from .selector_edges import _method_part, _read_lines

logger = logging.getLogger(__name__)

_OBJC_EXTENSIONS = (".h", ".m", ".mm")
_SOURCE_EXTENSIONS = _OBJC_EXTENSIONS + (".swift",)
_SKIPPED_DIRS = {"build", "DerivedData"}

# Selectors declared by many unrelated protocols; dispatching them adds noise, not paths.
_STOP_SELECTORS = {
    "init", "description", "debugDescription", "hash", "isEqual:", "copyWithZone:",
    "encodeWithCoder:", "initWithCoder:", "count", "dealloc", "invalidate", "start",
    "stop", "cancel", "resume", "init()", "start()", "stop()", "cancel()", "invalidate()",
    "resume()", "hash(into:)", "encode(to:)", "init(from:)",
}

# `@protocol Name <Parents> ... @end` (not forward declarations `@protocol Name;`).
_OBJC_PROTOCOL = re.compile(r"@protocol\s+(\w+)(?!\w)\s*(?:<([^>]*)>)?(?!\s*[;,])(.*?)@end", re.S)
# Method declaration inside a protocol: `- (type)first:(T)a second:(U)b;`
_OBJC_METHOD_DECL = re.compile(r"^\s*[-+]\s*\([^;{]*?\)\s*(\w+)([^;{]*)", re.M)
# `@interface/@implementation Name : Super (Category) <Protocols>`
_OBJC_INTERFACE = re.compile(
    r"@(?:interface|implementation)\s+(\w+)\s*(?::\s*(\w+))?\s*(?:\(\s*\w*\s*\))?\s*(?:<([^>]+)>)?")
_SWIFT_PROTOCOL = re.compile(
    r"^[ \t]*(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:public|internal|private|fileprivate|open)\s+)?"
    r"protocol\s+(\w+)\s*(?::\s*([^{]+))?\{", re.M)
_SWIFT_FUNC_DECL = re.compile(r"\bfunc\s+(\w+)\s*(?:<[^>]*>)?\s*\(")
_SWIFT_CONFORMANCE = re.compile(
    r"^[ \t]*(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:public|internal|private|fileprivate|open|final)\s+)*"
    r"(?:class|struct|actor|enum|extension)\s+([\w\.]+)\s*(?:<[^>]*>)?\s*:\s*([^{]+)\{", re.M)
# `[NSXPCInterface interfaceWithProtocol:@protocol(P)]` / `NSXPCInterface(with: P.self)`
_XPC_INTERFACE = re.compile(
    r"interfaceWithProtocol:\s*@protocol\(\s*(\w+)\s*\)|NSXPCInterface\(\s*with:\s*([\w\.]+?)\.self")

# Innermost `[...]` (no nested brackets): message sends are rewritten inside-out.
_INNERMOST_BRACKETS = re.compile(r"\[([^\[\]]*)\]")
# `receiver selector...` inside a message send; the receiver may be an earlier placeholder or a cast.
_OBJC_MESSAGE = re.compile(
    r"^(__MSG\d+__|[\w\.]+(?:->\w+)*|\([^()]*\)\s*[\w\.]+)\s+(\w+)\s*(:?)(.*)$", re.S)
_OBJC_KEYWORD = re.compile(r"(?<=\s)(\w+)\s*:(?!:)")
_MAX_MESSAGE_NESTING = 50
_XPC_PROXY_RECEIVER = re.compile(r"remoteObjectProxy|RemoteObjectProxy")

_SWIFT_CALL = re.compile(r"(?:([\w\)\]\?\!]+(?:\.[\w\?\!]+)*)\s*[\?\!]?\.)?\b([a-z_]\w*)\s*\(")
_SWIFT_CALL_LABEL = re.compile(r"^\s*(\w+)\s*:(?!:)")
_SWIFT_NON_CALLS = {"if", "guard", "while", "for", "switch", "return", "func", "init", "catch",
                    "super", "print", "assert", "precondition", "fatalError", "self"}
_SELF_RECEIVERS = {"", "self", "super", "Self"}


class ProtocolIndex:
    """Protocols, their method selectors, conforming types and XPC-exported protocols."""

    def __init__(self) -> None:
        self.protocols: Set[str] = set()
        self.methods: Dict[str, Set[str]] = defaultdict(set)      # protocol -> selectors
        self.parents: Dict[str, Set[str]] = defaultdict(set)      # type/protocol -> supertypes/protocols
        self.xpc_protocols: Set[str] = set()
        self._ancestors: Dict[str, Set[str]] = {}

    def scan_source(self, path: str, text: str) -> None:
        clean = strip_comments_and_strings(text)
        if path.endswith(_OBJC_EXTENSIONS):
            self._scan_objc(clean)
        else:
            self._scan_swift(clean)
        for match in _XPC_INTERFACE.finditer(clean):
            self.xpc_protocols.add((match.group(1) or match.group(2)).split(".")[-1])

    def _scan_objc(self, text: str) -> None:
        for match in _OBJC_PROTOCOL.finditer(text):
            protocol = match.group(1)
            self.protocols.add(protocol)
            self.parents[protocol].update(_split_names(match.group(2)))
            for decl in _OBJC_METHOD_DECL.finditer(match.group(3)):
                self.methods[protocol].add(_objc_declared_selector(decl.group(1), decl.group(2)))
        for match in _OBJC_INTERFACE.finditer(text):
            type_name = match.group(1)
            if match.group(2):
                self.parents[type_name].add(match.group(2))
            self.parents[type_name].update(_split_names(match.group(3)))

    def _scan_swift(self, text: str) -> None:
        for match in _SWIFT_PROTOCOL.finditer(text):
            protocol = match.group(1)
            self.protocols.add(protocol)
            if match.group(2):
                self.parents[protocol].update(
                    name.split("where")[0].strip() for name in match.group(2).split(","))
            body = _brace_body(text, match.end())
            for decl in _SWIFT_FUNC_DECL.finditer(body):
                selector = _swift_declared_selector(body, decl)
                if selector:
                    self.methods[protocol].add(selector)
        for match in _SWIFT_CONFORMANCE.finditer(text):
            type_name = match.group(1).split(".")[-1]
            for name in match.group(2).split("where")[0].split(","):
                name = name.strip().split("<")[0].split(".")[-1]
                if name:
                    self.parents[type_name].add(name)

    def ancestors(self, type_name: str) -> Set[str]:
        if type_name not in self._ancestors:
            seen: Set[str] = set()
            stack = [type_name]
            while stack:
                for parent in self.parents.get(stack.pop(), ()):
                    if parent not in seen:
                        seen.add(parent)
                        stack.append(parent)
            self._ancestors[type_name] = seen
        return self._ancestors[type_name]

    def protocols_by_selector(self) -> Dict[str, Set[str]]:
        index: Dict[str, Set[str]] = defaultdict(set)
        for protocol, selectors in self.methods.items():
            for selector in selectors:
                if selector not in _STOP_SELECTORS:
                    index[selector].add(protocol)
        return index


def add_protocol_edges(graph: CallGraph, call_graph_data: List[Dict[str, Any]], repo_path: str,
                       fan_out_cap: int = PROTOCOL_EDGES_MAX_FAN_OUT) -> int:
    """
    Add an edge from each protocol / XPC proxy call site to the conforming implementations.

    Args:
        graph: Call graph to augment in place.
        call_graph_data: Parsed `merged_call_graph.json` (list of
            `{file, functions: [{function, context: {start, end}}]}`).
        repo_path: Repository root, used to scan sources and read function bodies.
        fan_out_cap: Skip a call site with more implementations than this.

    Returns:
        Number of edges added.
    """
    index = ProtocolIndex()
    for path in _iter_source_files(repo_path):
        lines = _read_lines(repo_path, path)
        if lines is not None:
            index.scan_source(path, "".join(lines))

    protocols_by_selector = index.protocols_by_selector()
    if not protocols_by_selector:
        logger.info("Protocol edges: no protocol methods found")
        return 0

    # (type name, method part) -> implementation nodes. The type is the last `::` component
    # of the node's scope so nested Swift types (`Outer::Inner::m()`) match `Inner`.
    implementations: Dict[Tuple[str, str], Set[str]] = defaultdict(set)
    for node in graph.nodes:
        if "::" in node:
            scope, method = node.rsplit("::", 1)
            implementations[(scope.rsplit("::", 1)[-1], method)].add(node)

    conformers: Dict[str, Set[str]] = defaultdict(set)
    for type_name in set(index.parents) | {t for t, _ in implementations}:
        for ancestor in index.ancestors(type_name):
            if ancestor in index.protocols:
                conformers[ancestor].add(type_name)

    def implementers(selector: str) -> Dict[str, str]:
        """Implementation node -> protocol it was reached through."""
        found: Dict[str, str] = {}
        for protocol in sorted(protocols_by_selector.get(selector, ())):
            for type_name in conformers.get(protocol, ()):
                for node in implementations.get((type_name, selector), ()):
                    found.setdefault(node, protocol)
        return found

    protocol_added = xpc_added = 0
    skipped_fan_out: Dict[str, int] = defaultdict(int)
    file_lines: Dict[str, Optional[List[str]]] = {}

    for file_path, caller, body in _iter_function_bodies(call_graph_data, repo_path, file_lines):
        call_sites = swift_calls(body) if file_path.endswith(".swift") else objc_message_sends(body)
        for receiver, selector in call_sites:
            if receiver.strip() in _SELF_RECEIVERS:
                continue
            targets = implementers(selector)
            if not targets:
                continue
            existing = graph.get_outgoing_edges(caller)
            if _resolved_concretely(existing, selector, index.protocols):
                continue
            if len(targets) > fan_out_cap:
                skipped_fan_out[selector] += 1
                continue
            is_xpc_proxy = bool(_XPC_PROXY_RECEIVER.search(receiver))
            for target, protocol in sorted(targets.items()):
                if target == caller or target in existing:
                    continue
                graph.add_edge(caller, target)
                if is_xpc_proxy or protocol in index.xpc_protocols:
                    xpc_added += 1
                else:
                    protocol_added += 1

    logger.info(
        f"Protocol edges: added {protocol_added} protocol-dispatch and {xpc_added} XPC edges "
        f"({len(index.protocols)} protocols, {len(index.xpc_protocols)} XPC interfaces, "
        f"{len(protocols_by_selector)} protocol selectors)"
    )
    if skipped_fan_out:
        top = sorted(skipped_fan_out.items(), key=lambda item: -item[1])[:10]
        logger.info(f"Protocol edges: skipped {sum(skipped_fan_out.values())} call sites with more than "
                    f"{fan_out_cap} implementations, e.g. {top}")
    return protocol_added + xpc_added


def _resolved_concretely(existing: Set[str], selector: str, protocols: Set[str]) -> bool:
    """True if the caller already calls a non-protocol implementation of `selector`."""
    for callee in existing:
        if "::" in callee and _method_part(callee) == selector:
            if callee.rsplit("::", 1)[0].rsplit("::", 1)[-1] not in protocols:
                return True
    return False


def _iter_source_files(repo_path: str) -> Iterable[str]:
    for root, dirs, files in os.walk(repo_path):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _SKIPPED_DIRS]
        for name in files:
            if name.endswith(_SOURCE_EXTENSIONS):
                yield os.path.relpath(os.path.join(root, name), repo_path)


def _iter_function_bodies(call_graph_data: List[Dict[str, Any]], repo_path: str,
                          file_lines: Dict[str, Optional[List[str]]]) -> Iterable[Tuple[str, str, str]]:
    """Yield (file, function, body) for each function with a valid context."""
    for file_entry in call_graph_data if isinstance(call_graph_data, list) else []:
        file_path = file_entry.get("file", "")
        if not file_path.endswith(_SOURCE_EXTENSIONS):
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
            if caller and isinstance(start, int) and isinstance(end, int):
                yield file_path, caller, "".join(lines[max(start - 1, 0):end])


# ---------------------------------------------------------------- source parsing helpers

def strip_comments_and_strings(text: str) -> str:
    """Blank out comments and string contents, keeping offsets and line breaks."""
    out = []
    i, n = 0, len(text)
    while i < n:
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", text[i:j]))
            i = j
        elif text[i] == '"':
            j = i + 1
            while j < n and text[j] != '"' and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            j = min(j + 1, n)
            out.append('"' + " " * max(j - i - 2, 0) + '"')
            i = j
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _split_names(text: Optional[str]) -> List[str]:
    return [name.strip() for name in (text or "").split(",") if name.strip()]


def _objc_declared_selector(first: str, rest: str) -> str:
    """`first` + `:(T)a second:(U)b` → `first:second:`; no colon → `first`."""
    if not rest.lstrip().startswith(":"):
        return first
    keywords = [first] + re.findall(r"\)\s*\w+\s+(\w+)\s*:", rest)
    return "".join(k + ":" for k in keywords)


def _matching_paren(text: str, start: int) -> int:
    """Index of the `)` matching `text[start] == '('`, or -1."""
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _split_top_level(args: str) -> List[str]:
    parts, depth, current = [], 0, []
    for ch in args:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    if "".join(current).strip():
        parts.append("".join(current))
    return parts


def _brace_body(text: str, start: int) -> str:
    """Text from `start` (just after a `{`) to its matching `}`."""
    depth, i = 1, start
    while i < len(text) and depth:
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
    return text[start:i]


def _swift_declared_selector(text: str, match: re.Match) -> Optional[str]:
    """`func handle(_ x: T, with y: U)` → `handle(_:with:)`."""
    open_idx = match.end() - 1
    close = _matching_paren(text, open_idx)
    if close < 0:
        return None
    labels = []
    for param in _split_top_level(text[open_idx + 1:close]):
        head = param.split(":", 1)[0].strip().split()
        if head:
            labels.append(head[0])
    return f"{match.group(1)}({''.join(label + ':' for label in labels)})"


def _mask_nested(text: str) -> str:
    """Blank out everything inside (), [] and {} so only top-level text remains."""
    out, depth = [], 0
    for ch in text:
        if ch in "([{":
            depth += 1
            out.append(" ")
        elif ch in ")]}":
            depth = max(depth - 1, 0)
            out.append(" ")
        else:
            out.append(ch if depth == 0 else " ")
    return "".join(out)


def objc_message_sends(body: str) -> List[Tuple[str, str]]:
    """
    Return (receiver text, selector) for each Objective-C message send in a body.

    Innermost sends are parsed first and replaced by placeholders, so
    `[[conn remoteObjectProxy] register:req]` yields
    `("conn", "remoteObjectProxy")` and `("conn.remoteObjectProxy", "register:")`.
    """
    text = strip_comments_and_strings(body)
    placeholders: Dict[str, str] = {}
    sends: List[Tuple[str, str]] = []

    def replace(match: re.Match) -> str:
        segment = match.group(1).strip()
        key = f"__MSG{len(placeholders)}__"
        parsed = _OBJC_MESSAGE.match(segment)
        if parsed:
            receiver, first, colon, rest = parsed.groups()
            if colon:
                keywords = [first] + _OBJC_KEYWORD.findall(" " + _mask_nested(rest))
                selector = "".join(k + ":" for k in keywords)
            else:
                selector = first
            receiver = placeholders.get(receiver, receiver)
            sends.append((receiver, selector))
            placeholders[key] = f"{receiver}.{selector}"
        else:
            placeholders[key] = segment
        return f" {key} "

    for _ in range(_MAX_MESSAGE_NESTING):
        text, count = _INNERMOST_BRACKETS.subn(replace, text)
        if not count:
            break
    return sends


def swift_calls(body: str) -> List[Tuple[str, str]]:
    """Return (receiver text, `name(label:...)`) for each Swift call in a body."""
    text = strip_comments_and_strings(body)
    calls = []
    for match in _SWIFT_CALL.finditer(text):
        name = match.group(2)
        if name in _SWIFT_NON_CALLS:
            continue
        close = _matching_paren(text, match.end() - 1)
        if close < 0:
            continue
        labels = []
        for arg in _split_top_level(text[match.end():close]):
            label = _SWIFT_CALL_LABEL.match(arg)
            labels.append(label.group(1) if label else "_")
        receiver = (match.group(1) or "").rstrip("?!")
        calls.append((receiver, f"{name}({''.join(label + ':' for label in labels)})"))
    return calls
