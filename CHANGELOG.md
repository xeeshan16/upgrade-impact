# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[semantic versioning](https://semver.org/).

## [Unreleased]

### Added

- Python import names are read from the wheels of both versions of a bump:
  only the zip's central directory, with one or two HTTP range requests per
  version, cached on disk. Namespace packages (`google.protobuf`,
  `opentelemetry.exporter.otlp.proto.http`), stub packages (`types-PyYAML`
  checks `yaml`) and extension modules are read; private names and stray
  `tests`/`tools` folders are not. The hand-checked table still adds names
  (pywin32), and otherwise applies when no wheel says; a name guessed from the
  project name is reported as a warning naming `--import-name`. Versions
  written short (`6.33`) match PyPI's release (`6.33.0`). Index stats gain
  `import_names_source`; long name lists are shortened in text reports. MCP
  `find_usages` reads the newest release's wheel when not given
  `import_names` (and is now annotated as reaching the network).
  `scripts/import_name_scan.py`: on 300 real Dependabot titles, the old names
  matched nothing the package installs for 14 of 136 PyPI packages. ADR 0017.

- Range requirements whose lower bound does not move are read from the
  registry: an upper bound only (`numpy<2` to `numpy<3`) or Dependabot's
  widened range (`pytest>=8,<9` to `pytest>=8,<10`). Each side becomes the
  newest release its range allows (pre-releases only when the range names
  one; yanked PyPI releases and, when another version fits, deprecated npm
  versions skipped). They used to be dropped from the manifest diff, or read
  from the title as 8 → 8 with no notes in between. Reports gain a
  `versions:` line, and the JSON `from_spec`, `to_spec` and `resolution`.
  Specs from a title must parse, so no other title text reaches a report.
  `scripts/range_scan.py` and `data/requirement-titles.tsv` (300 real
  titles). ADR 0016.

- The runtime floor is the lowest version the project runs or tests on, not
  only what its manifest declares: `.nvmrc`, `.node-version`,
  `.python-version`, `.tool-versions`, Heroku's `runtime.txt`, the root
  Dockerfile's `FROM node:` / `FROM python:` and every `node-version` /
  `python-version` of a GitHub Actions job that installs the project's
  dependencies (matrix lists, `include`, `exclude` and `env` references
  resolved; values read as written, so `3.10` stays 3.10). A pin or CI
  version is read as its release line (`22` is the newest 22.x). With a
  declared floor this is never more lenient. The report's `runtime` gains
  `kind` and `checked`; a requirement a place does not meet gets a
  `notice` annotation on that line; `require()` of an ES module uses the
  same floor. PR downloads (`v4`) and eval snapshots (`snapshots-v4`) keep
  these files; mined labels do not change. `scripts/runtime_scan.py`
  compares the floors over a split. ADR 0015.

- PR comments. `upgrade-impact comment <PR URL> --report report.json` posts
  a check's report as one comment and edits that comment on re-runs
  (`--when impact` skips clean bumps, `--dry-run` prints the body); the
  action's `comment` input (`false`, `true`, `on-impact`) runs it and sets
  the `comment-url` output. Mentions and issue references from release notes
  and code are neutralised so the comment notifies no one and adds no
  cross-reference to upstream issues; only the token's own (or, for the
  Actions token, a bot's) marked comment is edited; a lost reply to the
  POST never leaves two comments; a read-only token is a warning that names
  `pull-requests: write`, never a failed step. ADR 0014.

- Python instances shared between modules are followed. A module-level
  instance (`client = httpx.AsyncClient()`), or a top-level function
  annotated to return a package class (`def get_client() ->
  httpx.AsyncClient`), is bound in every module that imports it: by name
  (`from .deps import client`), as a module (`from app import deps`,
  `import app.deps as d`) and through barrels that re-import it, up to three
  hops. Calls on it are usages whose `via` names the defining line, which
  the match reason and the review prompt show. Indexing time is unchanged
  on the dev split. `scripts/reach_scan.py` measures how many labelled fix
  lines and files the index reaches over a split. ADR 0013.

