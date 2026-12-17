"""Measure the reach of the config-file index over a dataset split, without a model.

For every PyPI bump in the split: export the code at the PR's base commit, index
the package's code usages and its config sections (``pyproject.toml``
``[tool.*]``, ``setup.cfg``, ``tox.ini``, ``pytest.ini``, ``.flake8`` ...), and
print what the config index found next to the case's label. Release notes are
not read and no claim is matched, so this measures how many bumps the index
reaches, how many settings and values it adds (the candidates a claim can match
and the model may be asked about), and whether a labelled fix line is one of
them. It does not measure answers.

    uv run python scripts/config_scan.py --split dev --cache-dir .eval-cache
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from upgrade_impact.eval.dataset import Label, load_cases, select
from upgrade_impact.eval.git import GitError, clone
from upgrade_impact.eval.snapshot import ensure_snapshot, package_usages
from upgrade_impact.index.pyconfig import index_config
from upgrade_impact.index.python import import_names_for
from upgrade_impact.models import Ecosystem, UsageKind


def scan_case(case: Any, cache_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"id": case.id, "label": case.label.value, "package": case.package}
    try:
        git = clone(case.repo, cache_dir / "git" / case.repo.replace("/", "__"))
        root = ensure_snapshot(git, cache_dir, case.repo, case.snapshot)
    except GitError as exc:
        out["error"] = f"code: {exc}"
        return out
    code = [u for u in package_usages(root, case.bump).usages if u.kind != UsageKind.CONFIG]
    config = index_config(root, case.package, import_names_for(case.package))
    labelled = {(f.path, line) for f in case.files for line in _lines(f)}
    hits = sorted(f"{u.path}:{u.line}" for u in config.usages if (u.path, u.line) in labelled)
    out.update(
        code_usages=len(code),
        config_files=config.files,
        settings=sum(1 for u in config.usages if u.keywords),
        values=sum(1 for u in config.usages if not u.keywords),
        parse_errors=config.parse_errors,
        labelled_config_files=sorted({f.path for f in case.files} & set(config.files)),
        labelled_lines_indexed=hits,
    )
    return out


def _lines(file: Any) -> range | list[int]:
    """The snapshot lines a labelled hunk touches (empty when unknown)."""
    if not getattr(file, "lines_known", False):
        return []
    return [n for hunk in file.hunks for n in range(hunk.start, hunk.end + 1)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cases", type=Path, default=Path("data/cases.jsonl"))
    parser.add_argument("--split", default="dev", choices=("dev", "test", "all"))
    parser.add_argument("--cache-dir", type=Path, default=Path(".eval-cache"))
    parser.add_argument("--json", type=Path, help="write every case's findings here")
    args = parser.parse_args(argv)

    cases = [c for c in select(load_cases(args.cases), args.split) if c.ecosystem == Ecosystem.PYPI]
    rows: list[dict[str, Any]] = []
    for number, case in enumerate(cases, start=1):
        row = scan_case(case, args.cache_dir)
        rows.append(row)
        if row.get("config_files") or row.get("error"):
            print(
                f"[{number}/{len(cases)}] {case.id} ({row['label']}): "
                f"code={row.get('code_usages', '?')} "
                f"config={','.join(row.get('config_files', []))} "
                f"settings={row.get('settings', 0)} values={row.get('values', 0)}"
                + (f" labelled={hits}" if (hits := row.get("labelled_lines_indexed")) else "")
                + (f" ERROR {row['error']}" if "error" in row else ""),
                file=sys.stderr,
            )

    counts: Counter[str] = Counter()
    for row in rows:
        label = row["label"]
        counts[f"cases_{label}"] += 1
        counts["errors"] += "error" in row
        counts["config_parse_errors"] += row.get("parse_errors", 0)
        if row.get("config_files"):
            counts[f"with_config_{label}"] += 1
            counts["settings"] += row["settings"]
            counts["values"] += row["values"]
            if not row["code_usages"]:
                counts[f"config_only_{label}"] += 1
        if label == Label.IMPACT.value:
            counts["impact_with_labelled_config_file"] += bool(row.get("labelled_config_files"))
            counts["impact_with_labelled_line_indexed"] += bool(row.get("labelled_lines_indexed"))
    summary = {"split": args.split, "pypi_cases": len(rows), **dict(sorted(counts.items()))}
    print(json.dumps(summary, indent=2))
    if args.json:
        args.json.write_text(json.dumps({"summary": summary, "cases": rows}, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
