"""
Service Exposure - discovers who can reach the daemons/services in a repository.

The flow-vulnerability step (Step 7) decides whether untrusted input reaches a
sink, but it cannot see the *trust boundary*: whether an untrusted principal can
actually drive the source. A finding on an XPC handler that no third party can
look up is a very different risk from the same handler on a public framework.

This module runs once, before Step 7, and reads the exposure evidence that lives
in the repository:

- **Sandbox profiles** (`*.sb`, SBPL): `(allow mach-lookup (global-name ...))`
  and `(deny ...)` lines name the mach services a profile lets a process reach.
  NOTE: a *daemon's own* profile restricts what the daemon may do, not who may
  reach it; the profile that decides third-party reachability is the *client's*
  (container/application) profile, which often is not in the product repo. So an
  `.sb` file is one signal, never the sole authority.
- **launchd plists**: a `MachServices` dictionary registers the global names a
  daemon vends.
- **XPC service Info.plists**: a `XPCService` dictionary marks a bundled XPC
  service.
- **Entitlement plists** (`*.entitlements`): required/held entitlements.
- **Install path** (`INSTALL_PATH` / `*.xcconfig`): a bundle under
  `/System/Library/Frameworks` is public API reachable by third parties; one
  under `PrivateFrameworks` is SPI.

For each top-level component directory it builds a short paragraph "exposure
brief" that Step 7 reads alongside the code. It also exposes `brief_for_file()`
so a finding's source/sink file maps to the brief for its component.

Everything here is best-effort: discovery must never fail the analysis. Any
unreadable file is skipped, and a top-level failure yields an empty index whose
briefs all say the exposure is unknown. Absence of evidence is reported as
"unknown — treat as needing review", never as "not reachable".
"""

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# Directories that never hold shippable exposure evidence; skipped while walking.
_SKIP_DIRS = frozenset({
    ".git", ".venv", "venv", "node_modules", "build", "DerivedData",
    ".build", "Pods", "__pycache__", ".idea", ".vscode",
})

# File extensions we read. Kept small so the walk stays cheap.
_SB_EXT = ".sb"
_PLIST_EXT = ".plist"
_ENTITLEMENTS_EXT = ".entitlements"
_XCCONFIG_EXT = ".xcconfig"

# Max bytes read from any single file; profiles and plists are small.
_MAX_FILE_BYTES = 512 * 1024

# SBPL: (allow mach-lookup (global-name "com.apple.foo")) / (global-name-prefix "...").
_SB_GLOBAL_NAME = re.compile(r'\(\s*(allow|deny)\s+mach-lookup\b(.*?)\)\s*\)', re.DOTALL)
_GLOBAL_NAME_LITERAL = re.compile(r'global-name(?:-prefix)?\s+"([^"]+)"')

# launchd / Info.plist: a <key>MachServices</key> or <key>XPCService</key> marker.
_PLIST_MACH_SERVICES = re.compile(r'<key>\s*MachServices\s*</key>', re.IGNORECASE)
_PLIST_XPC_SERVICE = re.compile(r'<key>\s*XPCService\s*</key>', re.IGNORECASE)
# A <string>com.apple.foo</string> value that looks like a reverse-DNS service name.
_PLIST_SERVICE_NAME = re.compile(r'<string>\s*([A-Za-z0-9_]+(?:\.[A-Za-z0-9_-]+){2,})\s*</string>')
# A <key>com.apple.foo</key> inside MachServices (service name as the key).
_PLIST_SERVICE_KEY = re.compile(r'<key>\s*([A-Za-z0-9_]+(?:\.[A-Za-z0-9_-]+){2,})\s*</key>')

# Install path signals for the public vs. private trust boundary.
_PUBLIC_FRAMEWORK_MARKER = "/System/Library/Frameworks"
_PRIVATE_FRAMEWORK_MARKER = "PrivateFrameworks"
_INSTALL_PATH_RE = re.compile(r'INSTALL_PATH\s*=\s*(.+)')

