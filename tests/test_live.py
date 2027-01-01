"""Tests against the real services. Skipped unless the matching variable is set.

``UPGRADE_IMPACT_LIVE=1``: PyPI and raw.githubusercontent.com (no token needed).
``UPGRADE_IMPACT_LIVE_GITHUB=1``: also the GitHub API (set ``GITHUB_TOKEN``); CI runs these.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from upgrade_impact.bump import resolve_bumps
from upgrade_impact.config import Settings
from upgrade_impact.models import Bump, Ecosystem
from upgrade_impact.notes import collect_notes
from upgrade_impact.pipeline import run_check, target_from_pr
from upgrade_impact.providers.fake import FakeChat
from upgrade_impact.ranges import resolve_ranges
from upgrade_impact.sources.github import GitHubClient, parse_pr_url, token_from_env
from upgrade_impact.sources.registry import RegistryClient

live = pytest.mark.skipif(
    not (os.environ.get("UPGRADE_IMPACT_LIVE") or os.environ.get("UPGRADE_IMPACT_LIVE_GITHUB")),
    reason="UPGRADE_IMPACT_LIVE not set",
)
live_github = pytest.mark.skipif(
    not os.environ.get("UPGRADE_IMPACT_LIVE_GITHUB"), reason="UPGRADE_IMPACT_LIVE_GITHUB not set"
)


@pytest.mark.live
@live
def test_httpx_notes_from_the_real_changelog() -> None:
    registry, github = RegistryClient(), GitHubClient(token=token_from_env(os.environ))
    info = registry.package(Ecosystem.PYPI, "httpx")
    bump = Bump(
        ecosystem=Ecosystem.PYPI,
        package="httpx",
        from_version="0.27.0",
        to_version="0.28.1",
        source="flags",
    )
    notes = collect_notes(bump, info, github)
    assert {"0.28.0", "0.28.1"} <= set(notes.versions)
    assert any("`proxies` argument" in line.text for line in notes.lines)


# A merged Dependabot PR in a public repository: httpx 0.27 -> 0.28.1.
DEMO_PR = "https://github.com/cereja-project/govbr_auth/pull/53"


@pytest.mark.live
@live_github
def test_check_a_real_dependabot_pr(tmp_path: Path) -> None:
    ref = parse_pr_url(DEMO_PR)
    assert ref is not None
    github = GitHubClient(token=token_from_env(os.environ))
    registry = RegistryClient()
    target = target_from_pr(ref, github, None)
    [bump] = target.bumps
    assert (bump.package.lower(), bump.to_version) == ("httpx", "0.28.1")
    report = run_check(
        target,
        chat=FakeChat(),
        registry=registry,
        github=github,
        settings=Settings(cache_dir=str(tmp_path)),
        env={},
    )
    [result] = report.bumps
    assert "0.28.0" in result.notes_versions
    assert result.index.files_importing > 0
    assert result.results, "the fake extractor should find the removals in the 0.28.0 notes"


@pytest.mark.live
@live
def test_ranges_read_from_the_real_pypi() -> None:
    registry = RegistryClient()
    title = "chore(deps): update pytest requirement from <9.0.0,>=8.3.0 to >=8.3.0,<10.0.0"
    [bump] = resolve_ranges(resolve_bumps(title=title, ecosystem=Ecosystem.PYPI), registry.package)
    assert bump.from_version is not None
    assert bump.from_version.startswith("8.")
    assert bump.to_version.startswith("9.")


# pypa/pip-audit widens its cyclonedx-python-lib range for every major: this one
# moved `>=5,<11` to `>=5,<12`, which used to read as 5 -> 5.
WIDENED_PR = "https://github.com/pypa/pip-audit/pull/920"


@pytest.mark.live
@live_github
def test_check_a_real_widened_range_pr(tmp_path: Path) -> None:
    ref = parse_pr_url(WIDENED_PR)
    assert ref is not None
    github = GitHubClient(token=token_from_env(os.environ))
    target = target_from_pr(ref, github, None)
    [bump] = target.bumps
    assert bump.package == "cyclonedx-python-lib"
    assert bump.to_spec is not None
    assert bump.is_range
    report = run_check(
        target,
        chat=None,
        registry=RegistryClient(),
        github=github,
        settings=Settings(cache_dir=str(tmp_path)),
        env={},
    )
    [result] = report.bumps
    assert result.bump.from_version is not None
    assert result.bump.from_version.startswith("10.")
    assert result.bump.to_version.startswith("11.")
    assert result.bump.resolution is not None
    assert any(v.startswith("11.0") for v in result.notes_versions), result.notes_versions
    assert result.index.files_importing > 0


@pytest.mark.live
@live
def test_import_names_from_real_wheels(tmp_path: Path) -> None:
    """Project names that the old guess got wrong, read from their wheels on PyPI
    (only the zip directory is fetched). None of them is in the hand-checked table."""
    from upgrade_impact.import_names import resolve_import_names
    from upgrade_impact.index.python import KNOWN_IMPORT_NAMES

    registry = RegistryClient(cache_dir=tmp_path)
    expected = {
        ("markdown-it-py", "4.0.0"): "markdown_it",
        ("pytest-xdist", "3.6.1"): "xdist",
        ("types-PyYAML", "6.0.12.20240917"): "yaml",
        ("protobuf", "6.33"): "google.protobuf",  # written short, as titles do
    }
    for (package, version), name in expected.items():
        assert package.lower() not in KNOWN_IMPORT_NAMES or package == "protobuf"
        chosen = resolve_import_names(package, [version], registry)
        assert chosen.source == "wheel", (package, chosen.warnings)
        assert name in chosen.names, (package, chosen.names)
