"""
key_constants.py - Resolve named key constants to their literal values.

Persisted-key and notification-name accesses are often written through a
named constant instead of an inline string literal:

    static let sessionTokenKey = "sessionToken"                  // Swift
    NSString *const kCartTotalKey = @"cartTotal";                // Objective-C
    #define kSessionExpiredNotification @"SessionExpiredNotif"   // C macro

`resolve_key_constants` scans the source files already listed in the merged
call graph (the files the AST tool found in the repo) for these three
declaration shapes and returns a `{constant_name: literal_value}` map, so the
access extractors can turn `forKey: Session.sessionTokenKey` into
`defaults:sessionToken` instead of the unreadable `defaults:Session.sessionTokenKey`.
"""

import os
import re
from typing import Any, Dict, List, Optional

# static let fooKey = "..."   /   static let fooKey: String = "..."
_SWIFT_LET_CONSTANT = re.compile(r'(?:static\s+)?(?:let|var)\s+(\w+)\s*(?::\s*String)?\s*=\s*"([^"]*)"')
# NSString *const FooKey = @"...";
_OBJC_CONST_STRING = re.compile(r'NSString\s*\*\s*const\s+(\w+)\s*=\s*@"([^"]*)"')
# #define FooKey @"..."   /   #define FooKey "..."
_C_DEFINE_STRING = re.compile(r'#define\s+(\w+)\s+@?"([^"]*)"')

_PATTERNS = (_SWIFT_LET_CONSTANT, _OBJC_CONST_STRING, _C_DEFINE_STRING)


def resolve_key_constants(call_graph_data: List[Dict[str, Any]], repo_path: str) -> Dict[str, str]:
    """Map constant name -> literal string, for every constant declared in a file the call graph covers."""
    constants: Dict[str, str] = {}
    for file_path in _file_paths(call_graph_data):
        text = _read_file(repo_path, file_path)
        if text is None:
            continue
        for pattern in _PATTERNS:
            for match in pattern.finditer(text):
                name, value = match.group(1), match.group(2)
                constants.setdefault(name, value)
    return constants


def resolve_key_expression(expression: str, key_constants: Dict[str, str]) -> str:
    """
    Turn a key-argument expression into readable text for a data item name.

    A string literal (`@"foo"` or `"foo"`) is returned unquoted. An
    identifier, possibly qualified with a type name or a leading dot
    (`Session.sessionTokenKey`, `.sessionTokenKey`), is looked up in
    `key_constants` by its bare name; if it is not a known constant, the bare
    name itself is returned so the item id is still stable and readable.
    """
    expression = expression.strip()
    if expression.startswith('@"') and expression.endswith('"'):
        return expression[2:-1]
    if expression.startswith('"') and expression.endswith('"'):
        return expression[1:-1]
    name = expression.rsplit(".", 1)[-1]
    return key_constants.get(name, name)


def _file_paths(call_graph_data: List[Dict[str, Any]]) -> List[str]:
    return [entry.get("file", "") for entry in call_graph_data if isinstance(entry, dict) and entry.get("file")]


def _read_file(repo_path: str, file_path: str) -> Optional[str]:
    path = file_path if os.path.isabs(file_path) else os.path.join(repo_path, file_path)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None
