# Roadmap

Where upgrade-impact goes after 0.1.0. Items are ordered by how much they
would change the answers developers get, and each is sized to be one focused
change with tests. Items marked **good first issue** need no knowledge of the
model side.

The held-out results in the README set the order. upgrade-impact rarely
raises a false alarm, but it called 5 of 10 sampled impact cases "no impact":
on a second reading they were a regression test the bump commit added, a
second copy of the package another dependency kept (version skew), a
transitive dependency, and two breaks the notes never mention. Making "no
impact" trustworthy comes first.

## Answers (recall on real breakage)

- [x] **Import paths as usages.** Index the module path of every import
  (`react-ace/lib/ace`, `lodash/fp`) and match claims about removed entry
  points, deep imports and `exports` map changes against them.
  *Done after 0.1.0 (ADR 0008), plus two checks from the registry's
  package.json of both versions: deep imports a new `exports` map hides, and
  `require()` of an entry that became ES-module only. On the dev split they
  found nothing and flagged nothing (README). Re-reading the react-ace case
  that motivated this item showed it was not a deep-import break.*
- [x] **Files removed from packages without an `exports` map.** A deep import
  of `pkg/lib/x` in a package with no map (or a folder mapping) resolves to
  any file, so a deleted file is not found. Listing the end version's
  tarball (only when the code has deep imports of it) would close that.
  *Done after 0.1.0 (ADR 0011): both versions' tarballs are listed, never
  extracted, only for deep imports both maps allow; a path the start version
  ships and the end version does not is "affected". It reports antd 5's
  missing `dist/antd.css` with no release notes; on the dev split it listed
  9 bumps' tarballs and found nothing and flagged nothing (README).*
- [x] **Version skew from the lock file.** A bump that another installed
  package does not follow leaves two copies; read every npm lock format,
  find ranges that accepted the old version and reject the new one, and
  claim the files where the two copies meet.
  *Done after 0.1.0 (ADR 0009). It is what the held-out octokit miss was,
  not string-addressed routes. On the dev split it raised no claim and held
  one clean bump at "review" for a peer range (README).*
- [ ] **Version skew without a type-only import.** Types imported with a
  plain `import { Api }` and values annotated in another file are listed,
  not claimed. Telling type positions from value positions in the
  tree-sitter index would let those count; `bun.lock` is not read yet.
- [ ] **String-addressed APIs.** Index string literals passed to a package's
  calls (`octokit.request("GET /projects/{id}")`, event names, config keys)
  so claims that name routes or keys can reach them. *No held-out miss
  depends on this any more (the octokit case was version skew).*
- [x] **Hold "no impact" when the notes are thin.** A major bump whose notes
  have no breaking-looking line, or that only bump a dependency ("updated
  workbox to 7"), should say "review: notes do not list breaking changes"
  rather than "no impact". Measure on new cases, not the test split.
  *Done after 0.1.0, measured on the dev split without a model (README).*
- [ ] **Measure the thin-notes checks with a model** on a dev sample, and
  look for a cheaper signal than "major with quiet notes" (for example notes
  that cover fewer of the released versions than the bump spans).
  *Two runs on 6 + 6 dev cases with qwen2.5:7b in the README: the first found
  the webpack-dev-server miss that led to following migration guides, the
  second confirmed the guide fixed it and showed the options-object gap
  (ADR 0007). A larger sample is still to do.*
- [x] **Deprecation history.** When a release note says "the deprecated `app`
  argument has now been removed", read the earlier notes (outside the bump's
  range) that introduced the deprecation and name the API and its
  replacement. This is the cause of the `httpx` `app=` false alarms in the
  README and of several "claims naming no API" cases.
  *Done after 0.1.0 (ADR 0010): the notice is shown and citable in review,
  and clears calls to the replacement it names. With qwen2.5:7b it clears
  all 36 govbr_auth `ASGITransport(app=...)` lines; on the dev split it
  fires on 1 of 120 bumps (that same httpx bump).*
- [ ] **Notices that name neither side.** httpx's own `app` notice names the
  replacement but not the API that lost `app`, so `AsyncClient(app=...)`
  stays "possible". Reading the deprecation commit's diff (the `warnings.warn`
  call sits in the API that lost the parameter) would name it.
