"""How Dependabot "requirement" titles are read: by lower bound, or as ranges.

Reads a TSV of ``<PR URL>\\t<title>`` lines (for example from GitHub's search
API, see ``--help``), and for every title reports which reading applies:

* ``ordinary``: the lower bound moves (``>=0.27`` to ``>=0.29.0``), read as before;
* ``range``: no lower bound, or the same one on both sides (``<2`` to ``<3``,
  ``<9,>=8`` to ``>=8,<10``); the versions are read from PyPI, and the line
  says whether the package was found and what each range allows;
* ``unparsed``: neither (other ecosystems' syntax such as ``~> 5`` or ``2``).

No model and no release notes; one PyPI request per range title.

    gh api -X GET search/issues -f per_page=100 -f sort=created \\
      -f q='"requirement from" in:title author:app/dependabot is:pr is:merged' \\
      --jq '.items[]|[.html_url,.title]|@tsv' > titles.tsv
    uv run python scripts/range_scan.py titles.tsv
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

from upgrade_impact.bump import parse_title, parse_title_range, range_bump
from upgrade_impact.models import Ecosystem
from upgrade_impact.ranges import resolve_ranges
from upgrade_impact.sources.registry import RegistryClient


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("titles", type=Path, help="TSV of <PR URL>\\t<title>")
    parser.add_argument("-v", "--verbose", action="store_true", help="print every title")
    args = parser.parse_args(argv)

    counts: Counter[str] = Counter()
    registry = RegistryClient()
    try:
        for raw in args.titles.read_text(encoding="utf-8").splitlines():
            url, _, title = raw.partition("\t")
            if not title:
                continue
            counts["titles"] += 1
            ranged = parse_title_range(title)
            if ranged is None:
                parsed = parse_title(title)
                kind = "ordinary" if parsed and parsed[1] != parsed[2] else "unparsed"
                counts[kind] += 1
                if args.verbose:
                    print(f"{kind:<9} {title}  {parsed}  {url}")
                continue
            counts["range"] += 1
            package, old, new = ranged
            bump = range_bump(Ecosystem.PYPI, package, old, new, source="title")
            if bump is None:
                counts["range: not PEP 440"] += 1
                continue
            counts[
                "range: upper bound only" if bump.from_version is None else "range: widened"
            ] += 1
            [resolved] = resolve_ranges([bump], registry.package)
            if resolved.resolution and resolved.resolution.startswith("newest"):
                outcome = "resolved"
            elif resolved.resolution and "could not read" in resolved.resolution:
                outcome = "not on PyPI"
            else:
                outcome = "nothing fits"
            counts[f"range: {outcome}"] += 1
            if (
                outcome == "resolved"
                and resolved.from_version
                and resolved.from_version == resolved.to_version
            ):
                counts["range: resolved, no newer release"] += 1
            if args.verbose:
                print(
                    f"range     {title}  -> {resolved.from_version} -> {resolved.to_version} "
                    f"({outcome})  {url}"
                )
    finally:
        registry.close()
    for key in sorted(counts):
        print(f"{key}: {counts[key]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
