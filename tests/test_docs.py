"""Guards on the Markdown docs: the README is the first thing a user reads.

A scripted edit once replaced an empty string in README.md, which inserted the
new paragraph between every character of the file (31 MB, 489,567 lines) and
GitHub stopped rendering it. These checks fail on that kind of damage.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOCS = sorted(
    [
        ROOT / "README.md",
        ROOT / "CHANGELOG.md",
        ROOT / "CONTRIBUTING.md",
        *(ROOT / "docs").rglob("*.md"),
    ]
)
MAX_BYTES = 300_000


@pytest.mark.parametrize("path", DOCS, ids=lambda p: str(p.relative_to(ROOT)))
def test_docs_are_a_sane_size(path: Path) -> None:
    assert path.stat().st_size < MAX_BYTES


@pytest.mark.parametrize("path", DOCS, ids=lambda p: str(p.relative_to(ROOT)))
def test_no_paragraph_is_repeated(path: Path) -> None:
    paragraphs = [
        p.strip()
        for p in path.read_text(encoding="utf-8").split("\n\n")
        if p.strip().count("\n") >= 2 and not p.lstrip().startswith(("```", "|", "-", "<"))
    ]
    repeated = [p[:80] for p, n in Counter(paragraphs).items() if n > 1]
    assert repeated == []


def test_readme_starts_with_the_title() -> None:
    assert (ROOT / "README.md").read_text(encoding="utf-8").startswith("# upgrade-impact\n")
