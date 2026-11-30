"""
swift_access_extractor.py - State-access patterns for Swift function bodies.

Deterministic, regex-based (plan decision D4). Swift often drops the `self.`
prefix inside a type's own methods, so this extractor also recognizes a bare
assignment to a name declared as a `var`/`let` elsewhere in the same file
(`known_properties`, from `collect_declared_properties`), since the merged
call graph does not expose symbol bindings. This is a heuristic: a local
variable that happens to share a property's name is treated as the property
too. That trade-off favors not missing a bare-style write over a few extra
false positives, which is acceptable for a deterministic pre-filter that
later LLM phases double-check.
"""

import re
from typing import Dict, List, Set, Tuple

from .key_constants import resolve_key_expression
from .models import (
    ACCESS_MUTATE,
    ACCESS_READ,
    ACCESS_WRITE,
    FLAG_FORCE_UNWRAP,
    FLAG_NIL_CHECKED,
    FLAG_NIL_VALUE,
    ITEM_CODING,
    ITEM_COREDATA,
    ITEM_DEFAULTS,
    ITEM_KEYCHAIN,
    ITEM_NOTIFICATION,
    ITEM_PROPERTY,
    StateAccess,
    make_item_id,
)

# var fooKey = "..."  /  static let fooKey: String = "..."   (declarations, used to recognize bare names)
_PROPERTY_DECLARATION = re.compile(
    r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*"
    r"(?:private\(set\)\s+|fileprivate\s+|private\s+|internal\s+|public\s+|open\s+|"
    r"static\s+|final\s+|class\s+|lazy\s+|weak\s+)*(?:var|let)\s+(\w+)",
    re.MULTILINE,
)
# var total: Double { didSet { ... } }  /  var total: Double = 0 { didSet { ... } }  (observer header)
_PROPERTY_OBSERVER_HEADER = re.compile(r"\bvar\s+(\w+)\s*(?::\s*[^={]+)?(?:=\s*[^{]+)?\{")
_OBSERVER_KEYWORD = re.compile(r"\b(didSet|willSet)\b")

# self.x = value                                 (property write; `==` is excluded)
_SELF_WRITE = re.compile(r"\bself\.(\w+)\s*=(?!=)")
# x = value                                      (bare write; only counted when `x` is a known property)
_BARE_WRITE = re.compile(r"^\s*(\w+)\s*=(?!=)")
# self.x                                         (property read; matched only where no write/mutate matched)
_SELF_READ = re.compile(r"\bself\.(\w+)\b")
# self.x += 1  /  self.x -= 1
_SELF_MUTATE = re.compile(r"\bself\.(\w+)\s*(\+\+|--|\+=|-=|\*=|/=)")
# x += 1                                         (bare mutate; only counted when `x` is a known property)
_BARE_MUTATE = re.compile(r"^\s*(\w+)\s*(\+\+|--|\+=|-=|\*=|/=)")
# items.append(x)  /  items.insert(x)  /  items.remove(x)  /  items.removeAll()
_MUTATING_CALL = re.compile(r"\b(?:self\.)?(\w+)\.(append|insert|remove|removeAll|removeValue)\(")

_FORCE_UNWRAP = re.compile(r"^!(?:\.|\)|,|\s|$)")  # `x!`, `x!.foo`, `x!)` immediately after the name
_AS_FORCE_CAST = re.compile(r"\bas!\s")  # `x as! Type`
_NIL_CHECK_NEARBY = re.compile(r"\bif\s+let\b|\bguard\s+let\b|\?\.|!=\s*nil\b|==\s*nil\b")

