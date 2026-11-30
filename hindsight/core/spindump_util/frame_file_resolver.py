"""Frame → repo-file resolution for spindumps. Deterministic, no LLM call.

**This is the key difference from `trace_analyzer`, and the reason its
`FileNameExtractorFromTrace` cannot be reused as-is.**

`trace_analyzer` narrows frames to repo files in three steps
(`FileNameExtractorFromTrace.get_all_file_paths`): an LLM call that scrapes
*literal filename tokens* (`main.cpp`, `helper.h`) out of the trace text, an
index lookup via `FileContentProvider.all_candidates_for`, and a
repo-relative filter. Step 2 is the actual narrowing.

Measured over a real 124k-line spindump:

| Measurement                                                  | Result            |
|--------------------------------------------------------------|-------------------|
| Frame lines containing a source-filename token (`.c/.m/.swift/…`) | **0 of 23846**  |
| Symbolicated frames                                           | 20218             |
| …in non-system binaries                                       | ~24%              |
| …yielding a class/namespace name                              | ~56% of non-system|

**A spindump contains no filenames at all.** Frames carry
`symbol + offset (Binary + offset) [address]` and nothing else, so the LLM
extractor returns `[]` for every thread and every thread would reach the LLM
with zero known files. The extractor is not wrong — its input has no
filenames in it.

What *is* recoverable are the type names inside symbols, which the file index
can resolve. This resolver does that deterministically — a filename-shaped
guess is a lookup, not a judgement:

  1. Drop system frames (`SYSTEM_BINARY_PREFIXES`) and all kernel (`*`) frames.
  2. Extract identifiers from each surviving symbol (Obj-C, C++, Swift, C).
  3. Reject noise identifiers via `IDENTIFIER_STOP_LIST`.
  4. Look each identifier up as `<Name>.{m,mm,cpp,cc,swift,c,h,hpp}` in the
     repo file index, exactly as trace_analyzer's step 2.
  5. Return a `FrameResolution` with `resolved_files`, `unresolved_identifiers`
     (grep seeds for the LLM), and `system_frame_count`.

Threads that resolve nothing are expected and common — most processes in a
system-wide spindump are not the repo under analysis. The caller decides
whether to skip them (`require_repo_files`).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from ...utils.log_util import get_logger
from .spindump_parser import SpindumpFrame, SpindumpThread

logger = get_logger(__name__)


# Binaries that ship with the OS. Frames in these can never map to the repo,
# and they are ~76% of all frames — dropping them up front is the single
# biggest reduction in this module.
SYSTEM_BINARY_PREFIXES: Tuple[str, ...] = (
    "libsystem",
    "libdispatch",
    "libobjc",
    "libc++",
    "libxpc",
    "libplatform",
    "libpthread",
    "libmalloc",
    "libcorecrypto",
    "libnetwork",
    "libsqlite3",
    "libswift",
    "libcache",
    "libremovefile",
    "libunwind",
    "libcompiler_rt",
    "dyld",
    "mach.development",
    "mach.release",
    "kernel",
    "CoreFoundation",
    "Foundation",
    "CFNetwork",
    "IOKit",
    "Security",
    "SwiftUI",
    "SwiftUICore",
    "UIKit",
    "UIKitCore",
    "QuartzCore",
    "CoreGraphics",
    "CoreServices",
    "CoreAudio",
    "AudioToolbox",
    "Combine",
    "Dispatch",
    "GraphicsServices",
    "AttributeGraph",
    "com.apple.",
)

# Identifiers that look like class names but are namespace/prefix noise. The
# census over the sample file showed `CA` alone spanning 708 frames; without
# this list the top lookups are all garbage.
IDENTIFIER_STOP_LIST = frozenset(
    {
        "std",
        "__1",
        "swift",
        "Swift",
        "objc",
        "os",
        "ca",
        "ag",
        "agx",
        "cf",
        "ns",
        "cg",
        "ct",
        "ui",
        "io",
        "kern",
        "mach",
        "xpc",
        "dispatch",
        "boost",
        "detail",
        "internal",
        "impl",
        "anonymous",
        "operator",
        "block",
        "invocation",
        "function",
        "type",
        "value",
        "self",
        "main",
        "start",
        # `MyFunc.cold.1` — a linker-emitted cold-path split, not a type.
        "cold",
    }
)

_MIN_IDENTIFIER_LENGTH = 3

# Extensions tried, in order, when turning an identifier into a filename.
CANDIDATE_EXTENSIONS: Tuple[str, ...] = (
    ".m",
    ".mm",
    ".swift",
    ".cpp",
    ".cc",
    ".c",
    ".h",
    ".hpp",
)

# `-[AXEventProcessor _runHIDEventReceiveThread]` / `+[Foo bar:]`
_OBJC_RE = re.compile(r"^[-+]\[(?P<cls>[A-Za-z_][\w]*)(?:\([^)]*\))?\s+(?P<sel>[^\]]*)\]$")
# `abm::HelperServerInternal::isBusy()` — capture the qualified name chain.
_CXX_QUALIFIED_RE = re.compile(r"^(?P<chain>[A-Za-z_][\w:<>,\s*&~]*?)\s*\(")
# A bare C symbol: `SASampleStoreAppend`
_C_SYMBOL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# Swift mangled names.
_SWIFT_MANGLED_RE = re.compile(r"^(\$s|_\$s|\$S)")

_SWIFT_DEMANGLE_AVAILABLE: Optional[bool] = None


@dataclass(frozen=True)
class FrameResolution:
    """What one thread's frames narrowed down to.

    `resolved_files` are repo-relative paths (absolute when the index hit
    lands outside `repo_path`) that feed the Sa prompt's "Known File Paths"
    block. `unresolved_identifiers` are grep seeds — real symbols from
    non-system binaries whose name has no file in the index.
    """

    resolved_files: Tuple[str, ...] = ()
    unresolved_identifiers: Tuple[str, ...] = ()
    system_frame_count: int = 0
    product_frame_count: int = 0

    @property
    def has_repo_overlap(self) -> bool:
        """True when this thread is worth an LLM call under `require_repo_files`."""
        return bool(self.resolved_files) or bool(self.unresolved_identifiers)


def is_system_binary(binary: str) -> bool:
    """True when `binary` is an OS-shipped image whose frames can't be repo code."""
    if not binary:
        return True
    name = binary.strip()
    lowered = name.lower()
    for prefix in SYSTEM_BINARY_PREFIXES:
        if lowered.startswith(prefix.lower()):
            return True
    return False


