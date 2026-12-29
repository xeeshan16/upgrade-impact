# ADR 0016: A range requirement's versions come from the registry

Status: accepted (maintenance, 2026-12-29)

## Context

A bump's versions were read from the requirement's lower bound or pin:
`>=0.27` to `>=0.28.1` is 0.27 to 0.28.1. That is right for most bot PRs,
because Dependabot and Renovate move the lower bound to the new release. Two
common shapes do not move it:

- **A widened range.** Dependabot's `widen` versioning strategy, the default
  for Python libraries, keeps the lower bound and raises the upper one:
  "Update pytest requirement from <9,>=8 to >=8,<10". pypa/pip-audit has
  merged eight cyclonedx-python-lib majors of this shape since 2022
  (`>=5,<11` to `>=5,<12` in pip-audit#920).
- **An upper bound only.** "Update numpy requirement from <2 to <3".

Read by lower bound, the first moved from 8 to 8 and the second had no
version at all. The manifest diff dropped both (equal versions, or no
version), the title gave `pytest 8 -> 8`, and the notes in `(8, 8]` are
empty. So a major upgrade came back with no release notes and no claims,
which is the case ADR 0004 exists to prevent: "no impact" that was never
earned.

On 300 merged Dependabot "requirement" PRs opened between 2026-10-01 and
2026-12-28 (GitHub search, newest first), 24 had one of these shapes (21
widened, 3 upper bound only), and all 24 packages are on PyPI.

## Decision

- `bump.range_bump` keeps both requirements (`Bump.from_spec`, `to_spec`)
  when the old and new lower bounds are equal or one side has none. Every
  other bump is read as before, so the dataset, its labels and every earlier
  measurement are unchanged. The manifest diff (requirements files,
  PEP 621 / Poetry `pyproject.toml`, `package.json`) and Dependabot's title
  both produce them; the manifest diff still wins.
- Before the check, `ranges.resolve_ranges` reads the package's registry
  document once and sets each side to **the newest release its range
  allows**. That is what `pip install` / `npm install` resolves the old
  requirement to, and what the new one lets in, so the notes in between are
  the changes a fresh install of the PR picks up. Pre-releases count only
  when the range names one (PEP 440: `<9.0.0` excludes `9.0.0rc1`). Yanked
  PyPI releases and releases with no files are skipped; deprecated npm
  versions are skipped when another version fits, as npm's picker does.
- The report says how the versions were read, in its own line
  (`versions: newest releases the ranges allow: <9,>=8 allows 8.4.2 at most,
  >=8,<10 allows 9.2.0`) and in the JSON (`from_spec`, `to_spec`,
  `resolution`). A failed lookup, or a new range nothing fits, keeps the
  placeholder and says so there.
- **Specs from a title must parse** (PEP 440 `SpecifierSet`, or an npm range
  the semver module reads). The title is text from the PR, and the spec is
  echoed into the report and the PR comment; anything else in that position
  is refused rather than shown.

Measuring this on real titles found four ways titles failed to parse at all,
fixed in the same change: a gitmoji before the bot's words (FastAPI's and
pydantic's "⬆ Bump ..."), a scope after a scoped prefix
("chore(deps)(deps): update ..."), Dependabot's suffix for a group with one
update ("... in the pip group") and pip extras in the name
(`uvicorn[standard]`, which PyPI knows as `uvicorn`).

## Consequences

- On the 300 titles (run locally against PyPI on 2026-12-29,
  `scripts/range_scan.py` and a comparison with the previous parser), the
  titles that give two different versions of a package PyPI has went from
  219 to 262. The 43 are the 24 ranges, 9 titles that did not parse
  (prefixes, group suffix) and 10 whose name kept its extras. Of the 300, 5
  still do not parse (Composer, Cargo and tag prefixes such as `[PHP]:`).
- "Newest allowed" is today's answer, not the PR's: checking pip-audit#920
  now reads cyclonedx-python-lib 10.5.0 to 11.14.0, because that is what its
  range installs today; the bot proposed 11.0.0. For a PR under review that
  is the point. For an old PR it reads more notes than the bot saw.
- A lock file can hold the project on an older release than the old range
  allows (`>=8,<9` locked at 8.1.0); the notes then start too late. The
  `versions:` line names what was picked, so `--from` can correct it, and
  reading the lock file for the old version is on the roadmap.
- The miner still reads titles by lower bound, so the dataset has no
  widened-range bump (it skips `8 -> 8` as not a major). Mining them, with
  the registry, is on the roadmap; until then this change has no recall or
  false-alarm number.
