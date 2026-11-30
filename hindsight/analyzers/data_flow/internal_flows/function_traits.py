"""
function_traits.py - Language detection and coarse facts about a function body.

Cheap text heuristics (no AST, per plan decision D4), used to fill the
`FunctionFacts` that later phases score and prompt with: whether a function
is the thing that first creates an object (`is_initializer`), whether it
hops to another queue, actor or thread (`dispatches_async`), and whether it
touches a UI framework (`is_ui`). None of this needs to be exact; later
phases treat it as a hint, not ground truth.
"""

import re

from .models import LANG_C, LANG_OBJC, LANG_OTHER, LANG_SWIFT

_SWIFT_EXTENSIONS = (".swift",)
_OBJC_EXTENSIONS = (".m", ".mm", ".h")
_C_EXTENSIONS = (".c",)

# Cart::initWithItems:                (Objective-C init family)
_OBJC_INIT_METHOD = re.compile(r"^init($|[A-Z])")
# Cart::init(items:)  /  Cart::init
_SWIFT_INIT_METHOD = re.compile(r"^init(\(|$)")

_ASYNC_PATTERNS = (
    re.compile(r"\bdispatch_async\s*\("),  # dispatch_async(dispatch_get_main_queue(), ^{ ... });
    re.compile(r"\bDispatchQueue\.\w+(?:\(\))?\.async\b"),  # DispatchQueue.global().async { ... }
    re.compile(r"\bTask\s*\{"),  # Task { await ... }
    re.compile(r"\basync\s+func\b"),  # func load() async { ... }
    re.compile(r"\bawait\b"),  # let x = await fetch()
    re.compile(r"\bperformSelector(InBackground)?.*afterDelay"),  # performSelector:...afterDelay:
    re.compile(r"\bperformSelectorInBackground:"),
)

_UI_TOKENS = (
    "UIView", "UILabel", "UIButton", "UITableView", "UICollectionView", "UIViewController",
    "NSView", "NSViewController", "IBOutlet", "SwiftUI", "UIColor", "UIImage", "UIWindow",
    "@IBOutlet", "UIAlertController", "UINavigationController",
)


def detect_language(file_path: str) -> str:
    """`Cart.swift` -> LANG_SWIFT, `Cart.m`/`Cart.h` -> LANG_OBJC, `cart.c` -> LANG_C."""
    lowered = file_path.lower()
    if lowered.endswith(_SWIFT_EXTENSIONS):
        return LANG_SWIFT
    if lowered.endswith(_OBJC_EXTENSIONS):
        return LANG_OBJC
    if lowered.endswith(_C_EXTENSIONS):
        return LANG_C
    return LANG_OTHER


def is_initializer(function: str, language: str) -> bool:
    """`Cart::initWithItems:` / `Cart::init(items:)` -> True; a free function is never an initializer."""
    if "::" not in function:
        return False
    method = function.rsplit("::", 1)[-1]
    if language == LANG_SWIFT:
        return bool(_SWIFT_INIT_METHOD.match(method))
    return bool(_OBJC_INIT_METHOD.match(method))


def dispatches_async(body: str, language: str) -> bool:
    """True if the body hops to another queue, actor or thread, or awaits one that does."""
    return any(pattern.search(body) for pattern in _ASYNC_PATTERNS)


def is_ui(body: str, language: str) -> bool:
    """True if the body mentions a UIKit/AppKit/SwiftUI type or outlet."""
    return any(token in body for token in _UI_TOKENS)
