"""Who else in the dependency tree depends on the bumped package, read from lock files.

A bump PR changes the project's own range on a package. Other installed
packages may depend on the same package with their own ranges, and the lock
file records both those ranges and which copy each one got. This module reads
the four formats Dependabot and Renovate update for npm projects and returns,
for one package name, the copies that are installed and every installed
package that declares a dependency on it:

* ``package-lock.json`` / ``npm-shrinkwrap.json``, lockfileVersion 1 (nested
  ``dependencies`` with ``requires``) and 2/3 (the flat ``packages`` map,
  where npm's ``node_modules`` lookup tells which copy a dependent gets);
* ``yarn.lock`` for Yarn 1 (``# yarn lockfile v1``) and Yarn 2+ (a YAML
  subset with ``__metadata``), where each dependency descriptor names the
  entry that resolves it;
* ``pnpm-lock.yaml`` (lockfileVersion 5.x, 6.x and 9.x). pnpm records peer
  ranges but only the *resolved* version of ordinary dependencies; such a
  requirement carries ``declared=False`` and the version it resolved to.

The project's own manifests (the root and workspace packages) are not
dependents: their ranges are what the bump changes. Nothing here runs a
package manager or reads the network; a file that does not parse is skipped
with a warning.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)

NPM_LOCKFILES = ("package-lock.json", "npm-shrinkwrap.json")
YARN_LOCKFILE = "yarn.lock"
PNPM_LOCKFILE = "pnpm-lock.yaml"
LOCKFILES = (*NPM_LOCKFILES, YARN_LOCKFILE, PNPM_LOCKFILE)

MAX_LOCKFILES = 50
MAX_LOCKFILE_BYTES = 32 * 1024 * 1024
_SKIP_DIRS = frozenset({"node_modules", ".git", "bower_components", "vendor", "dist"})

_DEP_FIELDS = (
    ("dependencies", "dependency"),
    ("optionalDependencies", "optional"),
    ("peerDependencies", "peer"),
)


def _kind(base: str, package: str, optional_peers: set[str]) -> str:
    return "optional peer" if base == "peer" and package in optional_peers else base


@dataclass(frozen=True, slots=True)
class Requirement:
    """One installed package's dependency on the package of interest."""

    lockfile: str
    dependent: str
    dependent_version: str | None
    spec: str
    """The declared range, or (``declared=False``) the version it resolved to."""
    kind: str
    """``dependency``, ``optional``, ``peer`` or ``optional peer``."""
    resolved: str | None = None
    """The version of the package this dependent gets, when the lock file says."""
    line: int | None = None
    declared: bool = True


@dataclass(slots=True)
class LockedPackage:
    """What one lock file says about one package."""

    path: str
    format: str
    installed: list[str] = field(default_factory=list)
    requirements: list[Requirement] = field(default_factory=list)


def find_lockfiles(root: Path, limit: int = MAX_LOCKFILES) -> list[Path]:
    """Lock files under ``root`` (not in ``node_modules`` or vendored trees), the
    shallowest first, at most ``limit``."""
    found: list[Path] = []
    for path in root.rglob("*"):
        if path.name not in LOCKFILES or not path.is_file():
            continue
        rel = path.relative_to(root).parts
        if any(part in _SKIP_DIRS for part in rel[:-1]):
            continue
        found.append(path)
    found.sort(key=lambda p: (len(p.relative_to(root).parts), str(p)))
    return found[:limit]


def read_lockfile(path: Path, package: str, rel: str | None = None) -> LockedPackage | None:
    """``package`` in one lock file, or ``None`` when the file does not mention it
    (checked on the raw text first, so unrelated lock files are never parsed)."""
    rel = rel or path.name
    try:
        if path.stat().st_size > MAX_LOCKFILE_BYTES:
            log.warning("skipping %s: larger than %d bytes", rel, MAX_LOCKFILE_BYTES)
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        log.warning("could not read %s: %s", rel, exc)
        return None
    if package not in text:
        return None
    try:
        if path.name in NPM_LOCKFILES:
            return _npm(text, package, rel)
        if path.name == YARN_LOCKFILE:
            return _yarn(text, package, rel)
        return _pnpm(text, package, rel)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        log.warning("could not parse %s: %s", rel, exc)
        return None


# ---------------------------------------------------------------- npm


def _line_index(text: str) -> list[int]:
    starts = [0]
    starts.extend(m.end() for m in re.finditer("\n", text))
    return starts


def _line_at(starts: list[int], offset: int) -> int:
    lo, hi = 0, len(starts)
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if starts[mid] <= offset:
            lo = mid
        else:
            hi = mid
    return lo + 1


def _name_from_key(key: str) -> str:
    return key.rsplit("node_modules/", 1)[-1]


