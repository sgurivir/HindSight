"""
objc_access_extractor.py - State-access patterns for Objective-C and C function bodies.

Deterministic, regex-based (plan decision D4): the merged call graph and AST
utilities are read only, so accesses are found by scanning the text between
`context.start` and `context.end` line by line. Each pattern below is a
small, independent regex with a comment showing the code it matches.
"""

import re
from typing import Dict, List, Tuple

from .key_constants import resolve_key_expression
from .models import (
    ACCESS_MUTATE,
    ACCESS_READ,
    ACCESS_WRITE,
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

# self.x = value                       (property write; `==` is excluded by the lookahead)
_SELF_PROPERTY_WRITE = re.compile(r"\bself\.(\w+)\s*=(?!=)")
# self.x++  /  self.x += 1             (property mutate)
_SELF_PROPERTY_MUTATE = re.compile(r"\bself\.(\w+)\s*(\+\+|--|\+=|-=|\*=|/=)")
# self.x                               (property read; matched only where no write/mutate matched)
_SELF_PROPERTY_READ = re.compile(r"\bself\.(\w+)\b")
# [self setFoo:value]                  (property write through an explicit setter call)
_SELF_SETTER_CALL = re.compile(r"\[self\s+set([A-Z]\w*):")
# _x = value;                          (ivar write; `_x == y` is excluded)
_IVAR_WRITE = re.compile(r"(?<!\w)_(\w+)\s*=(?!=)")
# _x++  /  _x += 1                     (ivar mutate)
_IVAR_MUTATE = re.compile(r"(?<!\w)_(\w+)\s*(\+\+|--|\+=|-=|\*=|/=)")
# [self.items addObject:x]  /  [cache removeAllObjects]   (mutating message send on a property)
_COLLECTION_MUTATE = re.compile(r"\[(?:self\.)?(\w+)\s+(addObject|insertObject|removeObject\w*|removeAllObjects):?\s*")

# [[NSUserDefaults standardUserDefaults] setObject:x forKey:kFoo]
_DEFAULTS_SET = re.compile(r"setObject:.*forKey:\s*(@?\"[^\"]*\"|\w+(?:\.\w+)?)\s*\]")
# [[NSUserDefaults standardUserDefaults] objectForKey:kFoo]
_DEFAULTS_GET = re.compile(r"objectForKey:\s*(@?\"[^\"]*\"|\w+(?:\.\w+)?)\s*\]")
# [aCoder encodeObject:x forKey:@"key"]
_CODING_ENCODE = re.compile(r"encodeObject:.*forKey:\s*(@?\"[^\"]*\"|\w+(?:\.\w+)?)\s*\]")
# [aDecoder decodeObjectForKey:@"key"]
_CODING_DECODE = re.compile(r"decodeObjectForKey:\s*(@?\"[^\"]*\"|\w+(?:\.\w+)?)\s*\]")
# [self setValue:x forKey:@"attr"]     (Core Data style key-value coding)
_COREDATA_SET = re.compile(r"\bsetValue:.*forKey:\s*(@?\"[^\"]*\"|\w+(?:\.\w+)?)\s*\]")
# [self valueForKey:@"attr"]
_COREDATA_GET = re.compile(r"\bvalueForKey:\s*(@?\"[^\"]*\"|\w+(?:\.\w+)?)\s*\]")
# [[NSNotificationCenter defaultCenter] postNotificationName:kFoo object:self]
_NOTIFICATION_POST = re.compile(r"postNotificationName:\s*(@?\"[^\"]*\"|\w+(?:\.\w+)?)")
# [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(x) name:kFoo object:nil]
_NOTIFICATION_OBSERVE = re.compile(r"addObserver:.*name:\s*(@?\"[^\"]*\"|\w+(?:\.\w+)?)")
# [KeychainHelper setString:token forKey:@"account"]   (keychain, by the common "Keychain*" wrapper convention)
_KEYCHAIN_SET = re.compile(r"\b[Ss]et\w*:.*forKey:\s*(@?\"[^\"]*\"|\w+(?:\.\w+)?)\s*\]")
# [KeychainHelper loadStringForKey:@"account"]  /  [KeychainHelper getStringForKey:@"account"]
_KEYCHAIN_GET = re.compile(r"\b(?:[Gg]et|[Ll]oad|[Rr]ead)\w*ForKey:\s*(@?\"[^\"]*\"|\w+(?:\.\w+)?)\s*\]")

# `== nil` / `!= nil` / `if (x)`        (a read is guarded nearby on the same line)
_NIL_CHECK_NEARBY = re.compile(r"(==|!=)\s*nil\b|\bif\s*\(\s*\w+\s*\)")


def extract(
    function: str, owning_class: str, file: str, start_line: int, body: str, key_constants: Dict[str, str]
) -> List[StateAccess]:
    """Return every state access found in one Objective-C/C function body."""
    accesses: List[StateAccess] = []
    for offset, line in enumerate(body.splitlines()):
        line_no = start_line + offset
        accesses.extend(_property_accesses(function, owning_class, file, line_no, line))
        accesses.extend(_persisted_and_notification_accesses(function, owning_class, file, line_no, line, key_constants))
    return accesses


def _property_accesses(function: str, owning_class: str, file: str, line_no: int, line: str) -> List[StateAccess]:
    accesses: List[StateAccess] = []
    written = set()

    for match in _SELF_PROPERTY_MUTATE.finditer(line):
        prop = match.group(1)
        written.add(prop)
        accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_MUTATE, file, line_no, line))

    for match in _SELF_PROPERTY_WRITE.finditer(line):
        prop = match.group(1)
        if prop in written:
            continue
        written.add(prop)
        accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_WRITE, file, line_no, line,
                               _nil_write_flags(line[match.end():])))

    for match in _SELF_SETTER_CALL.finditer(line):
        prop = _lower_first(match.group(1))
        if prop in written:
            continue
        written.add(prop)
        accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_WRITE, file, line_no, line,
                               _nil_write_flags(line[match.end():])))

    for match in _IVAR_MUTATE.finditer(line):
        prop = match.group(1)
        if prop in written:
            continue
        written.add(prop)
        accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_MUTATE, file, line_no, line))

    for match in _IVAR_WRITE.finditer(line):
        prop = match.group(1)
        if prop in written:
            continue
        written.add(prop)
        accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_WRITE, file, line_no, line,
                               _nil_write_flags(line[match.end():])))

    for match in _COLLECTION_MUTATE.finditer(line):
        prop = match.group(1).lstrip("_")
        if prop == "self" or prop in written:
            continue
        written.add(prop)
        accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_MUTATE, file, line_no, line))

    for match in _SELF_PROPERTY_READ.finditer(line):
        prop = match.group(1)
        if prop in written:
            continue
        flags = (FLAG_NIL_CHECKED,) if _NIL_CHECK_NEARBY.search(line) else ()
        accesses.append(_make(function, ITEM_PROPERTY, f"{owning_class}.{prop}", ACCESS_READ, file, line_no, line, flags))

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

    for match in _NOTIFICATION_POST.finditer(line):
        name = resolve_key_expression(match.group(1), key_constants)
        accesses.append(_make(function, ITEM_NOTIFICATION, name, ACCESS_WRITE, file, line_no, line))
    for match in _NOTIFICATION_OBSERVE.finditer(line):
        name = resolve_key_expression(match.group(1), key_constants)
        accesses.append(_make(function, ITEM_NOTIFICATION, name, ACCESS_READ, file, line_no, line))

    if "Keychain" in line:
        for match in _KEYCHAIN_SET.finditer(line):
            key = resolve_key_expression(match.group(1), key_constants)
            accesses.append(_make(function, ITEM_KEYCHAIN, key, ACCESS_WRITE, file, line_no, line))
        for match in _KEYCHAIN_GET.finditer(line):
            key = resolve_key_expression(match.group(1), key_constants)
            accesses.append(_make(function, ITEM_KEYCHAIN, key, ACCESS_READ, file, line_no, line))

    return accesses


def _nil_write_flags(remainder: str) -> Tuple[str, ...]:
    return (FLAG_NIL_VALUE,) if re.match(r"\s*(nil|NULL|Nil)\b", remainder) else ()


def _lower_first(text: str) -> str:
    return text[0].lower() + text[1:] if text else text


def _make(
    function: str, item_type: str, name: str, kind: str, file: str, line_no: int, line: str,
    flags: Tuple[str, ...] = (),
) -> StateAccess:
    return StateAccess(
        function=function, data_item=make_item_id(item_type, name), kind=kind,
        file=file, line=line_no, snippet=line.strip(), flags=flags,
    )
