"""Spindump text parser — pure, dependency-free, no LLM, no network.

Turns a macOS/iOS spindump ("Heavy format") text file into a tree of
immutable dataclasses:

    SpindumpReport
      └── SpindumpProcess[]      one per `Process: name [pid]` block
            └── SpindumpThread[] one per `  Thread 0x…` line
                  └── SpindumpFrame[]  root frames, each with `children`

Grammar the parser depends on (verified against a 124k-line real spindump,
0 unmatched frame lines):

    Process:          abm-helper [208]                 <- optional " (suspended)" suffix
    UUID:             1D1106B1-…                       <- flat `Key: value` header lines
    Identifier:       com.apple.AccessibilityUIServer  <- app-like processes only
    Num samples:      500 (1-500)
    Num threads:      6

      Thread 0xcb3    DispatchQueue "com.apple.main-thread"(1)    500 samples (1-500) …
      500  start + 6616 (dyld + 21944) [0x19e4df5b8]
        500  ??? (abm-helper + 4604) [0x1022511fc]
          498  __CFRunLoopRun + 596 (CoreFoundation + 238500) [0x19e68d3a4]
             *498  ipc_mqueue_receive_continue + 0 (mach.development.t8150 + 244896) [0x…]

      Binary Images:                                   <- terminates the frame region
               0x102250000 -        0x10225bfff  abm-helper (1583)  <UUID>  /System/…

Indent is exactly two spaces per tree level. A leading `*` marks a kernel
frame and occupies one of those two columns, so depth is
`(len(whitespace) + (1 if kernel else 0) - 2) // 2`.

The parser is deliberately tolerant: any line it cannot classify inside a
frame region is logged at DEBUG and skipped rather than raising, so a
spindump from a different OS build degrades instead of crashing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import get_close_matches
from pathlib import Path
from typing import Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from ...utils.log_util import get_logger

logger = get_logger(__name__)


# ----------------------------------------------------------------------
# Line grammars
# ----------------------------------------------------------------------

_PROCESS_RE = re.compile(r"^Process:\s+(?P<name>.+?)\s+\[(?P<pid>\d+)\]\s*(?P<suffix>.*)$")
_HEADER_RE = re.compile(r"^(?P<key>[A-Za-z][A-Za-z0-9 _./-]*):\s*(?P<value>.*)$")
_THREAD_RE = re.compile(r"^\s{2}Thread\s+(?P<tid>0x[0-9a-fA-F]+(?:,0x[0-9a-fA-F]+)*)\s*(?P<rest>.*)$")
_BINARY_IMAGES_RE = re.compile(r"^\s*Binary Images:\s*$")

# `<ws><*?><count>  <rest>` — `*` marks a kernel frame and eats an indent column.
_FRAME_RE = re.compile(r"^(?P<ws>\s*)(?P<kernel>\*?)(?P<samples>\d+)\s+(?P<rest>\S.*)$")

# `<symbol> + <offset> (<binary> + <offset>) [<address>]<tail>`
_FRAME_BODY_RE = re.compile(
    r"^(?P<symbol>.*?)\s+\+\s+(?P<offset>\d+)\s+"
    r"\((?P<binary>.*?)\s+\+\s+(?P<binary_offset>\d+)(?:\s+[^)]*)?\)\s+"
    r"\[(?P<address>0x[0-9a-fA-F]+)\]\s*(?P<tail>.*)$"
)
# Symbolicated variant, emitted when the spindump has been run through a
# symbolicator: `<symbol> (in <Binary>) + <offset> (<source path>:<line>) [<address>]`.
# Unlike the raw format this one *does* carry source file paths, so
# `FrameFileResolver` prefers them over identifier guessing when present.
# The symbol may itself contain parentheses (C++ argument lists,
# `foo(_:_:)` Swift selectors), hence the anchor on the literal ` (in `.
_FRAME_SYMBOLICATED_RE = re.compile(
    r"^(?P<symbol>.*?)\s+\(in\s+(?P<binary>[^)]*)\)\s+\+\s+(?P<offset>\d+)"
    r"(?:\s+\((?P<source>[^)]*)\))?\s+"
    r"\[(?P<address>0x[0-9a-fA-F]+)\]\s*(?P<tail>.*)$"
)
# `??? (binary + offset) [address]` — unsymbolicated, no `symbol + offset` part.
_FRAME_UNSYMBOLICATED_RE = re.compile(
    r"^(?P<symbol>\?{3})\s+\((?P<binary>.*?)\s+\+\s+(?P<binary_offset>\d+)(?:\s+[^)]*)?\)\s+"
    r"\[(?P<address>0x[0-9a-fA-F]+)\]\s*(?P<tail>.*)$"
)
# `<patched truncated backtrace>` and friends — a bare bracketed marker.
_FRAME_MARKER_RE = re.compile(r"^<(?P<marker>[^>]*)>\s*$")

# Thread-header attribute grammars. Each is tried against the whitespace-split
# segments of the thread line's tail.
_SAMPLES_RE = re.compile(r"^(?P<count>\d+)\s+samples?\b")
_PRIORITY_RE = re.compile(r"^priority\s+(?P<priority>\d+)")
_CPU_TIME_RE = re.compile(r"^cpu time\s+(?P<lt><)?(?P<seconds>[\d.]+)s")
_LAST_RAN_RE = re.compile(r"^last ran\s+(?P<seconds>[\d.]+)s ago")
_DISPATCH_QUEUE_RE = re.compile(r'^DispatchQueue\s+"(?P<queue>.*)"')
_THREAD_NAME_RE = re.compile(r'^Thread name\s+"(?P<name>.*)"')

# `  0x102250000 -  0x10225bfff  abm-helper (1583)  <UUID>  /path/on/disk`
_BINARY_IMAGE_RE = re.compile(
    r"^\s*\*?0x[0-9a-fA-F]+\s+-\s+\*?0x[0-9a-fA-F]+\s+(?P<name>.+?)\s+"
    r"(?:\([^)]*\)\s+)?<[^>]*>(?:\S*)?\s+(?P<path>\S.*)$"
)

_HEAVY_FORMAT_BANNER = "Heavy format"

# `Num samples:      500 (1-500)` / `CPU Time:  0.012s (19.3M cycles, …)`
_LEADING_INT_RE = re.compile(r"^(\d+)")
_LEADING_SECONDS_RE = re.compile(r"^<?([\d.]+)s")


# ----------------------------------------------------------------------
# Data model
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class SpindumpFrame:
    """One stack frame in a thread's sample tree.

    `samples` is how many of the process's samples were observed in this
    frame (and, transitively, its children). Sibling frames under one parent
    are the branch points an engineer reads a spindump by.
    """

    symbol: str  # "CFRunLoopRun", or "???" when unsymbolicated
    binary: str  # "CoreFoundation" — "" when the frame is a bare marker
    samples: int
    depth: int
    is_kernel: bool  # leading '*'
    raw: str  # original line, kept for the prompt + report
    children: Tuple["SpindumpFrame", ...] = ()
    tail: str = ""  # "(runnable)" / "(blocked by …)" / ""
    # Only populated for spindumps that have been run through a symbolicator;
    # the raw on-device format carries no source paths at all.
    source_file: Optional[str] = None
    source_line: Optional[int] = None

    @property
    def is_runnable(self) -> bool:
        """True when the sampler marked this frame on-CPU."""
        return self.tail.startswith("(runnable)") or self.tail.startswith("(running)")

    @property
    def is_symbolicated(self) -> bool:
        return bool(self.symbol) and self.symbol != "???"

    def walk(self) -> Iterator["SpindumpFrame"]:
        """Pre-order traversal of this frame and every descendant.

        Iterative, not recursive: real spindumps reach 650+ frames deep,
        which overflows Python's default recursion limit.
        """
        stack: List[SpindumpFrame] = [self]
        while stack:
            frame = stack.pop()
            yield frame
            stack.extend(reversed(frame.children))

    def leaves(self) -> Iterator["SpindumpFrame"]:
        """Yield every leaf frame beneath (or equal to) this frame."""
        for frame in self.walk():
            if not frame.children:
                yield frame


@dataclass(frozen=True)
class SpindumpThread:
    """One thread of one process, with its whole frame tree."""

    tid: str  # "0xcb3" (or "0x7ed4,0x83e9" for a merged worker thread)
    name: Optional[str]  # `Thread name "…"`
    dispatch_queue: Optional[str]  # `DispatchQueue "…"(N)`
    samples: int
    priority: Optional[int]
    cpu_time_seconds: Optional[float]
    last_ran_seconds_ago: Optional[float]
    root_frames: Tuple[SpindumpFrame, ...]
    raw_header: str = ""

    @property
    def label(self) -> str:
        """Short human label for progress display and report fields."""
        return self.name or self.dispatch_queue or self.tid

    def walk_frames(self) -> Iterator[SpindumpFrame]:
        for root in self.root_frames:
            yield from root.walk()

    def branches(self) -> Iterator[Tuple[SpindumpFrame, ...]]:
        """Yield every root→leaf branch as a tuple of frames.

        A thread with one parked branch and one active branch yields two
        tuples; the idle filter uses this to require that *every* branch is
        parked before dropping a thread. Iterative for the same
        deep-stack reason as `SpindumpFrame.walk`.
        """
        for root in self.root_frames:
            stack: List[Tuple[SpindumpFrame, ...]] = [(root,)]
            while stack:
                path = stack.pop()
                children = path[-1].children
                if not children:
                    yield path
                    continue
                stack.extend((path + (child,)) for child in reversed(children))


@dataclass(frozen=True)
class SpindumpProcess:
    """One `Process:` block."""

    name: str
    pid: int
    identifier: Optional[str]
    path: Optional[str]
    suspended: bool
    num_samples: Optional[int]
    cpu_time_seconds: Optional[float]
    threads: Tuple[SpindumpThread, ...]
    binary_images: Mapping[str, str] = field(default_factory=dict)  # binary name -> disk path
    header: Mapping[str, str] = field(default_factory=dict)

    @property
    def display_name(self) -> str:
        return f"{self.name} [{self.pid}]"

    def matches(self, wanted: str) -> bool:
        """Case-insensitive match against name, identifier, or path basename."""
        needle = (wanted or "").strip().lower()
        if not needle:
            return False
        candidates = {self.name.lower()}
        if self.identifier:
            candidates.add(self.identifier.lower())
        if self.path:
            candidates.add(Path(self.path).name.lower())
        return needle in candidates


@dataclass(frozen=True)
class SpindumpReport:
    """A whole parsed spindump file."""

    header: Mapping[str, str]  # Date/Time, OS Version, Duration, Steps, …
    processes: Tuple[SpindumpProcess, ...]
    source_path: Optional[str] = None
    heavy_format: bool = True

    def select_processes(self, names: Sequence[str]) -> List[SpindumpProcess]:
        """Return the processes matching any of `names`.

        Matching is case-insensitive against process **name**, **identifier**,
        or the **basename of the path**. Config names that match nothing are
        logged at WARNING alongside the closest available names, so a typo
        surfaces immediately instead of silently analyzing zero threads.
        """
        wanted = [n for n in (names or []) if n and n.strip()]
        if not wanted:
            return []

        selected: List[SpindumpProcess] = []
        for name in wanted:
            hits = [p for p in self.processes if p.matches(name)]
            if not hits:
                available = self._all_process_tokens()
                close = get_close_matches(name.lower(), available, n=3, cutoff=0.6)
                hint = f" Closest available: {', '.join(close)}." if close else ""
                logger.warning(
                    f"No process in the spindump matches {name!r}.{hint} "
                    f"({len(self.processes)} processes present)"
                )
                continue
            for hit in hits:
                if hit not in selected:
                    selected.append(hit)
        return selected

    def _all_process_tokens(self) -> List[str]:
        tokens: List[str] = []
        for p in self.processes:
            tokens.append(p.name.lower())
            if p.identifier:
                tokens.append(p.identifier.lower())
        return tokens


# ----------------------------------------------------------------------
# Parsing
# ----------------------------------------------------------------------


def parse_spindump(path: str) -> SpindumpReport:
    """Parse a spindump text file from disk."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    report = parse_spindump_text(text, source_path=str(path))
    logger.info(
        f"Parsed spindump {path}: {len(report.processes)} processes, "
        f"{sum(len(p.threads) for p in report.processes)} threads"
    )
    return report