# UserDefaults.standard.set(x, forKey: key)
_DEFAULTS_SET = re.compile(r"\.set\([^,]*,\s*forKey:\s*([^)]+)\)")
# UserDefaults.standard.string(forKey: key) / .object(forKey:) / .integer(forKey:) / ...
_DEFAULTS_GET = re.compile(r"\.(?:object|string|integer|bool|double|float|data|array|dictionary)\(forKey:\s*([^)]+)\)")
# NotificationCenter.default.post(name: Notification.Name("X"), object: self)
# (non-greedy `.*?` rather than `[^)]*`: the arguments before `name:` can contain
# their own parentheses, e.g. `selector: #selector(handleExpiry)`)
_NOTIFICATION_POST = re.compile(r'\.post\(.*?name:\s*(?:Notification\.Name\(\s*)?("[^"]*"|\.\w+|\w+(?:\.\w+)*)')
# NotificationCenter.default.addObserver(self, selector: #selector(x), name: Notification.Name("X"), object: nil)
_NOTIFICATION_OBSERVE = re.compile(
    r'\.addObserver\(.*?name:\s*(?:Notification\.Name\(\s*)?("[^"]*"|\.\w+|\w+(?:\.\w+)*)'
)
# aCoder.encode(x, forKey: "key")  /  container.encode(x, forKey: .key)
_CODING_ENCODE = re.compile(r"\.encode\([^,]*,\s*forKey:\s*([^)]+)\)")
# aDecoder.decodeObject(forKey: "key")  /  container.decode(T.self, forKey: .key)
_CODING_DECODE = re.compile(r"\.decode\w*\([^)]*forKey:\s*([^)]+)\)")
# managedObject.setValue(x, forKey: "attr")      (Core Data style key-value coding)
_COREDATA_SET = re.compile(r"\.setValue\([^,]*,\s*forKey(?:Path)?:\s*([^)]+)\)")
# managedObject.value(forKey: "attr")
_COREDATA_GET = re.compile(r"\.value\(forKey(?:Path)?:\s*([^)]+)\)")
# KeychainWrapper.standard.set(token, forKey: "account")   (keychain, by the common wrapper-library convention)
_KEYCHAIN_SET = re.compile(r"\bKeychain\w*\.\w+\.set\([^,]*,\s*forKey:\s*([^)]+)\)")
# KeychainWrapper.standard.string(forKey: "account")
_KEYCHAIN_GET = re.compile(r"\bKeychain\w*\.\w+\.(?:string|object|data)\(forKey:\s*([^)]+)\)")


def extract(
    function: str,
    owning_class: str,
    file: str,
    start_line: int,
    body: str,
    key_constants: Dict[str, str],
    known_properties: Set[str] = frozenset(),
) -> List[StateAccess]:
    """Return every state access found in one Swift function body."""
    accesses: List[StateAccess] = []
    for offset, line in enumerate(body.splitlines()):
        line_no = start_line + offset
        accesses.extend(_property_accesses(function, owning_class, file, line_no, line, known_properties))
        accesses.extend(_persisted_and_notification_accesses(function, owning_class, file, line_no, line, key_constants))

    observed = _observed_property(body)
    if observed:
        first_line = body.splitlines()[0] if body else ""
        accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{observed}", ACCESS_MUTATE,
                               file, start_line, first_line))
    return accesses


def collect_declared_properties(file_text: str) -> Set[str]:
    """Every `var`/`let` name declared anywhere in a Swift file, used to recognize bare property writes."""
    return {match.group(1) for match in _PROPERTY_DECLARATION.finditer(file_text)}


def _observed_property(body: str):
    """
    Treat `var x: T { didSet { ... } } ` as a writer of `x`.

    When the AST merger records a property observer block as its own
    "function" entry (common for stored properties with didSet/willSet), the
    body contains the didSet/willSet keyword and the enclosing `var` line
    names the observed property. didSet and willSet are folded into one
    `mutate` access on that property rather than modeled separately: both
    mean the property's value changes around the block, which is the fact
    Phase 6/7 need; the statements inside the block are already picked up by
    the normal self.x scanning above, so nothing inside it is lost.
    """
    if not _OBSERVER_KEYWORD.search(body):
        return None
    header = _PROPERTY_OBSERVER_HEADER.search(body)
    return header.group(1) if header else None


def _property_accesses(
    function: str, owning_class: str, file: str, line_no: int, line: str, known_properties: Set[str]
) -> List[StateAccess]:
    accesses: List[StateAccess] = []
    written = set()

    for match in _SELF_MUTATE.finditer(line):
        prop = match.group(1)
        written.add(prop)
        accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_MUTATE, file, line_no, line))

    for match in _BARE_MUTATE.finditer(line):
        prop = match.group(1)
        if prop in known_properties and prop not in written:
            written.add(prop)
            accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_MUTATE, file, line_no, line))

    for match in _MUTATING_CALL.finditer(line):
        prop = match.group(1)
        if prop == "self" or prop in written:
            continue
        written.add(prop)
        accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_MUTATE, file, line_no, line))

    for match in _SELF_WRITE.finditer(line):
        prop = match.group(1)
        if prop in written:
            continue
        written.add(prop)
        accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_WRITE, file, line_no, line,
                               _nil_write_flags(line[match.end():])))

    stripped = line.lstrip()
    if not (stripped.startswith("var ") or stripped.startswith("let ")):
        for match in _BARE_WRITE.finditer(line):
            prop = match.group(1)
            if prop not in known_properties or prop in written:
                continue
            written.add(prop)
            accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_WRITE, file, line_no, line,
                                   _nil_write_flags(line[match.end():])))

    for match in _SELF_READ.finditer(line):
        prop = match.group(1)
        if prop in written:
            continue
        accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_READ, file, line_no, line,
                               _read_flags(line, match.end())))

    return accesses


