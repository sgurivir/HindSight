"""Tests for service_exposure discovery (sandbox profiles, launchd, install paths)."""

import os

from hindsight.analyzers.data_flow.service_exposure import (
    TIER_PUBLIC,
    TIER_PRIVATE_SPI,
    TIER_UNKNOWN,
    ServiceExposure,
    ServiceExposureIndex,
    discover_service_exposure,
)


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)


def test_sandbox_profile_allowed_lookups_are_collected(tmp_path):
    _write(
        str(tmp_path / "DaemonA" / "daemon.sb"),
        '(version 1)\n(allow mach-lookup (global-name "com.apple.AudioAccessorySensorDataWriter"))\n'
        '(deny mach-lookup (global-name "com.apple.secret"))\n',
    )
    index = discover_service_exposure(str(tmp_path))
    exposure = index.components["DaemonA"]
    assert "com.apple.AudioAccessorySensorDataWriter" in exposure.allowed_lookups
    # A denied lookup is not reported as an allowed one.
    assert "com.apple.secret" not in exposure.allowed_lookups
    assert exposure.sandbox_profiles == ["DaemonA/daemon.sb"]


def test_launchd_mach_services_and_install_path_set_public_tier(tmp_path):
    _write(
        str(tmp_path / "Pub" / "launchd.plist"),
        "<plist><dict><key>MachServices</key><dict>"
        "<key>com.apple.AudioAccessoryKit</key><true/></dict></dict></plist>",
    )
    _write(
        str(tmp_path / "Pub" / "Pub.xcconfig"),
        "INSTALL_PATH = /System/Library/Frameworks/AudioAccessoryKit.framework\n",
    )
    index = discover_service_exposure(str(tmp_path))
    exposure = index.components["Pub"]
    assert "com.apple.AudioAccessoryKit" in exposure.mach_services
    assert exposure.tier == TIER_PUBLIC
    assert "public API" in exposure.brief()


def test_private_framework_install_path_sets_spi_tier(tmp_path):
    _write(
        str(tmp_path / "Priv" / "Priv.xcconfig"),
        "INSTALL_PATH = $(SYSTEM_LIBRARY_DIR)/PrivateFrameworks/Foo.framework\n",
    )
    index = discover_service_exposure(str(tmp_path))
    assert index.components["Priv"].tier == TIER_PRIVATE_SPI


def test_brief_for_file_maps_to_component(tmp_path):
    _write(
        str(tmp_path / "Pub" / "Pub.xcconfig"),
        "INSTALL_PATH = /System/Library/Frameworks/Pub.framework\n",
    )
    index = discover_service_exposure(str(tmp_path))
    assert "public API" in index.brief_for_file("Pub/Source/Server.m")
    # A file in a component with no evidence gets the UNKNOWN brief, never an error.
    assert "UNKNOWN" in index.brief_for_file("Unseen/Other.m")


def test_unknown_when_no_evidence():
    exposure = ServiceExposure(component="X")
    assert exposure.tier == TIER_UNKNOWN
    assert "UNKNOWN" in exposure.brief()


def test_brief_for_locations_uses_first_usable_file():
    index = ServiceExposureIndex(
        {"Pub": ServiceExposure(component="Pub", tier=TIER_PUBLIC)}
    )
    brief = index.brief_for_locations([{"file_path": ""}, {"file_path": "Pub/a.m"}])
    assert "public API" in brief


def test_nested_public_framework_outranks_parent_daemon(tmp_path):
    # A private daemon directory that also contains a public-framework subdirectory.
    _write(
        str(tmp_path / "daemon" / "daemon.sb"),
        '(allow mach-lookup (global-name "com.apple.daemon.private"))\n',
    )
    _write(
        str(tmp_path / "daemon" / "Kit" / "Kit.xcconfig"),
        "INSTALL_PATH = /System/Library/Frameworks/Kit.framework\n",
    )
    index = discover_service_exposure(str(tmp_path))

    # A source file inside the public framework resolves to PUBLIC, not the daemon's SPI.
    kit_brief = index.brief_for_file("daemon/Kit/Server.m")
    assert "public API" in kit_brief
    # It still sees the daemon-wide sandbox context (service names unioned across the daemon).
    assert "com.apple.daemon.private" in kit_brief

    # A source file elsewhere in the daemon (no nested public evidence) stays non-public.
    other_brief = index.brief_for_file("daemon/Other/Worker.m")
    assert "public API" not in other_brief


def test_top_level_file_resolves_without_error(tmp_path):
    _write(str(tmp_path / "Pub" / "Pub.xcconfig"),
           "INSTALL_PATH = /System/Library/Frameworks/Pub.framework\n")
    index = discover_service_exposure(str(tmp_path))
    # A repo-root file belongs to no component; UNKNOWN, no exception.
    assert "UNKNOWN" in index.brief_for_file("README.md")


def test_discovery_is_fault_tolerant_on_bad_tree(tmp_path, monkeypatch):
    # Force the walk to blow up; discovery must swallow it and return an empty index.
    import hindsight.analyzers.data_flow.service_exposure as mod

    def _boom(_repo):
        raise OSError("walk failed")

    monkeypatch.setattr(mod, "_walk_candidate_files", _boom)
    index = discover_service_exposure(str(tmp_path))
    assert index.is_empty()
    # A query against the empty index still returns a usable UNKNOWN paragraph.
    assert "UNKNOWN" in index.brief_for_file("Anything/x.m")


def test_discovery_skips_unreadable_file_but_keeps_going(tmp_path, monkeypatch):
    _write(
        str(tmp_path / "Good" / "good.sb"),
        '(allow mach-lookup (global-name "com.apple.good"))\n',
    )
    _write(str(tmp_path / "Bad" / "bad.sb"), "(allow mach-lookup (global-name \"com.apple.bad\"))\n")

    import hindsight.analyzers.data_flow.service_exposure as mod

    real_read = mod._read_text

    def _selective_read(abs_file):
        if abs_file.endswith("bad.sb"):
            raise OSError("permission denied")
        return real_read(abs_file)

    monkeypatch.setattr(mod, "_read_text", _selective_read)
    index = discover_service_exposure(str(tmp_path))
    # The good profile was ingested despite the bad one failing.
    assert "com.apple.good" in index.components["Good"].allowed_lookups
    assert "Bad" not in index.components or not index.components["Bad"].allowed_lookups