def parse_spindump_text(text: str, *, source_path: Optional[str] = None) -> SpindumpReport:
    """Parse spindump content already in memory. Never raises on bad input."""
    return _Parser(text, source_path).parse()


class _Parser:
    """Line-oriented state machine over the spindump text.

    States, in order of appearance in the file:
        `file_header`  — flat `Key: value` lines until the first `Process:`
        `proc_header`  — flat `Key: value` lines until the first `Thread`
        `frames`       — the sample tree until `Binary Images:`
        `images`       — binary image lines until the next `Process:`
    """

    def __init__(self, text: str, source_path: Optional[str]):
        self._lines = text.split("\n")
        self._source_path = source_path
        self._file_header: Dict[str, str] = {}
        self._heavy_format = False
        self._processes: List[SpindumpProcess] = []

        # Current process accumulator.
        self._proc_header: Dict[str, str] = {}
        self._proc_name: Optional[str] = None
        self._proc_pid: int = 0
        self._proc_suspended = False
        self._threads: List[SpindumpThread] = []
        self._binary_images: Dict[str, str] = {}

        # Current thread accumulator. `_roots` holds the top-level frames of
        # the thread under construction; `_stack` is the open-parent chain.
        self._thread_header: Optional[re.Match] = None
        self._thread_raw = ""
        self._roots: List[_FrameBuilder] = []
        self._stack: List[_FrameBuilder] = []

        self._state = "file_header"

    # -- entry point ---------------------------------------------------

    def parse(self) -> SpindumpReport:
        for line in self._lines:
            try:
                self._feed(line)
            except Exception as exc:  # noqa: BLE001 — tolerance is the point
                logger.debug(f"Skipping unparseable spindump line {line!r}: {exc}")
        self._flush_process()

        if not self._heavy_format:
            logger.warning(
                "Spindump does not declare the 'Heavy format' banner. This parser "
                "targets heavy (count-sorted) spindumps; a '-i -timeline' report "
                "will parse incompletely."
            )
        return SpindumpReport(
            header=dict(self._file_header),
            processes=tuple(self._processes),
            source_path=self._source_path,
            heavy_format=self._heavy_format,
        )

    # -- dispatch ------------------------------------------------------

    def _feed(self, line: str) -> None:
        if _HEAVY_FORMAT_BANNER in line:
            self._heavy_format = True
            return

        proc_match = _PROCESS_RE.match(line)
        if proc_match:
            self._flush_process()
            self._start_process(proc_match)
            return

        if self._state == "file_header":
            self._absorb_header(line, self._file_header)
            return

        thread_match = _THREAD_RE.match(line)
        if thread_match:
            self._flush_thread()
            self._start_thread(thread_match)
            self._state = "frames"
            return

        if _BINARY_IMAGES_RE.match(line):
            self._flush_thread()
            self._state = "images"
            return

        if self._state == "frames":
            self._absorb_frame(line)
            return

        if self._state == "images":
            self._absorb_binary_image(line)
            return

        # proc_header
        self._absorb_header(line, self._proc_header)

    # -- process -------------------------------------------------------

    def _start_process(self, match: re.Match) -> None:
        self._proc_name = match.group("name").strip()
        self._proc_pid = int(match.group("pid"))
        self._proc_suspended = "suspended" in (match.group("suffix") or "").lower()
        self._proc_header = {}
        self._threads = []
        self._binary_images = {}
        self._state = "proc_header"

    def _flush_process(self) -> None:
        self._flush_thread()
        if self._proc_name is None:
            return
        self._processes.append(
            SpindumpProcess(
                name=self._proc_name,
                pid=self._proc_pid,
                identifier=self._proc_header.get("Identifier") or None,
                path=self._proc_header.get("Path") or None,
                suspended=self._proc_suspended,
                num_samples=_parse_leading_int(self._proc_header.get("Num samples")),
                cpu_time_seconds=_parse_leading_seconds(self._proc_header.get("CPU Time")),
                threads=tuple(self._threads),
                binary_images=dict(self._binary_images),
                header=dict(self._proc_header),
            )
        )
        self._proc_name = None
        self._threads = []
        self._binary_images = {}

    @staticmethod
    def _absorb_header(line: str, into: Dict[str, str]) -> None:
        if not line.strip():
            return
        match = _HEADER_RE.match(line)
        if not match:
            return
        key = match.group("key").strip()
        value = match.group("value").strip()
        # `Shared Cache:` / `Note:` repeat; keep the first and don't clobber.
        into.setdefault(key, value)

    # -- thread --------------------------------------------------------

    def _start_thread(self, match: re.Match) -> None:
        self._thread_header = match
        self._thread_raw = match.group(0).rstrip()
        self._roots = []
        self._stack = []

    def _flush_thread(self) -> None:
        if self._thread_header is None:
            return
        self._close_frames_to(-1)
        attrs = _parse_thread_attributes(self._thread_header.group("rest") or "")
        self._threads.append(
            SpindumpThread(
                tid=self._thread_header.group("tid"),
                name=attrs.name,
                dispatch_queue=attrs.dispatch_queue,
                samples=attrs.samples if attrs.samples is not None else 0,
                priority=attrs.priority,
                cpu_time_seconds=attrs.cpu_time_seconds,
                last_ran_seconds_ago=attrs.last_ran_seconds_ago,
                root_frames=tuple(b.build() for b in self._roots),
                raw_header=self._thread_raw,
            )
        )
        self._thread_header = None
        self._roots = []
        self._stack = []

    # -- frames --------------------------------------------------------

    def _absorb_frame(self, line: str) -> None:
        if not line.strip():
            return
        match = _FRAME_RE.match(line)
        if not match:
            logger.debug(f"Unclassified line in frame region: {line!r}")
            return

        indent = len(match.group("ws"))
        is_kernel = bool(match.group("kernel"))
        depth = (indent + (1 if is_kernel else 0) - 2) // 2
        if depth < 0:
            depth = 0

        symbol, binary, tail, source_file, source_line = _split_frame_body(match.group("rest"))
        builder = _FrameBuilder(
            symbol=symbol,
            binary=binary,
            samples=int(match.group("samples")),
            depth=depth,
            is_kernel=is_kernel,
            raw=line.rstrip(),
            tail=tail,
            source_file=source_file,
            source_line=source_line,
        )

        self._close_frames_to(depth)
        if self._stack:
            self._stack[-1].children.append(builder)
        else:
            self._roots.append(builder)
        self._stack.append(builder)

    def _close_frames_to(self, depth: int) -> None:
        """Pop the stack until its top is the parent for `depth`."""
        while self._stack and self._stack[-1].depth >= depth:
            self._stack.pop()

    # -- binary images -------------------------------------------------

    def _absorb_binary_image(self, line: str) -> None:
        if not line.strip():
            return
        match = _BINARY_IMAGE_RE.match(line)
        if not match:
            logger.debug(f"Unclassified line in Binary Images region: {line!r}")
            return
        raw_name = match.group("name").strip()
        # `com.apple.CoreFoundation 6.9 (5027.0.66)` → the frame's binary token
        # is the leaf of the on-disk path, so key on that; also key on the
        # bundle-id-looking first token for good measure.
        path = match.group("path").strip()
        leaf = Path(path).name
        if leaf:
            self._binary_images.setdefault(leaf, path)
        first_token = raw_name.split()[0] if raw_name.split() else ""
        if first_token:
            self._binary_images.setdefault(first_token, path)