def _persisted_and_notification_accesses(
    function: str, owning_class: str, file: str, line_no: int, line: str, key_constants: Dict[str, str]
) -> List[StateAccess]:
    accesses: List[StateAccess] = []

    if "UserDefaults" in line:
        for match in _DEFAULTS_SET.finditer(line):
            key = resolve_key_expression(match.group(1), key_constants)
            accesses.append(_make(function, ITEM_DEFAULTS, key, ACCESS_WRITE, file, line_no, line))
        for match in _DEFAULTS_GET.finditer(line):
            key = resolve_key_expression(match.group(1), key_constants)
            accesses.append(_make(function, ITEM_DEFAULTS, key, ACCESS_READ, file, line_no, line))

    for match in _NOTIFICATION_POST.finditer(line):
        name = resolve_key_expression(match.group(1), key_constants)
        accesses.append(_make(function, ITEM_NOTIFICATION, name, ACCESS_WRITE, file, line_no, line))
    for match in _NOTIFICATION_OBSERVE.finditer(line):
        name = resolve_key_expression(match.group(1), key_constants)
        accesses.append(_make(function, ITEM_NOTIFICATION, name, ACCESS_READ, file, line_no, line))

    for match in _CODING_ENCODE.finditer(line):
        key = resolve_key_expression(match.group(1), key_constants)
        accesses.append(_make(function, ITEM_CODING, f"{owning_class}.{key}", ACCESS_WRITE, file, line_no, line))
    for match in _CODING_DECODE.finditer(line):
        key = resolve_key_expression(match.group(1), key_constants)
        accesses.append(_make(function, ITEM_CODING, f"{owning_class}.{key}", ACCESS_READ, file, line_no, line))

    for match in _COREDATA_SET.finditer(line):
        key = resolve_key_expression(match.group(1), key_constants)
        accesses.append(_make(function, ITEM_COREDATA, f"{owning_class}.{key}", ACCESS_WRITE, file, line_no, line))
    for match in _COREDATA_GET.finditer(line):
        key = resolve_key_expression(match.group(1), key_constants)
        accesses.append(_make(function, ITEM_COREDATA, f"{owning_class}.{key}", ACCESS_READ, file, line_no, line))

    if "Keychain" in line:
        for match in _KEYCHAIN_SET.finditer(line):
            key = resolve_key_expression(match.group(1), key_constants)
            accesses.append(_make(function, ITEM_KEYCHAIN, key, ACCESS_WRITE, file, line_no, line))
        for match in _KEYCHAIN_GET.finditer(line):
            key = resolve_key_expression(match.group(1), key_constants)
            accesses.append(_make(function, ITEM_KEYCHAIN, key, ACCESS_READ, file, line_no, line))

    return accesses


def _nil_write_flags(remainder: str) -> Tuple[str, ...]:
    return (FLAG_NIL_VALUE,) if re.match(r"\s*nil\b", remainder) else ()


def _read_flags(line: str, pos: int) -> Tuple[str, ...]:
    remainder = line[pos:]
    flags = []
    if _FORCE_UNWRAP.match(remainder) or _AS_FORCE_CAST.search(line):
        flags.append(FLAG_FORCE_UNWRAP)
    if _NIL_CHECK_NEARBY.search(line):
        flags.append(FLAG_NIL_CHECKED)
    return tuple(flags)


def _make(
    function: str, item_type: str, name: str, kind: str, file: str, line_no: int, line: str,
    flags: Tuple[str, ...] = (),
) -> StateAccess:
    return StateAccess(
        function=function, data_item=make_item_id(item_type, name), kind=kind,
        file=file, line=line_no, snippet=line.strip(), flags=flags,
    )
