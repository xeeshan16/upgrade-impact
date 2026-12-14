"""Run the registry-only npm checks over a dataset split, without a model.

For every npm bump in the split: export the code at the PR's base commit, index
the package's usages, read both versions' published package.json from the
registry, list both tarballs when a deep import needs it, and print what each
check found next to the case's label. Release notes are not read, so this
measures only the checks that need none (ADR 0008 and ADR 0011).

    uv run python scripts/entrypoint_scan.py --split dev --cache-dir .eval-cache

Prints one line per case that has something to judge, then a summary; ``--json``
writes every case's findings to a file.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from upgrade_impact.entrypoints import PackageFiles, entry_point_results, needs_file_lists
from upgrade_impact.eval.dataset import Label, load_cases, select
from upgrade_impact.eval.git import GitError, clone
from upgrade_impact.eval.snapshot import ensure_snapshot, package_usages
from upgrade_impact.models import Ecosystem, ReleaseNotes
from upgrade_impact.runtime import project_floor
from upgrade_impact.sources.registry import RegistryClient, RegistryError


def scan_case(case: Any, cache_dir: Path, registry: RegistryClient) -> dict[str, Any]:
    out: dict[str, Any] = {"id": case.id, "label": case.label.value}
    try:
        git = clone(case.repo, cache_dir / "git" / case.repo.replace("/", "__"))
        root = ensure_snapshot(git, cache_dir, case.repo, case.snapshot)
    except GitError as exc:
        out["error"] = f"code: {exc}"
        return out
    try:
        info = registry.package(Ecosystem.NPM, case.package)
    except RegistryError as exc:
        out["error"] = f"registry: {exc}"
        return out
    start = info.manifests.get(case.from_version or "")
    end = info.manifests.get(case.to_version)
    if start is None or end is None:
        out["error"] = "registry: a version has no manifest"
        return out
    notes = ReleaseNotes(package=case.package, manifests=[start, end])
    usages = package_usages(root, case.bump).usages
    deep = sorted({u.module for u in usages if u.module and u.module != case.package})
    need = needs_file_lists(notes, usages, case.package)
    files: PackageFiles | None = None
    if need:
        try:
            files = PackageFiles(
                start=frozenset(
                    registry.tarball_files(
                        start.tarball or registry.npm_tarball_url(case.package, start.version)
                    )
                ),
                end=frozenset(
                    registry.tarball_files(
                        end.tarball or registry.npm_tarball_url(case.package, end.version)
                    )
                ),
            )
        except RegistryError as exc:
            out["error"] = f"tarball: {exc}"
    results = entry_point_results(
        notes, usages, case.package, project_floor(root, Ecosystem.NPM), files
    )
    labelled = case.label_paths
    out.update(
        deep_imports=deep,
        judged_by_files=need,
        files_listed=files is not None,
        findings=[
            {
                "id": r.claim.id,
                "source": r.claim.source,
                "status": r.status.value,
                "summary": r.claim.summary,
                "lines": [f"{m.usage.path}:{m.usage.line}" for m in r.matches],
                "labelled_files": sorted({m.usage.path for m in r.matches} & labelled),
            }
            for r in results
        ],
    )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cases", type=Path, default=Path("data/cases.jsonl"))
    parser.add_argument("--split", default="dev", choices=("dev", "test", "all"))
    parser.add_argument("--cache-dir", type=Path, default=Path(".eval-cache"))
    parser.add_argument("--json", type=Path, help="write every case's findings here")
    args = parser.parse_args(argv)

    cases = [c for c in select(load_cases(args.cases), args.split) if c.ecosystem == Ecosystem.NPM]
    registry = RegistryClient(cache_dir=args.cache_dir)
    rows: list[dict[str, Any]] = []
    try:
        for number, case in enumerate(cases, start=1):
            row = scan_case(case, args.cache_dir, registry)
            rows.append(row)
            if row.get("deep_imports") or row.get("findings") or row.get("error"):
                found = ", ".join(
                    f"{f['id']}[{f['source']}] {f['status']}" for f in row.get("findings", [])
                )
                print(
                    f"[{number}/{len(cases)}] {case.id} ({row['label']}): "
                    f"deep={len(row.get('deep_imports', []))} "
                    f"by-files={len(row.get('judged_by_files', []))} "
                    f"{found or 'nothing'}" + (f" ERROR {row['error']}" if "error" in row else ""),
                    file=sys.stderr,
                )
    finally:
        registry.close()

    counts: Counter[str] = Counter()
    for row in rows:
        label = row["label"]
        counts[f"cases_{label}"] += 1
        counts["errors"] += "error" in row
        counts["with_deep_imports"] += bool(row.get("deep_imports"))
        counts["tarballs_listed"] += bool(row.get("files_listed"))
        for finding in row.get("findings", []):
            key = f"{finding['source']}_{finding['status']}_{label}"
            counts[key] += 1
            if label == Label.IMPACT.value and finding["labelled_files"]:
                counts[f"{finding['source']}_hits_labelled_file"] += 1
    summary = {"split": args.split, "npm_cases": len(rows), **dict(sorted(counts.items()))}
    print(json.dumps(summary, indent=2))
    if args.json:
        args.json.write_text(json.dumps({"summary": summary, "cases": rows}, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