@dataclass
class _FrameBuilder:
    """Mutable frame under construction; converted to a frozen frame at flush."""

    symbol: str
    binary: str
    samples: int
    depth: int
    is_kernel: bool
    raw: str
    tail: str
    source_file: Optional[str] = None
    source_line: Optional[int] = None
    children: List["_FrameBuilder"] = field(default_factory=list)

    def build(self) -> SpindumpFrame:
        """Freeze this subtree.

        Iterative post-order: spindump stacks reach 650+ frames, so a
        recursive build overflows the interpreter's stack on real input.
        """
        built: Dict[int, SpindumpFrame] = {}
        # (builder, children_already_built)
        stack: List[Tuple[_FrameBuilder, bool]] = [(self, False)]
        while stack:
            node, children_done = stack.pop()
            if children_done:
                built[id(node)] = SpindumpFrame(
                    symbol=node.symbol,
                    binary=node.binary,
                    samples=node.samples,
                    depth=node.depth,
                    is_kernel=node.is_kernel,
                    raw=node.raw,
                    children=tuple(built[id(c)] for c in node.children),
                    tail=node.tail,
                    source_file=node.source_file,
                    source_line=node.source_line,
                )
                continue
            stack.append((node, True))
            stack.extend((child, False) for child in node.children)
        return built[id(self)]