- [x] **Follow migration-guide links.** Notes that say "see the migration
  guide" link to a page that has the actual list. Fetch linked pages in the
  package's own repository, number them like notes, and allow claims to cite
  them. *Done after 0.1.0 for guides in the package's GitHub repository
  (ADR 0006); a guide elsewhere is listed and holds "review".*
- [ ] **Migration guides on docs sites** (webpack.js.org, docs.pydantic.dev):
  fetch only the documentation host named in the package's registry metadata,
  convert the HTML to text, and keep the same limits as ADR 0006.
- [ ] **Vague claims.** A claim that names no API and no parameter ("5.0.0
  has breaking changes") is cleared when review finds nothing concrete to
  check, and its citation then lifts the quiet-major check. Such a claim
  should not count as the notes describing a break.
- [ ] **Embeddings for claims that name no symbol.** Candidate ranking for
  behaviour changes ("connections are now closed on exit") is lexical today.
  Rank the package's call sites by embedding similarity to the claim, behind
  the existing provider interface (Ollama's embedding endpoint works locally).
- [x] **Options objects passed by name.** Follow `new Server(config)` to the
  object `config` is built from, across bindings, local functions and
  relative imports, and record each key at the line that writes it.
  *Done after 0.1.0 for JavaScript and TypeScript (ADR 0007); Python's
  `Client(**settings)` with `settings` built elsewhere is not followed yet.*
- [x] **Config files (Python).** Index `pytest.ini`, `setup.cfg`, `tox.ini`,
  `pyproject.toml` tool sections and each tool's own file, so option
  renames and removed lint rules reach the line that sets them.
  *Done after 0.1.0 (ADR 0012): settings and name-like values of the
  package's sections are `config` usages. The dataset cannot measure it
  (mined bumps are of imported packages); on the dev split 3 of 61 PyPI
  bumps have such a section and no labelled fix is a config file.*
- [ ] **Widened ranges in the dataset.** `mine` reads titles by lower bound
  and skips `8 -> 8` as not a major, so the labelled set has no widened or
  upper-bound-only bump (24 of 300 recent "requirement" titles have that
  shape, ADR 0016). Resolve them with the registry as of the PR's merge date
  and mine them, so the answers on such bumps get a number.
- [ ] **Config-only bumps, measured.** Mine Dependabot PRs for ruff, mypy,
  pytest plugins and flake8 plugins whose follow-up commit edits a config
  file (today `mine` keeps only bumps of imported packages), and run the
  real-model eval on them.
- [ ] **Config files (JavaScript and JSON).** `tsconfig.json`,
  `package.json` tool keys (`jest`, `eslintConfig`, `prettier`, `babel`),
  `.babelrc`, `.eslintrc*` and keys of `jest.config.*` for a package not
  imported there; JSON needs a line-aware reader.
- [x] **Cross-module instance types.** Resolve an instance created in one
  module and used in another (`client = httpx.Client()` in `deps.py`, used in
  `routes.py`).
  *Done after 0.1.0 (ADR 0013) for module-level instances and annotated
  factories, by name, as a module and through barrels. On the dev split it
  adds 13 usages in 5 bumps, all correct by hand, and reaches no labelled
  fix line (README).*
- [ ] **Instances on objects of other modules.** `api.http.get()` where
  `Api.__init__` sets `self.http = httpx.Client()` in another module, and
  generator dependencies (`AsyncIterator[httpx.AsyncClient]` with FastAPI's
  `Depends`). Needs class attribute types exported next to module-level
  names.
- [ ] **Release notes from more places**: GitHub's compare view for packages
  with no releases and no CHANGELOG (fall back to commit subjects with
  `BREAKING` / `!:` markers, clearly labelled as weaker evidence), and
  `docs/changelog/*.rst` fragments.

## Where developers work

- [x] **PR comment from the Action**, updated in place on re-runs, as an
  opt-in input (`comment: true`), next to the job summary and annotations.
  *Done after 0.1.0 (ADR 0014): `comment: true` or `on-impact`, and the
  `upgrade-impact comment` command; mentions and issue references from the
  notes are neutralised so the comment pings no one.*
- [ ] **A comment per directory or matrix job.** Two jobs that run the
  action on one PR (a monorepo with two manifests) edit the same comment;
  a `comment-key` input added to the marker would give each its own.
- [ ] **`upgrade-impact fix`**: for affected lines, ask the model for a patch
  restricted to those lines, apply it to a worktree and run the project's tests;
  keep only patches that pass (the MCP server already gives a coding agent
  enough to do this by hand).
- [ ] **Renovate and Dependabot grouped PRs, run for real.** The parsing is
  tested on both formats but the mined dataset has no grouped PR; mine some
  and add them to the dataset.
- [ ] **Go modules and Maven** ecosystems (a new manifest parser, a registry
  lookup and a tree-sitter index each).

## Evaluation

- [ ] **A model-level comparison**: the same held-out sample with a hosted
  model (the provider interface supports OpenAI, Anthropic and Azure) and with
  a larger local one, to separate what the pipeline contributes from what the
  model contributes.
- [ ] **More labelled impact cases.** 61 impact cases in 259 bumps give wide
  intervals. Scan more repositories with `upgrade-impact mine` and
  hand-check a sample of labels for unrelated cleanup (ADR 0003).
- [ ] **Score the time to an answer** per case alongside quality, so a change
  that adds model calls has to pay for itself.

## Good first issues

- [x] **good first issue**: resolve version ranges in titles such as
  `>=0.27,<0.29` to the upper bound when the manifest diff is missing (today
  they resolve to the lower bound). *Done after 0.1.0 (ADR 0016) where the
  lower bound says nothing (an upper bound only, or a widened range), from
  the manifest diff or the title: each side is the newest release its range
  allows. A lower bound that moves is still the version, which is what the
  bot chose.*
- [ ] **The old version from the lock file.** A widened range's old side is
  the newest release the old range allows; `poetry.lock`, `uv.lock` or
  `package-lock.json` at the PR's base can say the project is on an older
  one, and the notes should start there.
- [x] **good first issue**: read `.nvmrc`, `.python-version` and the CI
  matrix as extra evidence for the runtime floor (only the root manifest is
  read today). *Done after 0.1.0 (ADR 0015), with `.tool-versions`, the
  Dockerfile and only CI jobs that install dependencies.*
- [ ] **good first issue**: read the runtime from GitLab CI (`image:
  node:20`), `mise.toml` and Volta's `volta.node` the same way
  (`src/upgrade_impact/runtime_pins.py`).
- [ ] **Local composite actions in CI jobs.** A job that installs its
  dependencies inside `uses: ./.github/actions/setup` does not count today;
  read the action's `action.yml` steps the same way.
- [x] **Import names from the wheel.** Import names that differ from the
  project name come from a fixed table (`KNOWN_IMPORT_NAMES`); the live test
  on pypa/pip-audit#920 found no usage until `cyclonedx-python-lib` →
  `cyclonedx` was added. The top-level modules in the wheel's `RECORD` (one
  range request on PyPI) would answer it for every package.
  *Done after 0.1.0 (ADR 0017), from the zip's central directory of both
  versions' wheels. On 300 real Dependabot titles the old names matched
  nothing for 14 of 136 PyPI packages (README).*
- [ ] **Mine with the wheel's import names.** `mine` keeps a bump only when
  the old names find an import at the snapshot, so bumps of `markdown-it-py`,
  `pytest-xdist` or `types-*` packages never entered the labelled set. Mining
  with `resolve_import_names` (and pinning the names in each case) would let
  the eval score them.
- [ ] **Meta-packages.** A wheel that installs no module (fastmcp 4) depends
  on the distribution that does; reading its `Requires-Dist` from PyPI's
  metadata and that distribution's wheel would name it instead of guessing.
- [ ] **good first issue**: add more token formats to the secret redaction
  (`src/upgrade_impact/redact.py`) with a test per format.
- [ ] **good first issue**: `--format sarif`, so affected lines show up in
  GitHub code scanning.
- [ ] **good first issue**: add list prices for more hosted models to the
  cost table, each with a source link in a comment.