def _npm(text: str, package: str, rel: str) -> LockedPackage:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    packages = data.get("packages")
    if isinstance(packages, dict) and packages:
        return _npm_packages(text, packages, package, rel)
    return _npm_v1(data.get("dependencies") or {}, package, rel)


def _npm_packages(text: str, packages: dict[str, Any], package: str, rel: str) -> LockedPackage:
    out = LockedPackage(rel, "npm")
    suffix = f"node_modules/{package}"
    versions: dict[str, str] = {}
    for key, entry in packages.items():
        if isinstance(entry, dict) and (key == suffix or key.endswith(f"/{suffix}")):
            version = entry.get("version")
            if isinstance(version, str) and not entry.get("link"):
                versions[key] = version
                out.installed.append(version)
    starts = _line_index(text)
    for key, entry in packages.items():
        if not isinstance(entry, dict) or "node_modules/" not in key or entry.get("link"):
            continue  # "" and workspace folders are the project's own manifests
        name = _name_from_key(key)
        if name == package:
            continue
        optional_peers = {
            k
            for k, v in (entry.get("peerDependenciesMeta") or {}).items()
            if isinstance(v, dict) and v.get("optional")
        }
        for field_name, base in _DEP_FIELDS:
            spec = (entry.get(field_name) or {}).get(package)
            if not isinstance(spec, str):
                continue
            kind = _kind(base, package, optional_peers)
            offset = text.find(f'"{key}": {{')
            out.requirements.append(
                Requirement(
                    lockfile=rel,
                    dependent=name,
                    dependent_version=entry.get("version"),
                    spec=spec,
                    kind=kind,
                    resolved=_npm_lookup(versions, key, package),
                    line=_line_at(starts, offset) if offset >= 0 else None,
                )
            )
    return out


def _npm_lookup(versions: dict[str, str], key: str, package: str) -> str | None:
    """The copy Node's resolution gives the package installed at ``key``: its own
    ``node_modules`` first, then each enclosing one up to the root."""
    base = key
    while True:
        candidate = f"{base}/node_modules/{package}" if base else f"node_modules/{package}"
        if candidate in versions:
            return versions[candidate]
        if not base:
            return None
        cut = base.rfind("/node_modules/")
        if cut >= 0:
            base = base[:cut]
        elif base.startswith("node_modules/"):
            base = ""
        else:  # a workspace folder: its own node_modules, then the root's
            base = ""


def _npm_v1(deps: dict[str, Any], package: str, rel: str) -> LockedPackage:
    out = LockedPackage(rel, "npm")

    def walk(level: dict[str, Any], scopes: list[dict[str, Any]]) -> None:
        chain = [level, *scopes]
        for name, entry in level.items():
            if not isinstance(entry, dict):
                continue
            if name == package and isinstance(entry.get("version"), str):
                out.installed.append(entry["version"])
            nested = entry.get("dependencies") or {}
            spec = (entry.get("requires") or {}).get(package)
            if name != package and isinstance(spec, str):
                resolved = None
                for scope in [nested, *chain]:
                    hit = scope.get(package)
                    if isinstance(hit, dict) and isinstance(hit.get("version"), str):
                        resolved = hit["version"]
                        break
                out.requirements.append(
                    Requirement(
                        lockfile=rel,
                        dependent=name,
                        dependent_version=entry.get("version"),
                        spec=spec,
                        kind="optional" if entry.get("optional") else "dependency",
                        resolved=resolved,
                    )
                )
            if isinstance(nested, dict) and nested:
                walk(nested, chain)

    walk(deps, [])
    return out


# ---------------------------------------------------------------- yarn


def _descriptor_name(descriptor: str) -> str:
    """``@scope/pkg@npm:^1.0.0`` -> ``@scope/pkg``."""
    at = descriptor.find("@", 1)
    return descriptor if at < 0 else descriptor[:at]


