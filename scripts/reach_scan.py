"""Measure how many labelled fix lines the Python code index reaches, without a model.

For every PyPI bump in the split: export the code at the PR's base commit, index
the package's usages, and compare the usage lines with the lines a human changed
after the bump. A labelled line is *reached* when a usage sits on it, and a
labelled file is reached when any usage is in it. Release notes are not read and
no claim is matched, so this measures the index's reach (the ceiling on what a
claim can match), not answers. On no-impact bumps it reports how many usages
there are, since every usage is a candidate a claim can match.

    uv run python scripts/reach_scan.py --split dev --cache-dir .eval-cache
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from upgrade_impact.eval.dataset import Label, load_cases, select
from upgrade_impact.eval.git import GitError, clone
from upgrade_impact.eval.snapshot import ensure_snapshot, package_usages
from upgrade_impact.models import Ecosystem, UsageKind


def scan_case(case: Any, cache_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"id": case.id, "label": case.label.value, "package": case.package}
    try:
        git = clone(case.repo, cache_dir / "git" / case.repo.replace("/", "__"))
        root = ensure_snapshot(git, cache_dir, case.repo, case.snapshot)
    except GitError as exc:
        out["error"] = f"code: {exc}"
        return out
    usages = [u for u in package_usages(root, case.bump).usages if u.kind != UsageKind.CONFIG]
    lines = {(f.path, n) for f in case.files if f.lines_known for n in _lines(f)}
    files = {f.path for f in case.files}
    used_lines = {(u.path, u.line) for u in usages}
    used_files = {u.path for u in usages}
    out.update(
        usages=len(usages),
        cross_module=sum(1 for u in usages if u.via and _shared_via(u.via)),
        labelled_files=len(files),
        files_reached=len(files & used_files),
        labelled_lines=len(lines),
        lines_reached=len(lines & used_lines),
        reached=sorted(f"{p}:{n}" for p, n in lines & used_lines),
    )
    return out


def _shared_via(via: str) -> bool:
    """A usage found through an instance or factory another module defines."""
    return " imported from " in via or "() defined at " in via


def _lines(file: Any) -> list[int]:
    return [n for hunk in file.hunks for n in range(hunk.start, hunk.end + 1)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cases", type=Path, default=Path("data/cases.jsonl"))
    parser.add_argument("--split", default="dev", choices=("dev", "test", "all"))
    parser.add_argument("--cache-dir", type=Path, default=Path(".eval-cache"))
    parser.add_argument("--json", type=Path, help="write every case's findings here")
    args = parser.parse_args(argv)

    cases = [c for c in select(load_cases(args.cases), args.split) if c.ecosystem == Ecosystem.PYPI]
    rows = []
    for number, case in enumerate(cases, start=1):
        row = scan_case(case, args.cache_dir)
        rows.append(row)
        if "error" in row:
            print(f"[{number}/{len(cases)}] {case.id}: {row['error']}", file=sys.stderr)
        elif case.label == Label.IMPACT or row["cross_module"]:
            print(
                f"[{number}/{len(cases)}] {case.id} ({row['label']}): usages={row['usages']} "
                f"cross-module={row['cross_module']} files {row['files_reached']}/"
                f"{row['labelled_files']} lines {row['lines_reached']}/{row['labelled_lines']}"
            )
    ok = [r for r in rows if "error" not in r]
    impact = [r for r in ok if r["label"] == Label.IMPACT.value]
    clean = [r for r in ok if r["label"] == Label.NO_IMPACT.value]
    summary = {
        "split": args.split,
        "bumps": len(rows),
        "errors": len(rows) - len(ok),
        "impact_bumps": len(impact),
        "impact_bumps_with_a_line_reached": sum(1 for r in impact if r["lines_reached"]),
        "labelled_lines": sum(r["labelled_lines"] for r in impact),
        "labelled_lines_reached": sum(r["lines_reached"] for r in impact),
        "labelled_files": sum(r["labelled_files"] for r in impact),
        "labelled_files_reached": sum(r["files_reached"] for r in impact),
        "cross_module_usages": sum(r["cross_module"] for r in ok),
        "no_impact_usages": sum(r["usages"] for r in clean),
        "no_impact_cross_module_usages": sum(r["cross_module"] for r in clean),
    }
    print(json.dumps(summary, indent=2))
    if args.json:
        args.json.write_text(json.dumps({"summary": summary, "cases": rows}, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
