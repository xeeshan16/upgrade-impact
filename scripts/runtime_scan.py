"""Measure what the runtime evidence beyond the manifest changes, without a model.

For every bump in the split: export the code at the PR's base commit and read
the runtime floor two ways, the declared floor alone (the manifest, as before)
and the lowest version any place names (manifest, version files, Dockerfile,
CI workflows). The requirement to compare against is the bumped version's own
published runtime requirement (npm ``engines.node``, PyPI ``Requires-Python``),
read from the registry: the requirement a release note line such as "drop
Node 18" would state, but available for every bump. Release notes are not read
and no claim is matched, so this measures how often the two floors disagree on
real projects, not how answers change.

    uv run python scripts/runtime_scan.py --split dev --cache-dir .eval-cache
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from upgrade_impact.eval.dataset import load_cases, select
from upgrade_impact.eval.git import GitError, clone
from upgrade_impact.eval.snapshot import ensure_snapshot
from upgrade_impact.models import Ecosystem
from upgrade_impact.runtime import (
    Floor,
    Requirement,
    check_requirement,
    declared_floor,
    project_floor,
    spec_floor,
)


def published_requirement(
    client: httpx.Client, ecosystem: Ecosystem, package: str, version: str
) -> str | None:
    """The bumped version's own runtime specifier, from the registry."""
    if ecosystem == Ecosystem.NPM:
        response = client.get(f"https://registry.npmjs.org/{quote(package, safe='@')}/{version}")
        if response.status_code != 200:
            return None
        engines = response.json().get("engines")
        spec = engines.get("node") if isinstance(engines, dict) else None
    else:
        response = client.get(f"https://pypi.org/pypi/{quote(package)}/{version}/json")
        if response.status_code != 200:
            return None
        spec = response.json().get("info", {}).get("requires_python")
    return spec if isinstance(spec, str) and spec.strip() else None


def _verdict(requirement: Requirement | None, floor: Floor | None) -> str:
    if requirement is None:
        return "no requirement"
    check = check_requirement(requirement, floor)
    return {True: "meets", False: "does not meet", None: "no floor"}[check.satisfied]


def scan_case(case: Any, cache_dir: Path, client: httpx.Client) -> dict[str, Any]:
    out: dict[str, Any] = {"id": case.id, "label": case.label.value, "package": case.package}
    try:
        git = clone(case.repo, cache_dir / "git" / case.repo.replace("/", "__"))
        root = ensure_snapshot(git, cache_dir, case.repo, case.snapshot)
    except GitError as exc:
        out["error"] = f"code: {exc}"
        return out
    runtime = "node" if case.ecosystem == Ecosystem.NPM else "python"
    declared = declared_floor(root, case.ecosystem)
    lowest = project_floor(root, case.ecosystem)
    try:
        spec = published_requirement(client, case.ecosystem, case.package, case.to_version)
    except httpx.HTTPError as exc:
        spec, out["registry_error"] = None, str(exc)
    version = spec_floor(spec) if spec else None
    requirement = Requirement(runtime, at_least=version) if version else None
    out.update(
        requires=spec,
        declared=declared.cite() if declared else None,
        lowest=lowest.cite() if lowest else None,
        places=len(lowest.also) + 1 if lowest else 0,
        kinds=sorted({f.kind for f in (lowest, *lowest.also)}) if lowest else [],
        declared_verdict=_verdict(requirement, declared),
        lowest_verdict=_verdict(requirement, lowest),
    )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cases", type=Path, default=Path("data/cases.jsonl"))
    parser.add_argument("--split", default="dev", choices=("dev", "test", "all"))
    parser.add_argument("--cache-dir", type=Path, default=Path(".eval-cache"))
    parser.add_argument("--json", type=Path, help="write every case's findings here")
    args = parser.parse_args(argv)

    cases = list(select(load_cases(args.cases), args.split))
    rows: list[dict[str, Any]] = []
    with httpx.Client(timeout=30.0, follow_redirects=True) as client:
        for number, case in enumerate(cases, start=1):
            row = scan_case(case, args.cache_dir, client)
            rows.append(row)
            changed = row.get("declared_verdict") != row.get("lowest_verdict")
            if changed or "error" in row:
                print(
                    f"[{number}/{len(cases)}] {case.id} ({row['label']}) requires "
                    f"{row.get('requires')}: declared {row.get('declared')} -> "
                    f"{row.get('declared_verdict')}; lowest {row.get('lowest')} -> "
                    f"{row.get('lowest_verdict')}"
                    + (f" ERROR {row['error']}" if "error" in row else ""),
                    file=sys.stderr,
                )

    counts: Counter[str] = Counter()
    repos: dict[str, set[str]] = {}
    for row in rows:
        counts["cases"] += 1
        counts["errors"] += "error" in row
        if "error" in row:
            continue
        repo = row["id"].split("#", 1)[0]
        repos.setdefault("all", set()).add(repo)
        counts["with_declared_floor"] += row["declared"] is not None
        counts["with_any_floor"] += row["lowest"] is not None
        counts["with_requirement"] += row["requires"] is not None
        for kind in row["kinds"]:
            repos.setdefault(kind, set()).add(repo)
        if row["declared"] and row["lowest"] and row["lowest"] != row["declared"]:
            counts["lowest_below_declared"] += 1
        pair = f"{row['declared_verdict']} -> {row['lowest_verdict']}"
        counts[f"verdict: {pair}"] += 1
    summary = {
        "split": args.split,
        **dict(sorted(counts.items())),
        "repos": {kind: len(names) for kind, names in sorted(repos.items())},
    }
    print(json.dumps(summary, indent=2))
    if args.json:
        args.json.write_text(json.dumps({"summary": summary, "cases": rows}, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