@dataclass(frozen=True)
class _ThreadAttributes:
    name: Optional[str] = None
    dispatch_queue: Optional[str] = None
    samples: Optional[int] = None
    priority: Optional[int] = None
    cpu_time_seconds: Optional[float] = None
    last_ran_seconds_ago: Optional[float] = None


def _parse_thread_attributes(rest: str) -> _ThreadAttributes:
    """Parse the whitespace-separated attribute segments of a thread header.

    Segments are separated by runs of two or more spaces, e.g.

        DispatchQueue "com.apple.main-thread"(1)    500 samples (1-500)
        priority 31 (base 31)    cpu time <0.001s (…)    last ran 0.319s ago
    """
    name: Optional[str] = None
    queue: Optional[str] = None
    samples: Optional[int] = None
    priority: Optional[int] = None
    cpu_time: Optional[float] = None
    last_ran: Optional[float] = None

    for segment in re.split(r"\s{2,}", rest.strip()):
        segment = segment.strip()
        if not segment:
            continue
        if (m := _THREAD_NAME_RE.match(segment)) is not None:
            name = m.group("name")
        elif (m := _DISPATCH_QUEUE_RE.match(segment)) is not None:
            queue = m.group("queue")
        elif (m := _SAMPLES_RE.match(segment)) is not None:
            samples = int(m.group("count"))
        elif (m := _PRIORITY_RE.match(segment)) is not None:
            priority = int(m.group("priority"))
        elif (m := _CPU_TIME_RE.match(segment)) is not None:
            cpu_time = float(m.group("seconds"))
        elif (m := _LAST_RAN_RE.match(segment)) is not None:
            last_ran = float(m.group("seconds"))
        # `Swift Task UNKNOWN` and `idle time …` carry nothing we model.

    return _ThreadAttributes(
        name=name,
        dispatch_queue=queue,
        samples=samples,
        priority=priority,
        cpu_time_seconds=cpu_time,
        last_ran_seconds_ago=last_ran,
    )