# Exposure tiers, widest attack surface first.
TIER_PUBLIC = "public_framework"      # Reachable by a third-party app via public API.
TIER_PRIVATE_SPI = "private_spi"      # Behind a private mach-lookup / SPI entitlement.
TIER_INTERNAL_ONLY = "internal_only"  # Gated to internal builds or first-party peers.
TIER_UNKNOWN = "unknown"              # No decisive evidence in the repo.


@dataclass
class ServiceExposure:
    """Exposure evidence gathered for one top-level component directory."""

    component: str
    tier: str = TIER_UNKNOWN
    mach_services: List[str] = field(default_factory=list)   # Global names vended.
    sandbox_profiles: List[str] = field(default_factory=list)  # Repo-relative .sb paths.
    allowed_lookups: List[str] = field(default_factory=list)  # global-names an .sb allows.
    entitlement_files: List[str] = field(default_factory=list)
    install_path: str = ""
    has_xpc_service: bool = False
    notes: List[str] = field(default_factory=list)  # Free-form observations for the brief.

    def brief(self) -> str:
        """A short paragraph describing this component's exposure, for the LLM prompt."""
        parts: List[str] = []
        tier_text = {
            TIER_PUBLIC: (
                "This component is installed as public API (a framework under "
                "/System/Library/Frameworks), so a third-party app can reach its "
                "services without a private entitlement. Treat its listeners as "
                "exposed to untrusted callers."
            ),
            TIER_PRIVATE_SPI: (
                "This component is private SPI (private framework / private "
                "mach-lookup). A third-party App Store app normally cannot look up "
                "its services; reaching it needs a private entitlement or a sandbox "
                "exception. Weigh findings as defense-in-depth unless a public caller "
                "is shown."
            ),
            TIER_INTERNAL_ONLY: (
                "This component's reachable surface appears gated to internal builds "
                "or first-party peers. A third-party caller most likely cannot drive "
                "it; confirm the gate before rating a finding as externally reachable."
            ),
            TIER_UNKNOWN: (
                "No sandbox profile, launchd registration, or install path in this "
                "repository decides who can reach this component. Reachability is "
                "UNKNOWN: do not assume it is third-party reachable, and do not assume "
                "it is safe. The client/container sandbox profile that would decide "
                "this is often not in the product repo."
            ),
        }[self.tier]
        parts.append(tier_text)

        if self.mach_services:
            shown = ", ".join(self.mach_services[:8])
            parts.append(f"Mach services vended here: {shown}.")
        if self.allowed_lookups:
            shown = ", ".join(self.allowed_lookups[:8])
            parts.append(f"Sandbox profiles here allow mach-lookup of: {shown}.")
        if self.sandbox_profiles:
            parts.append(f"Sandbox profiles found: {', '.join(self.sandbox_profiles[:5])}.")
        if self.has_xpc_service:
            parts.append("A bundled XPCService was found in this component.")
        if self.install_path:
            parts.append(f"INSTALL_PATH = {self.install_path}.")
        for note in self.notes:
            parts.append(note)
        return " ".join(parts)

    def to_dict(self) -> Dict:
        data = {
            "component": self.component,
            "tier": self.tier,
            "mach_services": self.mach_services,
            "sandbox_profiles": self.sandbox_profiles,
            "allowed_lookups": self.allowed_lookups,
            "entitlement_files": self.entitlement_files,
            "install_path": self.install_path,
            "has_xpc_service": self.has_xpc_service,
            "notes": self.notes,
        }
        data["brief"] = self.brief()
        return data


