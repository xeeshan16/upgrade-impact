"""What a package lets you import, read from its published package.json.

Release notes rarely say that a deep import stopped working. react-ace 15.0.0
added an ``exports`` field that lists only ``.`` and ``./package.json``, so
``import ace from "react-ace/lib/ace"`` no longer resolves in Node, webpack 5,
Vite, esbuild or Jest 28+, and its notes never mention it. The registry has
the answer: every version's package.json, including ``exports``, ``type`` and
``main``. Comparing the start and end versions gives two deterministic checks
against the module paths the code actually loads:

* **A module path that is no longer exported.** The path was importable in the
  start version (no ``exports`` field, so any file was, or the map exported
  it) and the end version's map does not export it, or maps it to ``null``.
  Every import, ``require``, dynamic ``import()``, re-export and test mock of
  that path is affected. A TypeScript type-only import is "possible": it is
  erased at run time, but type checking with ``node16`` or ``bundler``
  resolution fails.
* **CommonJS dropped.** The path could be ``require()``d in the start version
  and resolves only to an ES module in the end version. Node 20.19+ and
  22.12+ can ``require()`` a synchronous ES module, so ``require()`` calls are
  "possible", or affected when the project declares a Node floor below those.

A third check needs the files themselves. When a deep import is allowed in
both versions (no ``exports`` field, or a ``*`` pattern or folder key that
covers it), the map says nothing about whether the file is still there. antd
5.0.0 has no ``exports`` field and no longer ships ``dist/antd.css``, so every
``import "antd/dist/antd.css"`` fails to build. For those imports only, the
two versions' tarballs are listed (never extracted) and compared:

* **A file the package no longer ships.** The import resolves to a file in the
  start version's tarball (with the extensions and ``index`` files Node,
  bundlers and TypeScript try) and to nothing in the end version's.

All three checks only ever add findings with their reason; they cannot clear a
claim the notes made. They need the registry's manifests (npm only); without
them nothing is checked.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from upgrade_impact.models import (
    Claim,
    ClaimKind,
    ClaimResult,
    ClaimStatus,
    Match,
    MatchStrength,
    PublishedManifest,
    ReleaseNotes,
    Usage,
    UsageKind,
)
from upgrade_impact.runtime import Floor

SOURCE = "package.json"
FILES_SOURCE = "tarball"

# The conditions Node matches for ``require()``, besides the target's own order.
_REQUIRE_CONDITIONS = frozenset({"require", "node", "node-addons", "default"})
# Node versions that can require() a synchronous ES module without a flag.
_REQUIRE_ESM = ((20, 19), (22, 12))
# What an import without an extension can resolve to: Node's own list, then what
# webpack, Vite, esbuild and TypeScript add. Generous on purpose: a path counts as
# shipped if any of them would find it, so only a path none of them finds is reported.
_EXTENSIONS = (
    ".js",
    ".json",
    ".node",
    ".mjs",
    ".cjs",
    ".jsx",
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".d.ts",
    ".d.mts",
    ".d.cts",
)


@dataclass(frozen=True, slots=True)
class PackageFiles:
    """The files the bump's start and end versions ship (from their tarballs)."""

    start: frozenset[str]
    end: frozenset[str]


def subpath_of(module: str, package: str) -> str | None:
    """``react-ace/lib/ace`` -> ``./lib/ace``; ``react-ace`` -> ``.``; another
    package -> ``None``."""
    if module == package:
        return "."
    if module.startswith(f"{package}/"):
        return f"./{module[len(package) + 1 :]}"
    return None


def _subpath_map(exports: Any) -> dict[str, Any]:
    """The ``exports`` field as a subpath map (``"./x"`` keys)."""
    if isinstance(exports, dict) and any(str(k).startswith(".") for k in exports):
        return {str(k): v for k, v in exports.items() if str(k).startswith(".")}
    # A string, an array or a conditions object is sugar for the main entry only.
    return {".": exports}


def _substitute(value: Any, star: str) -> Any:
    if isinstance(value, str):
        return value.replace("*", star)
    if isinstance(value, list):
        return [_substitute(v, star) for v in value]
    if isinstance(value, dict):
        return {k: _substitute(v, star) for k, v in value.items()}
    return value


def _append(value: Any, rest: str) -> Any:
    """A deprecated folder mapping's target (``"./scss/"``) with the rest of the
    subpath appended, as Node resolves it."""
    if isinstance(value, str):
        return value + rest if value.endswith("/") else value
    if isinstance(value, list):
        return [_append(v, rest) for v in value]
    if isinstance(value, dict):
        return {k: _append(v, rest) for k, v in value.items()}
    return value