- Python config files are indexed: `pyproject.toml` `[tool.<name>...]`,
  `setup.cfg`, `tox.ini` and each tool's own file (`ruff.toml`,
  `pytest.ini`, `mypy.ini`, `.flake8`, `.coveragerc`, `.isort.cfg`,
  `pylintrc`). For the bumped package's sections (plugins read their host's
  section), each setting and each name-like value is a `config` usage at
  the line that writes it. A removal or rename that names a setting or a
  value (a lint rule in `select`) is affected there; other kinds are
  possible and reviewed; a changed default never matches an explicit
  setting. Snippets are redacted. Reports count config settings
  separately. `scripts/config_scan.py` measures the index's reach over a
  dataset split. ADR 0012.

- npm deep imports are checked against the files each version actually
  ships. When the code imports a path both versions' `exports` allow (no
  map, a `*` pattern or a folder key), the two versions' tarballs are
  listed (streamed with a 50 MB cap, never extracted, cached on disk by
  URL) and a path the start version ships and the end version does not is
  a `tarball` claim (`M…`): affected at every import, `require`, `import()`,
  re-export and mock, possible for a type-only import. Resolution tries the
  extensions and `index` files Node, bundlers and TypeScript try. No model
  needed. `scripts/entrypoint_scan.py` runs the registry-only checks over a
  dataset split. ADR 0011.

- Deprecation history: when a release note in the bump removes something it
  says was deprecated before ("the deprecated `app` argument has now been
  removed"), the notes of the 30 releases up to the starting version are
  searched for the notice that deprecated it. The notice is attached to the
  claim (`history` in JSON, an `earlier N…` line in text and Markdown,
  `earlier_deprecations` in the MCP `get_release_notes` tool), shown to the
  review step as citable context, and used deterministically for claims
  that name only a parameter: calls to the replacement it names are cleared,
  and calls passing the parameter to the API it names as deprecated become
  direct. Never extracted as claims. The eval notes cache is now `v4`, and
  the eval report counts the cases where a notice was read. ADR 0010.

- npm bumps are checked against the project's lock files
  (`package-lock.json` / `npm-shrinkwrap.json` v1 to v3, `yarn.lock` for
  Yarn 1 and 2+, `pnpm-lock.yaml` 5.x to 9.x) for version skew: installed
  packages whose declared range accepted the old version and rejects the
  new one, so the bump leaves them on a second copy. Where a file imports
  such a package and also imports the bumped one type-only or checks
  `instanceof` against it, the report has a `lockfile` claim (`L1`, …,
  "possible") on those lines; a peer range left behind holds the bump at
  "review" (new review cause `peer`); every skew is listed in text,
  Markdown and the MCP assessment (`version_skew`) with its lock-file line.
  npm semver ranges are evaluated by a new `npm_semver` module. ADR 0009.
- PR downloads and eval snapshots keep lock files (up to 32 MB each); the
  snapshot cache is now `snapshots-v3` and the PR download key `v3`. New
  runtime dependency: PyYAML (pnpm lock files).

- npm bumps are checked against the entry points each version publishes,
  read from the registry's package.json of both versions (`type`, `main`,
  `exports`; no model needed). A module path the code imports, `require`s,
  re-exports or mocks that the new `exports` map no longer covers is
  "affected" (type-only imports "possible"); a `require()` of an entry that
  became ES-module only is "possible", or "affected" when the project's
  declared Node floor predates `require()` of ES modules (20.19 / 22.12).
  They appear as claims with `source: package.json` (ids `M1`, `M2`) in
  every output, including `--no-llm` and the MCP assessment (`source`).
  ADR 0008. The eval's notes cache is now `v3` (it stores the manifests).
- Every import usage records its module path (`module`) and how it is
  loaded (`import_style`: import, type, export, require, dynamic, mock), and
  module paths named by `jest.mock`, `vi.mock`, `vi.importActual`,
  `require.resolve` and similar calls are indexed as imports. A claim that
  names a module path (`lib/ace`, `pkg.contrib`) now matches named imports
  from it and modules below it, not only imports of exactly that symbol.

- JavaScript and TypeScript options objects are followed from a call into the
  package to where they are written: through `const` bindings, spreads,
  local functions that return an object, and relative ESM or CommonJS
  imports. The call gets their keys as keywords (a spread that resolves
  completely no longer counts as "may pass anything"), and each key is also
  recorded as an `option` usage at its own line, which parameter claims can
  match, even in a file that never imports the package. Names declared more
  than once in a file are not followed. ADR 0007.

