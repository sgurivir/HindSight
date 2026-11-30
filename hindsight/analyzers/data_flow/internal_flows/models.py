"""
Data records shared by the internal-flow phases (`--check-data-flows`).

A *data item* is one piece of state that several functions agree on: a
property, a global, a persisted key, a notification. It is named by a string
identifier with a type prefix:

    prop:<Class>.<name>               property or ivar
    global:<name>                     global or static variable
    defaults:<key>                    UserDefaults / NSUserDefaults key
    coding:<Class>.<key>              NSCoding key or Codable CodingKey
    coredata:<Entity>.<attribute>     Core Data attribute (value(forKey:) / setValue:forKey:)
    notification:<name>               notification name
    keychain:<service/account>        keychain item with a literal key

A `StateAccess` records one function touching one data item. For persisted
items a `write` is a persist and a `read` is a load; for notifications a
`write` is a post and a `read` is an observe.

Other shapes passed between phases (contracts, candidates, findings) are plain
JSON dicts; their fields are documented in `docs/INTERNAL_FLOWS_PLAN.md` and
in the module that produces them.
"""

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Tuple

# --- Data item types -----------------------------------------------------------------

ITEM_PROPERTY = "prop"
ITEM_GLOBAL = "global"
ITEM_DEFAULTS = "defaults"
ITEM_CODING = "coding"
ITEM_COREDATA = "coredata"
ITEM_NOTIFICATION = "notification"
ITEM_KEYCHAIN = "keychain"

ITEM_TYPES = (
    ITEM_PROPERTY, ITEM_GLOBAL, ITEM_DEFAULTS, ITEM_CODING,
    ITEM_COREDATA, ITEM_NOTIFICATION, ITEM_KEYCHAIN,
)
# Item types whose value outlives the process.
PERSISTED_ITEM_TYPES = frozenset({ITEM_DEFAULTS, ITEM_CODING, ITEM_COREDATA, ITEM_KEYCHAIN})

# --- Access kinds --------------------------------------------------------------------

ACCESS_READ = "read"
ACCESS_WRITE = "write"
ACCESS_MUTATE = "mutate"  # In-place change: x += 1, [array addObject:], items.append(...)
ACCESS_KINDS = (ACCESS_READ, ACCESS_WRITE, ACCESS_MUTATE)

# --- Access flags (facts the extractor can see in the access line) -------------------

FLAG_NIL_VALUE = "nil_value"        # A write stores nil / NULL / an optional that can be nil
FLAG_FORCE_UNWRAP = "force_unwrap"  # A read force-unwraps (`x!`, `as!`) or dereferences without a check
FLAG_NIL_CHECKED = "nil_checked"    # A read is guarded (`if let`, `guard let`, `?.`, `!= nil`, `if (x)`)
ACCESS_FLAGS = (FLAG_NIL_VALUE, FLAG_FORCE_UNWRAP, FLAG_NIL_CHECKED)

# --- Languages -----------------------------------------------------------------------

LANG_OBJC = "objc"
LANG_SWIFT = "swift"
LANG_C = "c"
LANG_OTHER = "other"


def make_item_id(item_type: str, name: str) -> str:
    """`make_item_id("prop", "Cart.total")` → `"prop:Cart.total"`."""
    return f"{item_type}:{name}"


def item_type_of(item_id: str) -> str:
    """`"prop:Cart.total"` → `"prop"`."""
    return item_id.split(":", 1)[0]


def item_name_of(item_id: str) -> str:
    """`"prop:Cart.total"` → `"Cart.total"`."""
    return item_id.split(":", 1)[1] if ":" in item_id else item_id


def owning_class_of(function: str) -> str:
    """`"Cart::addItem:"` → `"Cart"`; a free function returns `""`."""
    return function.rsplit("::", 1)[0] if "::" in function else ""


@dataclass(frozen=True)
class StateAccess:
    """One function reading, writing or mutating one data item."""

    function: str
    data_item: str
    kind: str  # One of ACCESS_KINDS
    file: str
    line: int
    snippet: str
    flags: Tuple[str, ...] = ()  # Subset of ACCESS_FLAGS

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["flags"] = list(self.flags)
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StateAccess":
        return cls(
            function=data["function"],
            data_item=data["data_item"],
            kind=data["kind"],
            file=data.get("file", ""),
            line=int(data.get("line", 0)),
            snippet=data.get("snippet", ""),
            flags=tuple(data.get("flags", ())),
        )


@dataclass
class FunctionFacts:
    """Facts about one function body that the later phases score and prompt with."""

    function: str
    owning_class: str
    file: str
    start_line: int
    end_line: int
    language: str  # LANG_OBJC | LANG_SWIFT | LANG_C | LANG_OTHER
    body_hash: str  # sha256 of the body text; keys the contract cache
    is_initializer: bool = False
    dispatches_async: bool = False  # dispatch_async, DispatchQueue.async, Task {}, async func, performSelector...
    is_ui: bool = False  # Touches UIKit/AppKit/SwiftUI views or view controllers

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FunctionFacts":
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})


@dataclass
class StateAccessIndex:
    """Contents of `state_accesses.json`: every access plus per-function facts."""

    accesses: List[StateAccess] = field(default_factory=list)
    functions: Dict[str, FunctionFacts] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "accesses": [a.to_dict() for a in self.accesses],
            "functions": {name: facts.to_dict() for name, facts in sorted(self.functions.items())},
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StateAccessIndex":
        return cls(
            accesses=[StateAccess.from_dict(a) for a in data.get("accesses", [])],
            functions={
                name: FunctionFacts.from_dict(facts)
                for name, facts in data.get("functions", {}).items()
            },
        )


@dataclass
class DataItem:
    """One data item with the functions that write, read and mutate it."""

    item_id: str
    item_type: str
    owning_class: str
    writers: List[str] = field(default_factory=list)
    readers: List[str] = field(default_factory=list)
    mutators: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["writer_count"] = len(self.writers)
        data["reader_count"] = len(self.readers)
        return data


# --- Paired operations ---------------------------------------------------------------

PAIR_ENCODE_DECODE = "encode_decode"
PAIR_SAVE_LOAD = "save_load"
PAIR_ADD_REMOVE = "add_remove"
PAIR_REGISTER_UNREGISTER = "register_unregister"
PAIR_START_STOP = "start_stop"
PAIR_OBSERVE_UNOBSERVE = "observe_unobserve"
PAIR_KINDS = (
    PAIR_ENCODE_DECODE, PAIR_SAVE_LOAD, PAIR_ADD_REMOVE,
    PAIR_REGISTER_UNREGISTER, PAIR_START_STOP, PAIR_OBSERVE_UNOBSERVE,
)


@dataclass
class PairedOperation:
    """
    Two groups of functions that must mirror each other (encode/decode, add/remove, ...).

    `second` is empty when the partner is missing.
    """

    kind: str  # One of PAIR_KINDS
    owning_class: str
    first: List[str]
    second: List[str]
    data_items: List[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.owning_class}:{'|'.join(sorted(self.first))}"

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["key"] = self.key
        return data