def _lookup(exports: Any, subpath: str) -> tuple[bool, Any]:
    """Whether a key of the map covers ``subpath``, and its target (with ``*``
    substituted). The most specific pattern wins, as in Node's resolver."""
    mapping = _subpath_map(exports)
    if subpath in mapping and "*" not in subpath:
        return True, mapping[subpath]
    best: tuple[tuple[int, int], Any] | None = None
    for key, value in mapping.items():
        if "*" in key:
            prefix, _, suffix = key.partition("*")
            if (
                subpath.startswith(prefix)
                and subpath != prefix
                and subpath.endswith(suffix)
                and len(subpath) >= len(key)
            ):
                star = subpath[len(prefix) : len(subpath) - len(suffix)]
                rank = (len(prefix), len(key))
                if best is None or rank > best[0]:
                    best = (rank, _substitute(value, star))
        elif key.endswith("/") and subpath.startswith(key):  # deprecated folder mapping
            rank = (len(key), len(key))
            if best is None or rank > best[0]:
                best = (rank, _append(value, subpath[len(key) :]))
    if best is None:
        return False, None
    return True, best[1]


def _targets(value: Any, conditions: frozenset[str] | None) -> list[str]:
    """The file paths a target can resolve to: all of them (``conditions`` is
    ``None``), or the one Node picks for ``conditions``."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            found = _targets(item, conditions)
            if found and conditions is not None:
                return found
            out.extend(found)
        return out
    if isinstance(value, dict):
        if conditions is None:
            return [t for v in value.values() for t in _targets(v, None)]
        for key, item in value.items():
            if key in conditions:
                found = _targets(item, conditions)
                if found:
                    return found
        return []
    return []


def exported(manifest: PublishedManifest, subpath: str) -> bool:
    """Whether ``subpath`` can be imported from this version at all."""
    if manifest.exports is None:
        return True  # no exports field: every file in the package is reachable
    found, value = _lookup(manifest.exports, subpath)
    return found and bool(_targets(value, None))


def _bare(subpath: str) -> str:
    """``./dist/x.css?inline`` -> ``./dist/x.css``: bundler queries are not part of the file."""
    return subpath.split("?", 1)[0].split("#", 1)[0]


def _candidates(manifest: PublishedManifest, subpath: str) -> list[str]:
    """The package-relative paths ``subpath`` can load in this version."""
    if manifest.exports is None:
        return [_bare(subpath)[2:]]
    found, value = _lookup(manifest.exports, _bare(subpath))
    if not found:
        return []
    return [t[2:] if t.startswith("./") else t for t in _targets(value, None)]


def _resolves(files: frozenset[str], path: str) -> bool:
    path = path.strip("/")
    if not path:
        return False
    if path in files or any(path + ext in files for ext in _EXTENSIONS):
        return True
    # A folder: its own package.json, or an index file.
    if f"{path}/package.json" in files:
        return True
    return any(f"{path}/index{ext}" in files for ext in _EXTENSIONS)


def ships(files: frozenset[str], manifest: PublishedManifest, subpath: str) -> bool:
    """Whether this version's tarball has a file ``subpath`` resolves to."""
    return any(_resolves(files, path) for path in _candidates(manifest, subpath))


def needs_file_lists(notes: ReleaseNotes, usages: Iterable[Usage], package: str) -> list[str]:
    """The deep imports only the tarballs can judge: allowed by both versions'
    ``exports`` (or by the lack of one), so the map comparison has nothing to say.
    Empty when there are no manifests, so nothing is downloaded."""
    if len(notes.manifests) != 2:
        return []
    start, end = notes.manifests
    return [
        module
        for module, (sub, _) in sorted(_modules(usages, package).items())
        if sub != "." and exported(start, _bare(sub)) and exported(end, _bare(sub))
    ]


def _is_commonjs(path: str, package_type: str | None) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    if name.endswith((".cjs", ".cts", ".json", ".node")):
        return True
    if name.endswith((".mjs", ".mts")):
        return False
    return package_type != "module"


def requirable(manifest: PublishedManifest, subpath: str) -> bool:
    """Whether ``require()`` of ``subpath`` loads a CommonJS module."""
    if manifest.exports is None:
        path = (manifest.main or "index.js") if subpath == "." else subpath[2:]
        return _is_commonjs(path, manifest.type)
    found, value = _lookup(manifest.exports, subpath)
    if not found:
        return False
    targets = _targets(value, _REQUIRE_CONDITIONS)
    return bool(targets) and _is_commonjs(targets[0], manifest.type)


def _floor_blocks_require(floor: Floor | None) -> bool:
    """True when the lowest Node the project names predates require() of an ES
    module. A CI, pin or image version names a release line (``20`` installs the
    newest 20.x), so only its major counts."""
    if floor is None or floor.runtime != "node":
        return False
    fill = 10**9 if floor.open_ended else 0
    version = (*floor.version, fill, fill)[:2]
    if version < _REQUIRE_ESM[0][0:2]:
        return True
    return (21, 0) <= version < _REQUIRE_ESM[1]


def _loads(usage: Usage) -> str:
    return {
        "require": "require()s",
        "dynamic": "import()s",
        "mock": "names",
        "export": "re-exports from",
        "type": "type-imports from",
    }.get(usage.import_style or "", "imports from")