class ServiceExposureIndex:
    """All per-component exposure, keyed by top-level component directory."""

    def __init__(self, components: Optional[Dict[str, ServiceExposure]] = None):
        self._components: Dict[str, ServiceExposure] = components or {}

    @property
    def components(self) -> Dict[str, ServiceExposure]:
        return self._components

    def is_empty(self) -> bool:
        return not self._components

    def brief_for_file(self, repo_relative_file: str) -> str:
        """
        The exposure brief for the component that owns `repo_relative_file`.

        Resolution is hierarchical and most-specific-wins: the tier comes from the
        deepest evidence directory that encloses the file (so a public-framework
        subdirectory outranks the private daemon it sits inside), while mach-service
        and sandbox context is unioned across the whole top-level daemon so sibling
        source files still see the services the daemon vends.

        Returns the UNKNOWN brief when nothing encloses the file, so a caller always
        has a paragraph to show.
        """
        return self._resolve(repo_relative_file or "").brief()

    def brief_for_locations(self, locations: List[Dict]) -> str:
        """The exposure brief for the first location with a usable `file_path`."""
        for loc in locations or []:
            file_path = (loc or {}).get("file_path", "")
            if file_path:
                return self.brief_for_file(file_path)
        return ServiceExposure(component="(unknown)").brief()

    def _resolve(self, repo_relative_file: str) -> ServiceExposure:
        file_dir = _posix_dir(repo_relative_file)
        if not file_dir:
            return ServiceExposure(component="(unknown)")

        top = file_dir.split("/", 1)[0]
        enclosing = sorted(
            (name for name in self._components if _encloses(name, file_dir)),
            key=lambda name: name.count("/"),  # shallowest first; deepest wins below.
        )

        # Tier: the deepest enclosing component that has a decisive (non-unknown) tier,
        # else the deepest enclosing component, else unknown.
        tier = TIER_UNKNOWN
        tier_source = ""
        for name in enclosing:
            exposure = self._components[name]
            if exposure.tier != TIER_UNKNOWN:
                tier = exposure.tier
                tier_source = name
        if tier == TIER_UNKNOWN and enclosing:
            tier_source = enclosing[-1]

        # Context: union services / lookups / profiles across the whole top-level daemon.
        merged = ServiceExposure(component=file_dir, tier=tier)
        for name, exposure in self._components.items():
            if name == top or name.startswith(top + "/"):
                _merge_lists(merged.mach_services, exposure.mach_services)
                _merge_lists(merged.allowed_lookups, exposure.allowed_lookups)
                _merge_lists(merged.sandbox_profiles, exposure.sandbox_profiles)
                merged.has_xpc_service = merged.has_xpc_service or exposure.has_xpc_service
        if tier_source:
            merged.install_path = self._components[tier_source].install_path
        return merged

    def to_dict(self) -> Dict:
        return {name: exposure.to_dict() for name, exposure in sorted(self._components.items())}


def _posix_dir(repo_relative_file: str) -> str:
    """Directory of a repo-relative file in posix form (`./A/B/c.m` → `A/B`)."""
    normalized = repo_relative_file.strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.strip("/")
    if "/" not in normalized:
        # A top-level file (or a bare directory): treat the whole string as the dir.
        return normalized
    return normalized.rsplit("/", 1)[0]


def _encloses(component_dir: str, file_dir: str) -> bool:
    """True if `component_dir` is `file_dir` or an ancestor of it, on path boundaries."""
    return file_dir == component_dir or file_dir.startswith(component_dir + "/")


def _merge_lists(into: List[str], extra: List[str]) -> None:
    for value in extra:
        if value not in into:
            into.append(value)


def discover_service_exposure(
    repo_path: str, logger_override: Optional[logging.Logger] = None
) -> ServiceExposureIndex:
    """
    Scan `repo_path` for sandbox/launchd/entitlement/install-path exposure evidence.

    Best-effort: never raises. On any top-level failure it logs a warning and
    returns an empty index (every `brief_for_file` then reports UNKNOWN exposure),
    so the analysis always continues.
    """
    log = logger_override or logger
    try:
        components: Dict[str, ServiceExposure] = {}
        for file_path in _walk_candidate_files(repo_path):
            try:
                _ingest_file(repo_path, file_path, components)
            except Exception as exc:  # One bad file must not stop discovery.
                log.debug(f"service_exposure: skipped {file_path}: {exc}")
        for exposure in components.values():
            _classify_tier(exposure)
        log.info(
            f"Service exposure discovery: {len(components)} component(s) with evidence "
            f"({sum(len(e.sandbox_profiles) for e in components.values())} sandbox profiles, "
            f"{sum(len(e.mach_services) for e in components.values())} mach services)"
        )
        return ServiceExposureIndex(components)
    except Exception as exc:
        log.warning(f"Service exposure discovery failed, continuing without it: {exc}")
        return ServiceExposureIndex({})