def _split_frame_body(
    rest: str,
) -> Tuple[str, str, str, Optional[str], Optional[int]]:
    """Return `(symbol, binary, tail, source_file, source_line)` for the text
    after a frame's sample count.

    Handles the shapes seen in real spindumps:
        `CFRunLoopRun + 64 (CoreFoundation + 908320) [0x…]`            raw
        `??? (abm-helper + 4604) [0x…]`                                 unsymbolicated
        `_thread_entry + 4 (t8132.DEBUG.sharedcache + 12 exclave …) […]` exclave
        `CFRunLoopRun (in CoreFoundation) + 64 (/src/CFRunLoop.c:3538) […]` symbolicated
        `<patched truncated backtrace>`                                 marker
    """
    rest = rest.strip()

    match = _FRAME_SYMBOLICATED_RE.match(rest)
    if match:
        source_file, source_line = _split_source_location(match.group("source"))
        return (
            match.group("symbol").strip(),
            match.group("binary").strip(),
            match.group("tail").strip(),
            source_file,
            source_line,
        )

    match = _FRAME_BODY_RE.match(rest)
    if match:
        return (
            match.group("symbol").strip(),
            match.group("binary").strip(),
            match.group("tail").strip(),
            None,
            None,
        )

    match = _FRAME_UNSYMBOLICATED_RE.match(rest)
    if match:
        return "???", match.group("binary").strip(), match.group("tail").strip(), None, None

    match = _FRAME_MARKER_RE.match(rest)
    if match:
        return f"<{match.group('marker')}>", "", "", None, None

    # Unknown shape — keep the raw text as the symbol so nothing is lost, and
    # let the caller decide. Logged at DEBUG per the tolerance requirement.
    logger.debug(f"Unrecognized frame body: {rest!r}")
    return rest, "", "", None, None


def _split_source_location(source: Optional[str]) -> Tuple[Optional[str], Optional[int]]:
    """`/Sources/CoreFoundation/CFRunLoop.c:3538` → `("…/CFRunLoop.c", 3538)`."""
    if not source:
        return None, None
    path, _, line = source.rpartition(":")
    if path and line.isdigit():
        return path, int(line)
    return source, None


def _parse_leading_int(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    match = _LEADING_INT_RE.match(value.strip())
    return int(match.group(1)) if match else None


def _parse_leading_seconds(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    match = _LEADING_SECONDS_RE.match(value.strip())
    return float(match.group(1)) if match else None


__all__ = [
    "SpindumpFrame",
    "SpindumpProcess",
    "SpindumpReport",
    "SpindumpThread",
    "parse_spindump",
    "parse_spindump_text",
]
