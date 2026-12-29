from __future__ import annotations

import pytest

from upgrade_impact.models import Bump, Ecosystem
from upgrade_impact.ranges import newest_allowed, resolve_range, resolve_ranges
from upgrade_impact.sources.registry import PackageInfo, RegistryError

# pytest's real release line around the 9.0 major (subset), with a pre-release.
PYTEST = [
    "8.0.0",
    "8.3.5",
    "8.4.0",
    "8.4.1",
    "8.4.2",
    "9.0.0rc1",
    "9.0.0",
    "9.1.0",
    "9.2.0",
    "10.0.0.dev1",
]


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("<9,>=8", "8.4.2"),
        (">=8,<10", "9.2.0"),
        ("<10, >=8", "9.2.0"),
        ("<9", "8.4.2"),
        ("==8.3.*", "8.3.5"),
        ("<=9.0.0", "9.0.0"),
        (">=9.0.0rc1,<=9.0.0rc1", "9.0.0rc1"),  # a range that names a pre-release
        (">=9.0.0rc1,<9.0.0", None),  # PEP 440: "<9.0.0" excludes 9.0.0rc1
        (">=11", None),
        ("not a spec", None),
    ],
)
def test_newest_allowed_pypi(spec: str, expected: str | None) -> None:
    assert newest_allowed(spec, Ecosystem.PYPI, PYTEST) == expected


def test_yanked_and_deprecated_versions_are_skipped() -> None:
    assert newest_allowed("<10,>=8", Ecosystem.PYPI, PYTEST, {"9.2.0"}) == "9.1.0"
    versions = ["2.9.0", "3.0.0", "3.1.0-beta.1", "3.1.0"]
    assert newest_allowed("<4", Ecosystem.NPM, versions) == "3.1.0"
    assert newest_allowed("<4", Ecosystem.NPM, versions, {"3.1.0"}) == "3.0.0"
    assert newest_allowed("^2 || ^3", Ecosystem.NPM, versions, {"3.1.0"}) == "3.0.0"
    # npm still installs a deprecated version when nothing else fits.
    assert newest_allowed(">=3.1.0 <4", Ecosystem.NPM, versions, {"3.1.0"}) == "3.1.0"
    assert newest_allowed("workspace:*", Ecosystem.NPM, versions) is None


def _bump(from_spec: str | None, to_spec: str, from_v: str | None, to_v: str) -> Bump:
    return Bump(
        ecosystem=Ecosystem.PYPI,
        package="pytest",
        from_version=from_v,
        to_version=to_v,
        source="manifest-diff",
        from_spec=from_spec,
        to_spec=to_spec,
    )


INFO = PackageInfo(ecosystem=Ecosystem.PYPI, name="pytest", versions=PYTEST)


def test_a_widened_range_reads_the_newest_release_on_each_side() -> None:
    bump = resolve_range(_bump("<9,>=8", ">=8,<10", "8", "8"), INFO)
    assert (bump.from_version, bump.to_version) == ("8.4.2", "9.2.0")
    assert bump.resolution == (
        "newest releases the ranges allow: `<9,>=8` allows 8.4.2 at most, `>=8,<10` allows 9.2.0"
    )
    assert not bump.is_range
    assert bump.label == "pytest 8.4.2 -> 9.2.0 (pypi)"


def test_an_upper_bound_only() -> None:
    bump = resolve_range(_bump("<9", "<10", None, "10"), INFO)
    assert (bump.from_version, bump.to_version) == ("8.4.2", "9.2.0")


def test_sides_that_cannot_be_read() -> None:
    nothing = resolve_range(_bump("<9,>=8", ">=11,<12", "8", "11"), INFO)
    assert (nothing.from_version, nothing.to_version) == ("8", "11")
    assert (
        nothing.resolution
        == "no pypi release of pytest fits `>=11,<12`; kept 11 from the requirement"
    )
    same = resolve_range(_bump("<9,>=8", "<9.0.0rc1,>=8", "8", "8"), INFO)
    assert (same.from_version, same.to_version) == ("8.4.2", "8.4.2")
    assert same.resolution is not None
    assert same.resolution.endswith("(the new range lets in no newer release yet)")
    old_empty = resolve_range(_bump("<8", ">=8,<9", None, "8"), INFO)
    assert (old_empty.from_version, old_empty.to_version) == (None, "8.4.2")
    assert old_empty.resolution is not None
    assert "no release fits `<8`" in old_empty.resolution


def test_resolve_ranges_reads_the_registry_only_for_ranges() -> None:
    plain = Bump(
        ecosystem=Ecosystem.PYPI,
        package="httpx",
        from_version="0.27.0",
        to_version="0.28.1",
        source="title",
    )
    ranged = _bump("<9,>=8", ">=8,<10", "8", "8")
    asked: list[str] = []

    def package(ecosystem: Ecosystem, name: str) -> PackageInfo:
        asked.append(name)
        return INFO

    out = resolve_ranges([plain, ranged], package)
    assert asked == ["pytest"]
    assert out[0] is plain
    assert (out[1].from_version, out[1].to_version) == ("8.4.2", "9.2.0")
    # Already resolved: not read again.
    assert resolve_ranges(out, package)[1] is out[1]
    assert asked == ["pytest"]

    def failing(ecosystem: Ecosystem, name: str) -> PackageInfo:
        raise RegistryError("GET https://pypi.org/pypi/pytest/json returned HTTP 503")

    [kept] = resolve_ranges([ranged], failing)
    assert (kept.from_version, kept.to_version) == ("8", "8")
    assert kept.resolution is not None
    assert kept.resolution.startswith("could not read `>=8,<10` from the registry")