def _walk_candidate_files(repo_path: str):
    """Yield absolute paths of files worth reading, skipping noise directories."""
    for root, dirs, files in os.walk(repo_path):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for name in files:
            lower = name.lower()
            if lower.endswith((_SB_EXT, _PLIST_EXT, _ENTITLEMENTS_EXT, _XCCONFIG_EXT)):
                yield os.path.join(root, name)


def _component_of_path(repo_path: str, abs_file: str) -> str:
    """The evidence file's own directory, repo-relative and posix (the component key)."""
    rel = os.path.relpath(abs_file, repo_path).replace("\\", "/")
    return rel.rsplit("/", 1)[0] if "/" in rel else rel


def _exposure_for(components: Dict[str, ServiceExposure], component: str) -> ServiceExposure:
    if component not in components:
        components[component] = ServiceExposure(component=component)
    return components[component]


def _read_text(abs_file: str) -> str:
    with open(abs_file, "rb") as handle:
        raw = handle.read(_MAX_FILE_BYTES)
    # Sandbox profiles and XML plists are text; binary plists decode to noise,
    # which the regexes simply will not match. errors="replace" keeps it safe.
    return raw.decode("utf-8", errors="replace")


def _ingest_file(repo_path: str, abs_file: str, components: Dict[str, ServiceExposure]) -> None:
    lower = abs_file.lower()
    component = _component_of_path(repo_path, abs_file)
    rel = os.path.relpath(abs_file, repo_path).replace("\\", "/")
    text = _read_text(abs_file)

    if lower.endswith(_SB_EXT):
        _ingest_sandbox_profile(rel, text, _exposure_for(components, component))
    elif lower.endswith(_ENTITLEMENTS_EXT):
        _exposure_for(components, component).entitlement_files.append(rel)
    elif lower.endswith(_PLIST_EXT):
        _ingest_plist(text, _exposure_for(components, component))
    elif lower.endswith(_XCCONFIG_EXT):
        _ingest_xcconfig(text, _exposure_for(components, component))


def _ingest_sandbox_profile(rel: str, text: str, exposure: ServiceExposure) -> None:
    exposure.sandbox_profiles.append(rel)
    for verb, body in _SB_GLOBAL_NAME.findall(text):
        if verb != "allow":
            continue
        for name in _GLOBAL_NAME_LITERAL.findall(body):
            if name not in exposure.allowed_lookups:
                exposure.allowed_lookups.append(name)


def _ingest_plist(text: str, exposure: ServiceExposure) -> None:
    if _PLIST_XPC_SERVICE.search(text):
        exposure.has_xpc_service = True
    if _PLIST_MACH_SERVICES.search(text):
        # Service names typically appear as the keys of the MachServices dict.
        after = text[_PLIST_MACH_SERVICES.search(text).end():]
        for name in _PLIST_SERVICE_KEY.findall(after):
            if name not in exposure.mach_services:
                exposure.mach_services.append(name)
        # Some plists list the names as <string> values instead.
        for name in _PLIST_SERVICE_NAME.findall(after):
            if name not in exposure.mach_services:
                exposure.mach_services.append(name)


def _ingest_xcconfig(text: str, exposure: ServiceExposure) -> None:
    match = _INSTALL_PATH_RE.search(text)
    if match:
        exposure.install_path = match.group(1).strip()


def _classify_tier(exposure: ServiceExposure) -> None:
    """Pick the widest-surface tier the evidence supports; default UNKNOWN."""
    install = exposure.install_path
    if install and _PUBLIC_FRAMEWORK_MARKER in install and _PRIVATE_FRAMEWORK_MARKER not in install:
        exposure.tier = TIER_PUBLIC
        return
    if install and _PRIVATE_FRAMEWORK_MARKER in install:
        exposure.tier = TIER_PRIVATE_SPI
        return
    # A bundled XPC service with no public install path is, at most, SPI-reachable.
    if exposure.has_xpc_service or exposure.mach_services:
        exposure.tier = TIER_PRIVATE_SPI
        return
    exposure.tier = TIER_UNKNOWN