### Fixed

- Bot titles that did not parse: a gitmoji before the bot's words ("⬆ Bump
  httpx from ..."), a second scope ("chore(deps)(deps): update ...") and
  Dependabot's single-update group suffix ("... in the pip group"). pip
  extras are dropped from a title's package name (`uvicorn[standard]` is
  `uvicorn` on PyPI). The miner reads titles with the same parser, so a new
  mining run can find bumps it skipped before; the committed dataset is
  unchanged.

- A package's registry document is fetched once per check instead of once
  per lookup.

- `cyclonedx-python-lib` is imported as `cyclonedx`; its usages were not
  found (seen on pypa/pip-audit, which imports `cyclonedx`).

- README.md was 31 MB: a scripted edit replaced an empty string and put the
  new "What I'd do next" paragraph between every character of the file.
  Restored exactly, and `tests/test_docs.py` now fails on oversized docs,
  repeated paragraphs or a README that does not start with its title.

- A deprecated folder mapping in `exports` (`"./scss/": "./scss/"`) now
  resolves `./scss/main.scss` to that file, not to the folder (ADR 0011).

- The review step no longer confirms a claim that names nothing through a
  word the notes use in prose that happens to be the name of the method a
  line calls ("JSON request bodies …" and `response.json()`). The name must
  be an argument the line passes, or the notes must write it as code
  (ADR 0002, amendment).

### Changed

- README: the held-out `@octokit/plugin-rest-endpoint-methods` miss was
  filed under "REST routes the code calls as strings". It is version skew:
  18.0.0 only added methods, and `@actions/github` kept 17.x as a second
  copy whose types the code mixed with the new one (ADR 0009).
- README: one of the held-out "no impact" misses was misread as a broken
  `react-ace/lib/ace` deep import. It is a regression test the bump commit
  added for react-ace 15 (superset imports only `react-ace`); the evaluation
  text is corrected.