def _unquote(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


@dataclass(slots=True)
class _YarnEntry:
    descriptors: list[str]
    line: int
    version: str | None = None
    fields: dict[str, dict[str, str]] = field(default_factory=dict)
    section: str | None = None
    meta: str | None = None  # the package a peerDependenciesMeta block describes

    def add(self, indent: int, key: str, value: str) -> None:
        """One body line: a top-level field, or a key of the current map."""
        if indent <= 2:
            self.section = key if not value else None
            if key == "version" and value:
                self.version = value
        elif self.section == "peerDependenciesMeta":
            if indent == 4 and not value:
                self.meta = key
            elif self.meta and key == "optional":
                self.fields.setdefault(self.section, {})[self.meta] = value
        elif self.section is not None and value:
            self.fields.setdefault(self.section, {})[key] = value


def _yarn_entries(text: str) -> Iterator[_YarnEntry]:
    """Entries of a Yarn 1 or Yarn 2+ lock file (both are indentation blocks:
    a header of descriptors, then ``version`` and dependency maps)."""
    entry: _YarnEntry | None = None
    for number, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if indent == 0:
            if entry is not None:
                yield entry
            entry = None
            if line.endswith(":") and not line.startswith("__metadata"):
                header = line[:-1]
                entry = _YarnEntry([_unquote(d) for d in header.split(", ")], number)
            continue
        if entry is not None:
            entry.add(indent, *_yarn_pair(line))
    if entry is not None:
        yield entry


def _yarn_pair(line: str) -> tuple[str, str]:
    """``name "range"`` (Yarn 1) or ``name: range`` (Yarn 2+)."""
    if line.endswith(":"):
        return _unquote(line[:-1]), ""
    if line.startswith('"'):
        end = line.find('"', 1)
        key, rest = line[1:end], line[end + 1 :]
    else:
        key, _, rest = line.partition(" ")
        if key.endswith(":"):
            key = key[:-1]
    rest = rest.strip()
    rest = rest.removeprefix(":").strip()
    return key, _unquote(rest)


def _yarn(text: str, package: str, rel: str) -> LockedPackage:
    out = LockedPackage(rel, "yarn")
    entries = list(_yarn_entries(text))
    resolved_by: dict[str, str] = {}
    for entry in entries:
        for descriptor in entry.descriptors:
            if _descriptor_name(descriptor) == package and entry.version:
                resolved_by[descriptor] = entry.version
                range_part = descriptor[len(package) + 1 :]
                resolved_by.setdefault(
                    f"{package}@{range_part.removeprefix('npm:')}", entry.version
                )
        if (
            entry.version
            and any(_descriptor_name(d) == package for d in entry.descriptors)
            and not any("@workspace:" in d or "@link:" in d for d in entry.descriptors)
        ):
            out.installed.append(entry.version)
    for entry in entries:
        if any("@workspace:" in d for d in entry.descriptors):
            continue  # the project's own packages
        name = _descriptor_name(entry.descriptors[0])
        if name == package:
            continue
        optional_peers = {
            k for k, v in (entry.fields.get("peerDependenciesMeta") or {}).items() if v == "true"
        }
        for field_name, base in _DEP_FIELDS:
            spec = entry.fields.get(field_name, {}).get(package)
            if spec is None:
                continue
            kind = _kind(base, package, optional_peers)
            out.requirements.append(
                Requirement(
                    lockfile=rel,
                    dependent=name,
                    dependent_version=entry.version,
                    spec=spec.removeprefix("npm:"),
                    kind=kind,
                    # A peer is whatever the parent provides; a descriptor names its entry.
                    resolved=None
                    if base == "peer"
                    else resolved_by.get(f"{package}@{spec}")
                    or resolved_by.get(f"{package}@{spec.removeprefix('npm:')}"),
                    line=entry.line,
                )
            )
    return out


# ---------------------------------------------------------------- pnpm

_PEER_SUFFIX = re.compile(r"[(_].*$")


def _pnpm_key(key: str) -> tuple[str, str] | None:
    """A ``packages``/``snapshots`` key as (name, version): ``/pkg/1.2.3_x`` (v5),
    ``/pkg@1.2.3(x@1)`` (v6), ``pkg@1.2.3(x@1)`` (v9)."""
    key = key.strip("'\"").lstrip("/")
    peerless = key.split("(", 1)[0]
    at = peerless.find("@", 1)
    if at > 0:
        return peerless[:at], _PEER_SUFFIX.sub("", peerless[at + 1 :])
    # v5: name/version, the name possibly scoped
    parts = peerless.split("/")
    if len(parts) >= 2:
        return "/".join(parts[:-1]), _PEER_SUFFIX.sub("", parts[-1])
    return None


def _pnpm_version(value: Any) -> str | None:
    """A resolved dependency value: ``1.2.3``, ``1.2.3(peer@1)``, ``1.2.3_peer``
    or ``{version: ...}`` (importers in v6+). Links and aliases give ``None``."""
    if isinstance(value, dict):
        value = value.get("version")
    if not isinstance(value, str) or value.startswith(("link:", "file:")):
        return None
    if value.startswith("/") or ("@" in value.split("(", 1)[0] and not value[0].isdigit()):
        parsed = _pnpm_key(value)
        return parsed[1] if parsed else None
    return _PEER_SUFFIX.sub("", value) or None


def _load_yaml(text: str) -> Any:
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    try:
        # pnpm 10 may put its environment lock in a first document; the lock
        # itself is the document with importers or packages.
        documents = list(yaml.load_all(text, Loader=loader))
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML: {exc}") from exc
    for document in reversed(documents):
        if isinstance(document, dict) and ("importers" in document or "packages" in document):
            return document
    return documents[-1] if documents else None


def _pnpm_installed(data: dict[str, Any], package: str) -> list[str]:
    """Versions of ``package`` the importers (the project's packages) resolve, then
    any other copy in ``packages``."""
    installed: list[str] = []
    importers = data.get("importers") or {".": data}
    for importer in importers.values():
        if not isinstance(importer, dict):
            continue
        for section in ("dependencies", "devDependencies", "optionalDependencies"):
            version = _pnpm_version((importer.get(section) or {}).get(package))
            if version and version not in installed:
                installed.append(version)
    for key in data.get("packages") or {}:
        parsed = _pnpm_key(str(key))
        if parsed and parsed[0] == package and parsed[1] not in installed:
            installed.append(parsed[1])
    return installed


@dataclass(slots=True)
class _PnpmLock:
    text: str
    rel: str
    package: str
    packages: dict[str, Any]
    snapshots: dict[str, Any]
    starts: list[int] = field(default_factory=list)

    def line(self, key: str) -> int | None:
        offset = self.text.find(f"\n  {key}:")
        if offset < 0:
            offset = self.text.find(f"\n  '{key}':")
        return _line_at(self.starts, offset + 1) if offset >= 0 else None

    def requirements(self, key: str, entry: dict[str, Any], *, snapshot: bool) -> list[Requirement]:
        parsed = _pnpm_key(key)
        if not parsed or parsed[0] == self.package:
            return []
        name, version = parsed
        if snapshot:
            # v9 keeps peer ranges on the package entry and resolutions here.
            base = self.packages.get(key.split("(", 1)[0]) or {}
            if isinstance(base, dict) and self.package in (base.get("peerDependencies") or {}):
                return []
        peer = (entry.get("peerDependencies") or {}).get(self.package)
        if isinstance(peer, str):
            meta = (entry.get("peerDependenciesMeta") or {}).get(self.package) or {}
            got = _pnpm_version((entry.get("dependencies") or {}).get(self.package))
            return [
                Requirement(
                    lockfile=self.rel,
                    dependent=name,
                    dependent_version=version,
                    spec=peer,
                    kind="optional peer" if meta.get("optional") else "peer",
                    resolved=got or _snapshot_dep(self.snapshots, key, self.package),
                    line=self.line(key),
                )
            ]
        out = []
        for field_name, kind in (
            ("dependencies", "dependency"),
            ("optionalDependencies", "optional"),
        ):
            got = _pnpm_version((entry.get(field_name) or {}).get(self.package))
            if got is not None:
                out.append(
                    Requirement(
                        lockfile=self.rel,
                        dependent=name,
                        dependent_version=version,
                        spec=got,
                        kind=kind,
                        resolved=got,
                        line=self.line(key),
                        declared=False,
                    )
                )
        return out


def _pnpm(text: str, package: str, rel: str) -> LockedPackage:
    data = _load_yaml(text)
    if not isinstance(data, dict):
        raise ValueError("not a YAML mapping")
    out = LockedPackage(rel, "pnpm", installed=_pnpm_installed(data, package))
    lock = _PnpmLock(
        text,
        rel,
        package,
        data.get("packages") or {},
        data.get("snapshots") or {},
        _line_index(text),
    )
    for source, snapshot in ((lock.packages, False), (lock.snapshots, True)):
        for key, entry in source.items():
            if isinstance(entry, dict):
                out.requirements.extend(lock.requirements(str(key), entry, snapshot=snapshot))
    return _dedupe(out)


def _snapshot_dep(snapshots: dict[str, Any], key: Any, package: str) -> str | None:
    for skey, entry in snapshots.items():
        if str(skey).split("(", 1)[0] == str(key) and isinstance(entry, dict):
            got = _pnpm_version((entry.get("dependencies") or {}).get(package))
            if got:
                return got
    return None


def _dedupe(locked: LockedPackage) -> LockedPackage:
    seen: set[tuple[str, str | None, str, str]] = set()
    unique: list[Requirement] = []
    for req in locked.requirements:
        key = (req.dependent, req.dependent_version, req.spec, req.kind)
        if key not in seen:
            seen.add(key)
            unique.append(req)
    locked.requirements = unique
    return locked


def read_all(root: Path, package: str, paths: Iterable[Path] | None = None) -> list[LockedPackage]:
    """``package`` in every lock file under ``root`` that mentions it."""
    out: list[LockedPackage] = []
    for path in paths if paths is not None else find_lockfiles(root):
        rel = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
        locked = read_lockfile(path, package, rel)
        if locked is not None and (locked.installed or locked.requirements):
            out.append(locked)
    return out
