# ADR 0015: The runtime floor is the lowest version the project runs or tests on

Status: accepted (maintenance, 2026-12-26)

## Context

"Drop support for Node.js 18" names no API, so it is settled by comparing it
with the project's runtime floor (ADR 0004). That floor came from the root
manifest only: `engines.node`, `requires-python`, Poetry's `python`,
`python_requires`. Two things were wrong with that:

- **The manifest can be more optimistic than CI.** expressjs/express declares
  `"node": ">= 18"` and still runs a `legacy` workflow on Node 16 and 17 for
  every pull request. A bump whose notes say "drop Node 16" was settled as
  not affected from the manifest, and then broke that workflow.
- **Applications often declare nothing.** A service with no `engines` field
  but an `.nvmrc` of 22, a `FROM node:24` Dockerfile and a CI job on Node 24
  got "the project declares no node version, so check which versions you
  support", and the bump stayed at "review" for a question the repository
  answers. On the dataset's dev split 23 of 120 bumps had no declared floor.

## Decision

- `runtime_pins.py` reads the other places that name a runtime, each version
  as a `Floor` that cites its file and line, with a `kind`:
  - `pinned`: `.nvmrc`, `.node-version`, `.python-version`, `.tool-versions`
    (`nodejs` / `python` lines), and `runtime.txt` in Heroku's
    `python-3.x.y` form only (a bare `3.8` there is Netlify's docs-build pin;
    fastapi-pagination has one while requiring Python >= 3.10);
  - `image`: the root `Dockerfile`'s `FROM node:<tag>` / `FROM python:<tag>`
    (every stage, `--platform` and `docker.io/library/` allowed);
  - `ci`: every `node-version` / `python-version` input of a step in
    `.github/workflows/*.yml`, whatever the action (setup-node, setup-python,
    setup-uv, setup-miniconda), with `${{ matrix.x }}` resolved against the
    job's matrix list, `include` entries and single-key `exclude` entries, and
    `${{ env.x }}` against the step's, job's and workflow's `env`.
- **Only jobs that install the project's dependencies count.** A job counts
  if one of its `run:` lines runs `npm ci` / `npm install` (not `-g`),
  `yarn [install]`, `pnpm install`, `bun install`, or `uv sync` / `uv run`,
  `poetry install`, `pdm install`, `pipenv install`, `tox`, `nox`, `hatch
  run`, or a `pip install` of the project (`-e`, `-r`, `.`, a wheel). The
  first dev-split run without this rule changed 15 verdicts, and reading them
  showed most were wrong: alphagov/govuk-frontend sets up Node 4 and 8 only to
  `npm install -g node-sass@3` and compile its stylesheets, and Node 12.18 to
  `require.resolve` its built package. Those jobs never run a bumped
  dependency on that Node.
- **The check uses the lowest of all of them**, the manifest included. A
  requirement is met only if every place meets it. On a tie the manifest is
  the one cited. The report's `runtime` keeps `path`, `line` and the new
  `kind` of the lowest place and lists every place in `checked`; the reason
  says which kind it is ("your CI (.github/workflows/legacy.yml) still tests
  node 16; the new version needs node > 16", "the project declares no node
  version, but your .nvmrc pins node 22, which already meets node > 18").
- **A pin, image tag or CI input names a release line, a specifier names its
  first release.** `node-version: 22` installs the newest 22.x, so it meets
  ">= 22.12" (the `require(esm)` floor of ADR 0008 included); `">=22"` in a
  manifest allows 22.0.0, so it does not. Missing parts of a `kind != declared`
  version are read as "newest" when comparing and when picking the lowest.
- With a declared floor this can only make the check stricter: if the
  combined floor meets a requirement, the manifest alone meets it too (a
  parametrised test checks 150 combinations). Without one, pins and CI give a
  floor where there was none, which is the only way it becomes more lenient.
- A requirement a place does not meet adds an annotation (`notice`) on that
  line, so the workflow matrix entry or `.nvmrc` that needs changing is
  marked in the PR.
- Downloads of a PR's code and dataset snapshots keep these files (cache keys
  `v4` and `snapshots-v4`). The miner does not treat them as code: a fix that
  only edits a workflow is still not a code label, so the dataset is
  unchanged.

## Consequences

- Measured without a model (`scripts/runtime_scan.py`), comparing each
  project's floor with the bumped version's own published requirement
  (`engines.node` / `Requires-Python`) as a stand-in for a note line: on the
  dev split, all 97 bumps with a declared floor kept their verdict, and 12 of
  the 23 without one now have a floor (11 meet the requirement, 1 does not:
  apify/crawlee's release workflow tests Node 18 against file-type's `>=20`).
  On the held-out test split, run once after the rule was fixed: 1 of 106
  bumps with a declared floor changed (octokit/core.js declares `>= 18`, its
  `update-prettier` workflow runs `npm ci` on Node 16, vite needs 18), and 17
  of 33 without one now have a floor that meets the requirement.
- Release notes are not read by the scan, so it measures the floor, not
  answers; the dataset's labels come from code fixes, not runtime breakage.
- Not read: workflows outside `.github/workflows`, reusable workflows and
  local composite actions (a job whose install happens inside `uses:
  ./.github/actions/setup` does not count), GitLab CI and other CI systems,
  `mise.toml`, `volta` in `package.json`, `engines` of workspace packages,
  Dockerfiles outside the root, and expressions other than one `matrix.*`
  or `env.*` reference (`fromJSON(...)` matrices are skipped, not guessed).
- A job that sets up an old runtime and then installs only some packages
  (`npm ci --workspace docs`) still counts; the reason names the file, so a
  reviewer can tell.