def extract_identifiers(symbol: str) -> Tuple[str, ...]:
    """Pull class / namespace / function identifiers out of one frame symbol.

    Ordered most-specific first, so the caller's index lookup tries the class
    name before the enclosing namespace:

        `-[AXEventProcessor _runHIDEventReceiveThread]` → ("AXEventProcessor",)
        `abm::HelperServerInternal::isBusy()`           → ("HelperServerInternal", "abm")
        `$s3Foo3BarV4bazyyF`                            → demangled, if `swift` is on PATH
        `SASampleStoreAppend`                           → ("SASampleStoreAppend",)

    Stop-listed and too-short identifiers are dropped here so every caller
    gets the same filtering.
    """
    symbol = (symbol or "").strip()
    if not symbol or symbol == "???":
        return ()
    if symbol.startswith("<") and symbol.endswith(">"):
        return ()  # `<patched truncated backtrace>` and friends

    if _SWIFT_MANGLED_RE.match(symbol):
        demangled = _demangle_swift(symbol)
        if demangled is None:
            return ()
        symbol = demangled

    raw: List[str] = []

    objc = _OBJC_RE.match(symbol)
    if objc:
        raw.append(objc.group("cls"))
    else:
        chain_source = symbol
        cxx = _CXX_QUALIFIED_RE.match(symbol)
        if cxx:
            chain_source = cxx.group("chain")
        if "::" in chain_source or "." in chain_source:
            parts = [p for p in re.split(r"::|\.", chain_source) if p]
            # Strip the trailing method name; keep the type chain, innermost first.
            type_parts = parts[:-1] if len(parts) > 1 else parts
            raw.extend(reversed([_strip_template(p) for p in type_parts]))
        elif _C_SYMBOL_RE.match(chain_source.strip()):
            raw.append(chain_source.strip())

    return tuple(_dedupe(_accept(i) for i in raw))


def _accept(identifier: str) -> Optional[str]:
    name = (identifier or "").strip()
    if not name or len(name) < _MIN_IDENTIFIER_LENGTH:
        return None
    if not _C_SYMBOL_RE.match(name):
        return None
    if name.lower() in IDENTIFIER_STOP_LIST:
        return None
    return name


def _strip_template(part: str) -> str:
    """`vector<int>` → `vector`; also drops `~` from destructor names."""
    return part.split("<", 1)[0].lstrip("~").strip()


