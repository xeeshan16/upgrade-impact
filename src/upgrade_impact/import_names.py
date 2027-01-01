"""Decide which names a Python package is imported by, and say how it was decided.

In order: names the user passed (``--import-name``), the top-level modules of the
wheels of both versions of the bump (a rename between them is a break, and code on
the old version imports the old name), the hand-checked table, and last a guess
from the project name. A guess is reported, because a wrong one finds no usage and
the bump then reads as "no impact".
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from upgrade_impact.index.python import KNOWN_IMPORT_NAMES, import_names_for
from upgrade_impact.models import Ecosystem
from upgrade_impact.sources.registry import PackageInfo, RegistryClient, RegistryError

log = logging.getLogger(__name__)


@dataclass(slots=True)
class ImportNames:
    names: list[str]
    source: str
    """option, wheel, table or guess."""
    wheels: list[str] = field(default_factory=list)
    """The versions whose wheel was read (the newest release's when no version is
    given, as for a usage lookup with no bump)."""
    warnings: list[str] = field(default_factory=list)


def wheel_url(info: PackageInfo, version: str) -> str | None:
    """The wheel of ``version``, which may be written shorter than PyPI's key
    (a title's ``6.33`` is release ``6.33.0``)."""
    if version in info.wheels:
        return info.wheels[version]
    try:
        wanted = Version(version)
    except InvalidVersion:
        return None
    for raw, url in info.wheels.items():
        try:
            if Version(raw) == wanted:
                return url
        except InvalidVersion:
            continue
    return None


def newest_wheel_version(info: PackageInfo) -> str | None:
    """The newest final release that has a wheel (for lookups with no bump)."""
    best: tuple[Version, str] | None = None
    for raw in info.wheels:
        if raw in info.unavailable:
            continue
        try:
            version = Version(raw)
        except InvalidVersion:
            continue
        if version.is_prerelease or version.is_devrelease:
            continue
        if best is None or version > best[0]:
            best = (version, raw)
    return best[1] if best else None


def resolve_import_names(
    package: str,
    versions: Iterable[str | None],
    registry: RegistryClient | None,
    given: list[str] | None = None,
) -> ImportNames:
    if given:
        return ImportNames(list(dict.fromkeys(given)), "option")
    canonical = canonicalize_name(package)
    known = KNOWN_IMPORT_NAMES.get(canonical)
    warnings: list[str] = []
    found: list[str] = []
    read: list[str] = []
    wanted = [v for v in dict.fromkeys(versions) if v]
    if registry is not None:
        try:
            info = registry.package(Ecosystem.PYPI, package)
            if not wanted and (newest := newest_wheel_version(info)):
                wanted = [newest]
            for version in wanted:
                url = wheel_url(info, version)
                if url is None:
                    continue
                try:
                    names = registry.wheel_import_names(url)
                except RegistryError as exc:
                    log.info("wheel of %s %s not read: %s", package, version, exc)
                    warnings.append(
                        f"could not read the file list of {package} {version}'s wheel "
                        f"({exc}); import names not taken from it"
                    )
                    continue
                read.append(version)
                found.extend(n for n in names if n not in found)
        except RegistryError as exc:
            log.info("PyPI document of %s not read: %s", package, exc)
    if found:
        extra = [n for n in known or [] if n not in found]
        return ImportNames([*found, *extra], "wheel", read, warnings)
    if known:
        return ImportNames(list(known), "table", read, warnings)
    guessed = import_names_for(package)
    why = (
        "its wheel installs no modules (a package that only depends on others?)"
        if read
        else "no wheel was read"
    )
    warnings.append(
        f"import names of {package} guessed from its name ({', '.join(guessed)}): {why}; "
        "pass --import-name if the code imports it under another name"
    )
    return ImportNames(guessed, "guess", read, warnings)