def _modules(usages: Iterable[Usage], package: str) -> dict[str, tuple[str, list[Usage]]]:
    """Import usages by module path, each with its subpath in ``package``."""
    out: dict[str, tuple[str, list[Usage]]] = {}
    for usage in usages:
        if usage.kind != UsageKind.IMPORT or not usage.module:
            continue
        sub = subpath_of(usage.module, package)
        if sub is None:
            continue
        out.setdefault(usage.module, (sub, []))[1].append(usage)
    return out


def _status(matches: Sequence[Match]) -> ClaimStatus:
    if any(m.strength == MatchStrength.DIRECT for m in matches):
        return ClaimStatus.AFFECTED
    return ClaimStatus.POSSIBLE


def _import_match(usage: Usage, reason: str) -> Match:
    """A match on an import that fails to load; a type-only import is "possible"."""
    typed = usage.import_style == "type"
    return Match(
        usage=usage,
        strength=MatchStrength.SYMBOL if typed else MatchStrength.DIRECT,
        reason=reason + ("; type-only, so only type checking breaks" if typed else ""),
    )


def _require_matches(
    module: str, found: Sequence[Usage], end: PublishedManifest, floor: Floor | None
) -> list[Match]:
    out: list[Match] = []
    for usage in found:
        if usage.import_style != "require":
            continue
        if floor is not None and _floor_blocks_require(floor):
            lowest = ".".join(str(part) for part in floor.version)
            out.append(
                Match(
                    usage=usage,
                    strength=MatchStrength.DIRECT,
                    reason=(
                        f"require()s {module}, an ES module in {end.version}; the project "
                        f"{floor.says()}, and Node {lowest} cannot require() an ES module"
                    ),
                )
            )
        else:
            out.append(
                Match(
                    usage=usage,
                    strength=MatchStrength.SYMBOL,
                    reason=(
                        f"require()s {module}, an ES module in {end.version}; that works "
                        "only on Node 20.19+ or 22.12+, and not if it uses top-level await"
                    ),
                )
            )
    return out


def entry_point_results(
    notes: ReleaseNotes,
    usages: Sequence[Usage],
    package: str,
    floor: Floor | None = None,
    files: PackageFiles | None = None,
) -> list[ClaimResult]:
    """Findings from the published manifests of the bump's two versions, as claims
    whose source is ``package.json`` (no note lines), and, given the two tarballs'
    file lists, deep imports of files the end version no longer ships (source
    ``tarball``). Empty without manifests."""
    if len(notes.manifests) != 2:
        return []
    start, end = notes.manifests
    # kind -> (modules, matches): hidden by `exports`, now ES module only, file gone.
    found_by: dict[str, tuple[list[str], list[Match]]] = {
        "hidden": ([], []),
        "esm": ([], []),
        "gone": ([], []),
    }
    for module, (sub, found) in sorted(_modules(usages, package).items()):
        if exported(start, sub) and not exported(end, sub):
            kind = "hidden"
            matches = [
                _import_match(u, f"{_loads(u)} {module}, which {end.version} does not export")
                for u in found
            ]
        elif (
            files is not None
            and sub != "."
            and exported(end, _bare(sub))
            and ships(files.start, start, sub)
            and not ships(files.end, end, sub)
        ):
            kind = "gone"
            matches = [
                _import_match(
                    u,
                    f"{_loads(u)} {module}; {start.version} shipped that file, "
                    f"{end.version} does not",
                )
                for u in found
            ]
        elif exported(end, sub) and requirable(start, sub) and not requirable(end, sub):
            kind = "esm"
            matches = _require_matches(module, found, end, floor)
        else:
            continue
        if matches:
            found_by[kind][0].append(module)
            found_by[kind][1].extend(matches)

    summaries = {
        "hidden": lambda listed: (
            f"{package} {end.version}'s package.json `exports` no longer "
            f"exports {listed} (importable in {start.version})"
        ),
        "esm": lambda listed: (
            f"{package} {end.version} publishes {listed} "
            f"as an ES module only; {start.version} had a CommonJS build"
        ),
        "gone": lambda listed: (
            f"{package} {end.version} no longer ships {listed} (in the {start.version} package)"
        ),
    }
    results: list[ClaimResult] = []
    for kind in ("hidden", "esm", "gone"):
        modules, matches = found_by[kind]
        if not matches:
            continue
        results.append(
            ClaimResult(
                claim=Claim(
                    id=f"M{len(results) + 1}",
                    kind=ClaimKind.REMOVED,
                    summary=summaries[kind](_listed(modules, package)),
                    symbols=modules,
                    version=end.version,
                    verified=True,
                    source=FILES_SOURCE if kind == "gone" else SOURCE,
                ),
                status=_status(matches),
                matches=matches,
            )
        )
    return results


def _listed(modules: Sequence[str], package: str) -> str:
    def name(module: str) -> str:
        sub = subpath_of(module, package) or module
        return "its main entry" if sub == "." else f"`{sub}`"

    names = [name(m) for m in modules[:4]]
    more = f" and {len(modules) - 4} more" if len(modules) > 4 else ""
    return ", ".join(names) + more
