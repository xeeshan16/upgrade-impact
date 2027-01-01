"""Which import names each bumped PyPI package gets: from its wheels, or guessed.

For every PyPI package in a TSV of Dependabot titles (``<PR URL>\\t<title>``, as
``scripts/range_scan.py`` reads) and/or the labelled cases (``data/cases.jsonl``),
compares the names used before wheels were read (the hand-checked table, else a
guess from the project name) with the names read from the wheels of the bump's
versions (the newest release's when the title gives none), and counts:

* ``same``: the same names;
* ``missed entirely``: none of the wheel's names was covered by the old names, so
  the old lookup found no usage of the package at all;
* ``missed some``: some of the wheel's names were not covered (``torch`` installs
  ``functorch`` too);
* ``narrower``: the wheel drops guessed names that the package does not install;
* ``no modules``: the wheel installs no module (fastmcp 4 only depends on the
  distribution that does); the old names are still used;
* ``no wheel``: no wheel for those versions, the old names are still used;
* ``not on PyPI``: other ecosystems' packages that "requirement" titles also name.

An old name covers a wheel name when they are equal or it is a dotted prefix of it
(``google`` covers ``google.protobuf``). No model and no code is read.

    uv run python scripts/import_name_scan.py --titles data/requirement-titles.tsv \\
      --cases data/cases.jsonl -v
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from packaging.utils import canonicalize_name

from upgrade_impact.bump import parse_title, parse_title_range
from upgrade_impact.import_names import resolve_import_names
from upgrade_impact.index.python import import_names_for
from upgrade_impact.models import Ecosystem
from upgrade_impact.sources.registry import RegistryClient, RegistryError


def covered(name: str, old: list[str]) -> bool:
    return any(name == o or name.startswith(o + ".") for o in old)


def classify(old: list[str], new: list[str], source: str, read: bool = False) -> str:
    if source == "absent":
        return "not on PyPI"
    if source != "wheel":
        return "no modules" if read else "no wheel"
    if set(old) == set(new):
        return "same"
    missing = [n for n in new if not covered(n, old)]
    if len(missing) == len(new):
        return "missed entirely"
    if missing:
        return "missed some"
    return "narrower"


def from_titles(path: Path) -> list[tuple[str, list[str | None]]]:
    found: list[tuple[str, list[str | None]]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        _, _, title = raw.partition("\t")
        if not title:
            continue
        ranged = parse_title_range(title)
        if ranged is not None:
            found.append((ranged[0], []))  # a range: read the newest release
            continue
        parsed = parse_title(title)
        if parsed is not None:
            found.append((parsed[0], [parsed[1], parsed[2]]))
    return found


def from_cases(path: Path) -> list[tuple[str, list[str | None]]]:
    found: list[tuple[str, list[str | None]]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        case = json.loads(raw)
        if case["ecosystem"] == "pypi":
            found.append((case["package"], [case["from_version"], case["to_version"]]))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--titles", type=Path, help="TSV of <PR URL>\\t<title>")
    parser.add_argument("--cases", type=Path, help="labelled cases (JSON lines)")
    parser.add_argument("-v", "--verbose", action="store_true", help="print every change")
    args = parser.parse_args(argv)

    registry = RegistryClient()
    try:
        for label, path, read in (
            ("titles", args.titles, from_titles),
            ("cases", args.cases, from_cases),
        ):
            if path is None:
                continue
            bumps = read(path)
            # One row per package: the first bump seen for it.
            first: dict[str, tuple[str, list[str | None]]] = {}
            for package, versions in bumps:
                first.setdefault(canonicalize_name(package), (package, versions))

            def one(
                item: tuple[str, list[str | None]],
            ) -> tuple[str, list[str], str, list[str], bool]:
                package, versions = item
                old = import_names_for(package)
                try:
                    registry.package(Ecosystem.PYPI, package)
                except RegistryError:
                    return package, old, "absent", old, False
                chosen = resolve_import_names(package, versions, registry)
                return package, old, chosen.source, chosen.names, bool(chosen.wheels)

            with ThreadPoolExecutor(max_workers=8) as pool:
                rows = list(pool.map(one, first.values()))
            by_package = {canonicalize_name(r[0]): classify(r[1], r[3], r[2], r[4]) for r in rows}
            packages = Counter(by_package.values())
            weighted = Counter(by_package[canonicalize_name(p)] for p, _ in bumps)
            print(f"{label}: {len(bumps)} bumps of {len(first)} packages ({path})")
            kinds = (
                "same",
                "missed entirely",
                "missed some",
                "narrower",
                "no modules",
                "no wheel",
                "not on PyPI",
            )
            for kind in kinds:
                print(f"  {kind:<16} {packages[kind]:>4} packages  {weighted[kind]:>4} bumps")
            if args.verbose:
                for package, old, source, new, got in sorted(rows, key=lambda r: r[0].lower()):
                    kind = classify(old, new, source, got)
                    if kind not in ("same", "not on PyPI"):
                        print(f"    {kind:<16} {package}: {', '.join(old)} -> {', '.join(new)}")
    finally:
        registry.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