- "No impact" now needs release notes that say something. A major version
  (new major, new minor on 0.x, new patch on 0.0.x) whose notes have no
  breaking-looking line and gave no verified claim is "review: major version,
  but the notes list no breaking change". A note line that raises a runtime
  dependency to a new major ("Updated workbox to 7", "Bump undici from 5.28.4
  to 6.0.1") and that no claim cites is "review" too, can't be ruled out by
  the second reading, and is listed in the text and Markdown reports and in
  the MCP assessment (`dependency_major_note_lines`). Dev dependencies, CI
  actions, type stubs and common tooling are skipped.
- Major bumps now read the migration guides their notes link to. A link whose
  text or file name says migration or upgrade guide (`migration-v5.md`,
  `UPGRADING.md`, "[Migration Guide and Changes](…)") is fetched when it
  points into the package's own GitHub repository: one hop, at most two
  guides of 300 lines each, code examples left out, cut to the bump's range
  when the guide is organised by version. The guide's lines are notes like
  any other (source `migration-guide`). A guide that is linked but not read
  (a docs site, another repository, a fetch error) is listed and keeps the
  bump at "review: linked migration guide(s) not read", even when a claim
  was verified; the MCP assessment lists it as `unread_migration_guides` and
  `get_release_notes` reports it. ADR 0006.
- The eval's release-notes cache is versioned, so notes collected before
  migration guides were followed are fetched again.

### Added

- `eval --no-llm` also runs the tool's own no-model path, reported as
  `upgrade-impact (no model)`, so the baselines workflow shows each review
  cause's firing rate per label on a whole split.
- The eval counts the cases each review cause holds at "review" on its own
  (`review_sole_causes`): what that check costs in "no impact" answers.
- The eval counts, per label, the cases whose notes linked a migration guide
  that was read, or linked one that was not.

## [0.1.0] - 2026-11-27

First release (`7d4892f`; the annotated `v0.1.0` tag is to be pushed by the
maintainer). Scored once on the held-out test split; the numbers are in the
README.

### Added

- A manual `baselines` workflow that scores the no-model systems on a whole
  split, and `docs/ROADMAP.md`.
- `upgrade-impact check` for a GitHub PR URL, a manifest diff (file or stdin),
  or `--package/--from/--to`; `--ref` analyses the PR's code at a given commit.
- Bump resolution from Dependabot and Renovate titles, Renovate body tables and
  manifest diffs (`requirements*.txt`, `pyproject.toml` incl. Poetry, `Pipfile`,
  `package.json`), for PyPI and npm.
- Release notes between two versions from GitHub Releases, filled in from the
  CHANGELOG for versions without a useful release body, with the PR body as a
  last resort. Monorepo tags (`pkg@1.2.3`) are filtered by package.
- Breaking-change extraction with a JSON schema, chunking of long notes, one
  repair retry, and verification of every quoted citation and named symbol.
- Python usage index (imports with aliases, calls with keyword names,
  attributes, names) and deterministic matching with direct / symbol / import
  strengths.
- Providers: Ollama and any OpenAI-compatible server, OpenAI, Azure OpenAI,
  Anthropic, and a labelled fake for tests.
- Text, Markdown and JSON output.
- Model review of uncertain matches: each "possible" match (and, for claims
  that name no symbol, each call into the package) is read by the model in a
  numbered code window and judged affected / not affected / unclear, citing a
  code line and a note line that are both verified. Unverified verdicts count
  as unclear, and for a claim that names no symbol an "affected" verdict must
  name, from the notes, the API or option the line uses. Cleared lines stay in
  the report. `--no-review` turns it off; `UPGRADE_IMPACT_MAX_CANDIDATES` and
  `UPGRADE_IMPACT_MAX_REVIEW_CALLS` cap it per claim and per bump (ADR 0002).
- JavaScript and TypeScript usage index with tree-sitter for npm bumps: ESM,
  type and namespace imports, `require` with destructuring, dynamic `import()`,
  re-exports and local barrel files, calls and `new` with the object-literal
  keys they pass, JSX elements with their props, type references, and method
  calls on instances made with `new`.
- Python: method calls on instances whose class is visible in the same file
  (`c = httpx.Client()`, `with ... as c`, `self.c = ...`, annotated parameters
  and return types) and names re-exported by local modules are resolved; each
  such usage says how it was resolved.
- On-disk cache of model replies keyed by the full request (`--no-cache`,
  `UPGRADE_IMPACT_LLM_CACHE=off`).
- `upgrade-impact mine`: builds a labelled dataset from the git history of
  public repositories (partial clones, no API token). A merged bump PR where a
  human pushed code is an impact case labelled with the changed lines; one
  that merged with manifest changes only is a no-impact case. Majors and 0.x
  minors of packages the code imports; generated-looking fixes dropped; split
  by repository (ADR 0003).
- `data/cases.jsonl`: 259 real bumps from 51 repositories (61 impact, 198
  no-impact), dev and held-out test splits, with the list of 154 repositories
  scanned.
- `upgrade-impact eval`: runs upgrade-impact, import-grep, symbol-grep and a
  naive single prompt on the same cached notes and code; reports file and line
  precision/recall, detection and false-alarm rates (strict and lenient) with
  repository-level bootstrap intervals, token and call counts, and per-case
  predictions; `--gate` fails on thresholds; `--per-label` takes a fixed sample.
- CI runs the eval on the dev split with the fake provider behind a gate; the
  real-model workflow can run it on a dev sample with Ollama.
- Runtime-support changes ("Drop support for Node.js 18", "requires Python
  3.10 or later") are compared with the floor the project declares
  (`engines.node`, `requires-python`, Poetry's `python`, `python_requires`)
  and cite the manifest line: met, the claim is cleared; not met or not
  declared, it stays "needs review" with the reason (ADR 0004).
- Second reading of unclaimed note lines: breaking-looking lines no claim
  cites go back to the model in a short prompt, one verified answer per line.
  A "yes" becomes a claim; a "no" dismisses the line unless it names
  something your code uses from the package. Dismissed lines are listed with
  the reason. `UPGRADE_IMPACT_RECHECK=off` turns it off (ADR 0004).
- Release-note lines that read like instructions to a model (prompt
  injection) are reported, are never dismissed, and keep the answer from
  "no impact".
- Reports say why a bump is "review" (possible matches, claims naming no API,
  unclaimed lines, injection-like lines).
- The eval counts which causes held cases at "review" and the note lines
  ruled out, lists injection-flagged lines, and for runs of up to 40 cases
  lists every case and its claims in `report.md`.
- Grouped PRs: Dependabot's group table and "Updates `pkg` from A to B" lines
  are read (notes quoted inside `<details>` are skipped), every package gets
  its own verdict, and the report lists bumps worst first with an overall
  verdict (`verdict` in the JSON for the report and each bump). `--only`
  selects packages.
- CI options for `check`: `--json-out`, `--summary-file`, `--annotate`
  (GitHub warning/notice annotations, capped at 10 per level) and `--fail-on`
  (exit code 3).
- A GitHub Action (`action.yml`) with job summary, annotations, `verdict`,
  `affected-lines`, `packages` and `report-json` outputs and a `fail-on`
  input; it runs without a model, and says so, when none is configured. Example
  workflow in `examples/workflows/`.
- `upgrade-impact mcp`: an MCP server over stdio with `assess_bump`,
  `find_usages` and `get_release_notes`, limited to the working directory or
  `UPGRADE_IMPACT_MCP_ROOTS`; configs for Claude Code, Cursor and VS Code in
  `examples/mcp/`.
- Cost accounting: every report (text, Markdown, JSON `accounting`) ends with
  the check's model calls, cached calls, tokens, estimated cost and wall time.
  Prices come from a small table of published list prices, `$0` for local
  models, and `UPGRADE_IMPACT_PRICE_IN` / `_OUT` override both; an unknown
  hosted model is shown as "cost unknown", never guessed.
- Grouped PRs are checked in parallel (`--jobs`, `UPGRADE_IMPACT_JOBS`,
  default 4) with model calls capped by `UPGRADE_IMPACT_MODEL_CONCURRENCY`
  (default 1, which suits a local Ollama). Bumps keep their order and the
  report is the same as a one-at-a-time run.
- A time budget for a check (`--max-seconds`, `UPGRADE_IMPACT_MAX_SECONDS`,
  action input `max-seconds`): model stages that have not started when it runs
  out are skipped, listed in the bump's `skipped`, and the bump is "review",
  never "no impact".
- Optional OpenTelemetry traces and metrics (`upgrade-impact[otel]`,
  `UPGRADE_IMPACT_OTEL=1`): a `check` span with a `bump` span per package and
  a span per stage, counters for model calls, tokens, cost and verdicts, and
  a stage-duration histogram; OTLP/HTTP when `OTEL_EXPORTER_OTLP_ENDPOINT` is
  set, stderr otherwise. Spans carry metadata only, never notes or code.
- Secrets in the code read for review (API keys, tokens, authorization
  headers, credentials in URLs, string literals assigned to secret-sounding
  names) are redacted before any model sees them, and the report says how
  many were redacted. Non-literal values and placeholders are left alone.
- A Docker image (`Dockerfile`, non-root, with the OpenTelemetry extra),
  built in CI and smoke-tested there: `--version`, the MCP handshake over
  stdio, and a check of a mounted repository with traces on stderr.

### Fixed

- In a grouped PR, the PR-body fallback for release notes used the whole body
  for every package, so a package with no notes of its own read another
  package's notes. Each package now gets only its own block.

### Changed

- Section headings such as `### ⚠ BREAKING CHANGES` no longer count as
  unclaimed breaking changes.
- A changed default (or a behaviour change whose summary is about a default)
  now matches the calls that do *not* pass the parameter; calls that set it
  are unaffected. Before, it matched only calls passing it, the rule for a
  removed argument (found by the eval on mdn/yari's dotenv 17 bump).
- Changed-default phrasings ("Default `quiet` to false", "now defaults to")
  mark a note line as breaking-looking.
- Eval snapshots and downloaded PR code now include the root manifests
  (`package.json`, `pyproject.toml`, `setup.cfg`, `setup.py`); eval snapshots
  moved to `snapshots-v2` in the cache.
- Prompt fence markers are derived from the fenced content instead of being
  random, so identical requests are identical and can be cached.