def _dedupe(items: Iterable[Optional[str]]) -> List[str]:
    seen: Set[str] = set()
    out: List[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _demangle_swift(symbol: str) -> Optional[str]:
    """Demangle a Swift symbol via `swift demangle`, or None when unavailable.

    The availability check runs once per process; when the toolchain isn't on
    PATH (CI containers, non-Xcode machines) Swift frames are simply skipped
    rather than guessed at.
    """
    global _SWIFT_DEMANGLE_AVAILABLE
    if _SWIFT_DEMANGLE_AVAILABLE is None:
        _SWIFT_DEMANGLE_AVAILABLE = shutil.which("swift") is not None
        if not _SWIFT_DEMANGLE_AVAILABLE:
            logger.info(
                "`swift` not on PATH — Swift-mangled spindump symbols will be skipped "
                "during frame→file resolution."
            )
    if not _SWIFT_DEMANGLE_AVAILABLE:
        return None
    try:
        completed = subprocess.run(
            ["swift", "demangle", "--compact", symbol],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001 — demangling is best-effort
        logger.debug(f"swift demangle failed for {symbol!r}: {exc}")
        return None
    output = (completed.stdout or "").strip()
    return output or None


class FrameFileResolver:
    """Narrows a thread's frames to repo files using the file-name index.

    `file_content_provider` is the `FileContentProvider` singleton — only its
    `all_candidates_for(name)` classmethod is used, so tests can pass any
    object exposing that method. When it is None the resolver still extracts
    identifiers (they become grep seeds) but resolves no files.
    """

    def __init__(self, repo_path: str, file_content_provider=None):
        self._repo_path = str(repo_path or "")
        self._provider = file_content_provider
        self._identifier_cache: Dict[str, Tuple[str, ...]] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def resolve_thread(self, thread: SpindumpThread) -> FrameResolution:
        """Resolve every frame of `thread` to repo files + grep seeds."""
        return self.resolve_frames(thread.walk_frames())

    def resolve_frames(self, frames: Iterable[SpindumpFrame]) -> FrameResolution:
        resolved: List[str] = []
        unresolved: List[str] = []
        seen_files: Set[str] = set()
        seen_identifiers: Set[str] = set()
        system_count = 0
        product_count = 0

        for frame in frames:
            if frame.is_kernel or is_system_binary(frame.binary):
                system_count += 1
                continue
            product_count += 1

            for identifier in self._identifiers_for(frame.symbol):
                if identifier in seen_identifiers:
                    continue
                seen_identifiers.add(identifier)
                hits = self._lookup_identifier(identifier)
                if hits:
                    for path in hits:
                        if path not in seen_files:
                            seen_files.add(path)
                            resolved.append(path)
                else:
                    unresolved.append(identifier)

        return FrameResolution(
            resolved_files=tuple(resolved),
            unresolved_identifiers=tuple(unresolved),
            system_frame_count=system_count,
            product_frame_count=product_count,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _identifiers_for(self, symbol: str) -> Tuple[str, ...]:
        cached = self._identifier_cache.get(symbol)
        if cached is None:
            cached = extract_identifiers(symbol)
            self._identifier_cache[symbol] = cached
        return cached

    def _lookup_identifier(self, identifier: str) -> List[str]:
        """Try `<identifier>.<ext>` in the file index for each known extension."""
        if self._provider is None:
            return []
        found: List[str] = []
        for ext in CANDIDATE_EXTENSIONS:
            try:
                candidates = self._provider.all_candidates_for(f"{identifier}{ext}") or []
            except Exception as exc:  # noqa: BLE001 — index lookup must never fail a run
                logger.debug(f"Index lookup failed for {identifier}{ext}: {exc}")
                continue
            for absolute in candidates:
                found.append(self._to_repo_relative(absolute))
        return found

    def _to_repo_relative(self, absolute: str) -> str:
        """Make an index hit repo-relative; keep it absolute when outside the repo."""
        if not self._repo_path:
            return absolute
        try:
            return str(Path(absolute).relative_to(Path(self._repo_path).resolve()))
        except ValueError:
            # Outside the repo — keep the absolute path rather than emitting a
            # `../../` walk the LLM's read tools can't resolve.
            return absolute


__all__ = [
    "CANDIDATE_EXTENSIONS",
    "FrameFileResolver",
    "FrameResolution",
    "IDENTIFIER_STOP_LIST",
    "SYSTEM_BINARY_PREFIXES",
    "extract_identifiers",
    "is_system_binary",
]
