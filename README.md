# upgrade-impact

**Does this Dependabot or Renovate bump touch your code, where, and why?**
upgrade-impact reads the release notes between the two versions, turns them into
breaking-change claims with a language model, finds the lines in your repository
that use what changed, and cites both sides: a release-note line and a code line,
each verified by code. If nothing is affected, it says so and tells you why.

> **Status: 0.1.0.** Works end to end for PyPI and npm bumps on Python and
> JavaScript/TypeScript code, as a CLI, a
> [GitHub Action](#in-ci-the-github-action) and an
> [MCP server](#for-coding-agents-the-mcp-server) for Claude Code, Cursor and
> VS Code. Scored once on a held-out split of real bump PRs against grep and
> naive-prompt baselines: see [Evaluation](#held-out-results-v010) for what it
> does well (few false alarms, cited answers) and where it still misses.

## What it does

`uriyyo/fastapi-pagination#1373` bumped httpx from 0.27.2 to 0.28.0,
and the maintainer pushed a fix to the same PR (`81a3960`, "Remove usage of
deprecated app param"). Pointed at the Dependabot commit, before that fix, with
qwen2.5:7b on Ollama (CPU, no API key):

```text
$ upgrade-impact check https://github.com/uriyyo/fastapi-pagination/pull/1373 \
    --ref e14c865aebed311824f192cefe16e9e64a9ade19 --model qwen2.5:7b
upgrade-impact: httpx 0.27.2 -> 0.28.0 (pypi)
release notes: 0.28.0 from github-release (17 lines)
code: 2 usage(s) of httpx in 1 file(s); 100 Python file(s) scanned
REVIEW: possible impact; read the matched lines
why review: 1 claim(s) with possible matches
4 breaking change(s): 0 affected, 1 possible, 0 need review, 3 not used by your code

[possible] C4 removed: The `app` argument has been removed.
  notes N11 (0.28.0): "* The deprecated `app` argument has now been removed."
  earlier N18 (0.27.0, deprecation notice): "* The `app=...` shortcut has been deprecated. Use the explicit style of `transport=httpx.WSGITransport()` or `transport=httpx.ASGITransport()` instead."
  symbols: app=
  tests/conftest.py:271  async with LifespanManager(app), AsyncClient(app=app, base_url="http://testserver", timeout=60) as c:  (passes app to httpx.AsyncClient; the notes do not say which API lost it)
      model said affected, but the notes do not name what this line uses (it named 'httpx.AsyncClient'), so it counts as unclear: The code directly passes the `app` argument to `httpx.AsyncClient`, which is the API that lost the `app` argument according to the notes.

[not_found] C1 deprecated: The `verify` argument as a string is deprecated and will raise warnings.
  notes N6 (0.28.0): "* The `verify` argument as a string argument is now deprecated and will raise warnings."
  symbols: verify=

[not_found] C2 deprecated: The `cert` argument is deprecated and will raise warnings.
  notes N7 (0.28.0): "* The `cert` argument is now deprecated and will raise warnings."
  symbols: cert=

[not_found] C3 removed: The `proxies` argument has been removed.
  notes N10 (0.28.0): "* The deprecated `proxies` argument has now been removed."
  earlier N19 (0.26.0, deprecation notice): "* The `proxy` argument was added. You should use the `proxy` argument instead of the deprecated `proxies`, or use `mounts=` for more complex configurations. (#2879)"
  earlier N20 (0.26.0, deprecation notice): "* The `proxies` argument is now deprecated. It will still continue to work, but it will be removed in the future. (#2879)"
  symbols: proxies=

model: ollama qwen2.5:7b, 1 call(s), 884 in / 319 out tokens, 61.3 s
code review: ollama qwen2.5:7b, 1 call(s), 851 in / 140 out tokens, 36.4 s
warning: C4: 1 'affected' verdict(s) did not name, from the notes, the API the line uses, and count as unclear

note: analysed uriyyo/fastapi-pagination at e14c865aebed (downloaded source files)
```

`tests/conftest.py:271` is the line the maintainer changed. Every claim quotes the
release-note line it comes from, and the quotes were checked against the notes.
The `proxies`, `verify` and `cert` changes are "not used": no call passes those
arguments. The `app` line stays "possible": 0.28.0 says only that "the deprecated
`app` argument" was removed, so the tool reads the notice that deprecated it
(`earlier N18`, from 0.27.0, outside the bump's range). That notice names the
replacement, `ASGITransport`, but not the API that lost `app`. The review step
named `httpx.AsyncClient`, which is right, but neither note says so, and a
verdict on a parameter-only change only counts when the notes name the API the
line calls. So it stays a question for you rather than a guess.

The notice settles the second demo PR, `cereja-project/govbr_auth#53` (httpx 0.27
to 0.28.1, merged with manifest changes only). Its 36 `app=` calls are all
`ASGITransport(app=...)`, the replacement the notice names, so all 36 are cleared
with the notice as the reason and no model call (ADR 0010). Before, with
qwen2.5:7b, the review read 12 of them, cleared 6, and 30 stayed "possible"; the
bump took 5 model calls (9,451 tokens in, 3,119 out). Now it takes 3 calls
(5,127 in, 1,659 out), and no `app` line is left to check by hand. It is still
"review", for another reason: the model read 0.28.1's "Fix SSL case where
`verify=False` together with client side certificates" as a behaviour change
naming no API.

Freeing that review budget exposed a weaker check. qwen2.5:3b also cleared
all 36, but then had calls to spare for "JSON request bodies use a compact
representation". It called two `response.json()` lines affected, with
verified citations, and the clean bump became "affected". The word "JSON"
names the `json=` argument of a request, not the response method that happens
to share it. A word the notes use in prose now confirms a line only through
an argument the line passes; a method has to be written as code in the notes
(ADR 0002, amendment). On the next run the JSON claim's two "affected"
verdicts counted as unclear and the bump was "review" again (qwen2.5:3b
extracted 14 claims that time instead of 5, so the two runs are not a
controlled comparison).

The outputs are from the [`real-model` workflow](.github/workflows/real-model.yml):
[run 48552860163](https://github.com/xeeshan16/upgrade-impact/actions/runs/48552860163)
(commit `c93315d`, the sample above) and
[run 48558128875](https://github.com/xeeshan16/upgrade-impact/actions/runs/48558128875)
(`486c8d5`, with the JSON fix; same fastapi-pagination output). The earlier
numbers are from
[run 48309327863](https://github.com/xeeshan16/upgrade-impact/actions/runs/48309327863).
These are two hand-picked PRs, not an evaluation; see
[Evaluation](#evaluation) for the labelled dataset and baselines.

## Quick start (5 minutes)

```bash
# 1. Install (Python 3.11+). Not on PyPI yet, so install from the repository:
uv tool install git+https://github.com/xeeshan16/upgrade-impact
# or: pipx install git+https://github.com/xeeshan16/upgrade-impact

# 2. A model. Local and free (default):
ollama pull qwen2.5:7b
#    ...or a hosted one: export OPENAI_API_KEY=... / ANTHROPIC_API_KEY=...

# 3. Check a bump PR (its code is downloaded; or run inside your checkout):
export GITHUB_TOKEN=...   # optional for public repos, raises the rate limit
upgrade-impact check https://github.com/you/app/pull/42

# Or check a bump you are about to make, against the current directory:
upgrade-impact check --package httpx --from 0.27.2 --to 0.28.1
git diff main -- requirements.txt | upgrade-impact check -
```

`--format markdown` writes a table for a job summary (`upgrade-impact comment`
posts it on the PR, see below);
`--format json` writes the full report. `--no-llm` skips the model and shows
which release notes were found and where the package is used.

Grouped PRs ("Bump the pip group with 5 updates") are checked package by
package, four at a time (`--jobs`), and listed worst first; `--only httpx`
picks packages. `--max-seconds 600` bounds a check: model stages not started by
then are skipped and those packages say "review". For scripts:
`--json-out`, `--summary-file`, `--annotate` (GitHub annotations) and
`--fail-on affected|review|unknown`, which exits with code 3 when the verdict
is that or worse.

With Docker instead (the image is built and smoke-tested in CI, not published):

```bash
docker build -t upgrade-impact https://github.com/xeeshan16/upgrade-impact.git
docker run --rm -v "$PWD:/work" -e GITHUB_TOKEN \
  -e OLLAMA_HOST=http://host.docker.internal:11434 --add-host=host.docker.internal:host-gateway \
  upgrade-impact check --package httpx --from 0.27.2 --to 0.28.1
```

## In CI: the GitHub Action

Copy [examples/workflows/upgrade-impact.yml](examples/workflows/upgrade-impact.yml)
to `.github/workflows/`. On every Dependabot or Renovate PR it writes the
report to the job summary, puts a warning on each affected line and a notice on
each possible one, can keep one PR comment up to date, and can fail the check:

```yaml
- uses: actions/checkout@v4
- uses: actions/setup-python@v5
  with:
    python-version: "3.12"
- id: impact
  uses: xeeshan16/upgrade-impact@main
  env:
    ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}  # or OPENAI_API_KEY, Azure, base-url
  with:
    fail-on: affected        # never (default), affected, review or unknown
    comment: on-impact       # false (default), true or on-impact
- run: echo "${{ steps.impact.outputs.verdict }}"
```

| Input | Default | |
|---|---|---|
| `pr-url` | the triggering PR | any GitHub PR URL |
| `ref` | checkout / PR head | analyse the code at this commit |
| `only` | all packages | packages of a grouped PR (space or comma separated) |
| `provider`, `model`, `base-url` | from the step's env | as in [Configuration](#configuration) |
| `no-llm` | `false` | never call a model |
| `fail-on` | `never` | `affected`, `review`, `unknown` |
| `annotate` | `true` | line annotations |
| `comment` | `false` | `true`: post the report as a PR comment and edit that comment on re-runs; `on-impact`: the same, but a clean bump gets no new comment |

Outputs: `verdict` (`affected`, `review`, `unknown`, `no-impact`, or `error`),
`affected-lines`, `packages`, `report-json` (path to the full report) and
`comment-url`.

The comment needs `pull-requests: write` in the workflow's `permissions`.
A workflow that Dependabot triggers gets a read-only token unless its
`permissions` raise it, and one that a fork's PR triggers cannot write at
all; when GitHub refuses, the step logs a warning and keeps its verdict. The
comment quotes release notes and code, so before posting, mentions
(`@octokit/...`) and issue references (`#123`, `owner/repo#123`, links to
issues and PRs) outside code spans are neutralised: the comment notifies no
one and adds no "mentioned this" event to upstream issues (ADR 0014). Re-runs
find the comment by a marker on its first line, among comments by the token's
own account (by a bot, for the Actions token, which cannot say whose it is).
Outside Actions, `upgrade-impact comment <PR URL> --report
report.json` does the same with `GITHUB_TOKEN`, and `--dry-run` prints the
body without calling GitHub.
Workflows that Dependabot triggers do not see repository secrets, so add the
API key as a Dependabot secret too, or point `base-url` at a model server you
run. With no model configured the action says so and runs the no-model check
(breaking-looking note lines and import sites) instead of failing. CI runs the
action on the real fastapi-pagination PR on every push
([`action` job](.github/workflows/ci.yml)).

## For coding agents: the MCP server

`upgrade-impact mcp` serves three tools over stdio:

| Tool | Model? | What it returns |
|---|---|---|
| `assess_bump` | yes | for a PR URL, a manifest diff, or package + versions: each breaking change with its quoted note line, the code lines it reaches, and a verdict per package |
| `find_usages` | no | every import, call (with keyword arguments or options), attribute and method use of a package (Python import names read from the newest wheel on PyPI unless given) |
| `get_release_notes` | no | numbered release notes between two versions, breaking-looking and instruction-like lines marked |

Claude Code:

```bash
claude mcp add upgrade-impact -- uvx --from git+https://github.com/xeeshan16/upgrade-impact upgrade-impact mcp
```

Cursor and VS Code: copy [examples/mcp/cursor.mcp.json](examples/mcp/cursor.mcp.json)
to `.cursor/mcp.json` or [examples/mcp/vscode.mcp.json](examples/mcp/vscode.mcp.json)
to `.vscode/mcp.json` ([Claude Code JSON](examples/mcp/claude-code.mcp.json) too).
The server reads code only under its working directory (or the directories in
`UPGRADE_IMPACT_MCP_ROOTS`), runs model calls one at a time, labels release-note
text as untrusted and flags lines that read like instructions to a model. Then
ask: *"Is the axios bump in PR #212 safe to merge? Fix whatever it breaks."*

## How it works

```mermaid
flowchart LR
  PR[PR URL / manifest diff / flags] --> B[Resolve bumps<br/>manifest diff > PR body tables > title]
  B --> R[Registry lookup<br/>PyPI / npm -> GitHub repo]
  R --> N[Release notes in range<br/>GitHub Releases, CHANGELOG, PR body,<br/>linked migration guides]
  N --> X[LLM extraction<br/>numbered, fenced notes -> JSON claims]
  X --> V[Verify citations<br/>quote on cited line, symbols in notes]
  PR --> C[Code<br/>local checkout or PR tarball]
  C --> I[Usage index<br/>Python ast / JS+TS tree-sitter]
  V --> U[Unclaimed breaking-looking lines<br/>runtime floor check, then a second reading]
  U --> M[Deterministic matching<br/>+ runtime floor for runtime claims]
  V --> M
  I --> M
  M --> A[LLM review of uncertain matches<br/>code window + note lines -> cited verdicts]
  A --> W[Verify both citations<br/>unverified = unclear]
  W --> O[Report: affected / possible / needs review / not used]
```

1. **Bump.** Manifest diffs give exact names and versions; the PR body
   (Renovate's table, Dependabot's group table and "Updates `pkg` from A to B"
   lines, skipping the notes Dependabot quotes) and the title fill the gaps
   (lock-file-only PRs). A range whose lower bound does not move (`numpy<2`
   to `numpy<3`, or Dependabot's widened `pytest>=8,<9` to `>=8,<10`) is read
   from the registry instead: each side is the newest release its range
   allows, and the report says so (ADR 0016). A grouped PR gives one bump per package, each with its
   own slice of the PR body as last-resort notes, and the PR's verdict is the
   worst of them.
2. **Release notes.** The package's repository comes from PyPI `project_urls` or
   npm `repository`. Each version in `(from, to]` takes its GitHub release body,
   or its CHANGELOG section when the release is missing or just says "see
   CHANGELOG". Pre-releases are skipped unless you are upgrading to one. On a
   major bump, a migration guide the notes link to (webpack-dev-server 5.0.0's
   entry is only "[Migration Guide and Changes](…/migration-v5.md)") is read
   when it lives in the package's own GitHub repository, and its lines become
   notes like any other. A guide hosted elsewhere is not fetched; it is listed
   and keeps the bump at "review". See
   [ADR 0006](docs/adr/0006-following-migration-guides.md). A line that
   removes something it says was deprecated ("the deprecated `app` argument
   has now been removed") sends the tool to the 30 releases before the bump
   for the notice that deprecated it. Those lines are kept apart from the
   notes: they are never claims, but they are shown under the claim, given to
   the review step, and they clear calls to the replacement they name. See
   [ADR 0010](docs/adr/0010-deprecation-history.md).
3. **Claims.** The notes go to the model as numbered lines between fence
   markers derived from their content, with a JSON schema. Each claim must quote the line it comes
   from. Quotes that aren't on the cited line drop the claim; symbols the notes
   never mention are set aside. See [ADR 0001](docs/adr/0001-verified-claims-then-deterministic-matching.md).
4. **Code.** A Python package's import names are read from the file list of
   both versions' wheels on PyPI (only the zip's directory, with range
   requests), so `markdown-it-py` is looked for as `markdown_it` and
   `types-PyYAML` as `yaml`; when no wheel can say, the report says the name
   was guessed. See [ADR 0017](docs/adr/0017-import-names-from-the-wheel.md).
   Python files are parsed with `ast`: `import httpx as h` then
   `h.AsyncClient(timeout=5)` is a call to `httpx.AsyncClient` with keyword
   `timeout`, and `c = httpx.Client()` makes `c.get(url)` a call to
   `httpx.Client.get`. That also works across modules: a client created at
   module level in `app/deps.py`, or returned by an annotated factory
   (`def get_client() -> httpx.AsyncClient`), makes `client.get(...)` a call
   in every module that imports it (`from .deps import client`,
   `from app import deps`, barrels), with the defining line in the match.
   See [ADR 0013](docs/adr/0013-instances-shared-between-modules.md).
   JavaScript and TypeScript are parsed with tree-sitter:
   `axios.get(url, { timeout: 5 })` passes `timeout`, `<QueryClientProvider
   client={qc}>` passes `client`, `require` and barrel re-exports are followed.
   Options built elsewhere and passed by name (`new WebpackDevServer(config)`,
   with `config` returned by a function in another module) are followed to
   the line that writes each key, so "the `https` option was removed" points
   at `https: getHttpsConfig(),` in a config file that never imports the
   package. See [ADR 0007](docs/adr/0007-following-options-objects.md).
   For a Python package, the config sections it reads are indexed too
   (`[tool.ruff.lint]`, `[tool.pytest.ini_options]`, `[tool:pytest]`,
   `[mypy]`, `ruff.toml`, `.flake8`, …; plugins read their host's section):
   each setting at the line that writes it, and each name-like value
   (`ANN101` in `select`, `--strict-markers` in `addopts`). So a removed
   lint rule or a renamed setting reaches a project that never imports the
   tool. See [ADR 0012](docs/adr/0012-config-files-as-usages.md).
   Virtualenvs, `node_modules`, `site-packages` and build output are skipped.
5. **Matching.** A claim about a parameter only matches calls that pass it (or
   forward `**kwargs`); removed and renamed symbols match any use; behaviour
   changes on a used symbol are "possible"; claims that name nothing are "needs
   review" when the package is used at all. Every import records the module
   path it loads, so a claim about a module path (`lib/ace`, `pkg.contrib`)
   reaches the imports, re-exports and `jest.mock`/`vi.mock` calls of it.
   For npm, two checks need no notes at all: the registry's package.json of
   both versions says whether a deep import the code uses is still in the
   `exports` map, and whether a `require()`d entry lost its CommonJS build.
   They report as `package.json` claims (`M1`, …), with or without a model.
   See [ADR 0008](docs/adr/0008-entry-points-from-published-manifests.md).
   When both maps allow a deep import (no `exports` field, or a pattern that
   covers it), the two versions' tarballs are listed, never extracted, and a
   file the start version ships and the end version does not is a `tarball`
   claim: antd 5 no longer ships `dist/antd.css`. See
   [ADR 0011](docs/adr/0011-files-a-package-no-longer-ships.md).
   The project's lock file (npm, Yarn or pnpm) says which other installed
   packages accepted the old version and reject the new one: after the bump
   they keep a second copy. Where a file imports such a package and also
   imports the bumped one type-only (or checks `instanceof` against it), the
   two copies meet, and that is a `lockfile` claim (`L1`, …); a peer range
   left behind holds "review". See
   [ADR 0009](docs/adr/0009-version-skew-from-lock-files.md).
6. **Review.** Every match that is not certain goes back to the model with a
   numbered window of the code and the note lines around the claim. It answers
   affected / not affected / unclear per line, citing a code line and a note
   line; both quotes are checked. A verdict that fails the check counts as
   unclear, so an unverified "not affected" never hides a line, and cleared
   lines stay in the report with the reason. See
   [ADR 0002](docs/adr/0002-model-review-of-candidates-with-two-sided-citations.md).
   Replies are cached on disk, so a re-run costs nothing.
7. **Earning "no impact".** A note line that reads like a breaking change and
   that no claim cites holds the bump at "review", because small models skip
   lines. Such a line can leave that list three ways: it is a section heading;
   it is a runtime drop ("Drop support for Node.js 18") that the lowest
   runtime the project names already meets: its declared floor
   (`engines.node`, `requires-python`, `python_requires`), its `.nvmrc` /
   `.python-version` / `.tool-versions`, its Dockerfile's `FROM` and the
   versions its CI jobs install dependencies on
   ([ADR 0015](docs/adr/0015-runtimes-the-project-runs-and-tests-on.md)),
   which is checked by code and cites that line; or a
   second, focused model reading (20 lines per call) quotes the line and says
   it does not change the package's API, and the line names nothing your code
   uses from the package. A "yes" in that reading becomes a claim like any
   other. Runtime claims are checked against the same floor. Every ruled-out
   line is listed with who ruled it out and why, and the report says what
   keeps a bump at "review". Silence is not enough either: a major version
   whose notes list no breaking change, and a note line that raises a
   dependency to a new major ("Updated workbox to 7"), keep the bump at
   "review" with that reason. See
   [ADR 0004](docs/adr/0004-earning-no-impact.md).
8. **Untrusted notes.** Release notes and PR bodies are written by whoever
   publishes the package. They are fenced with a content-derived marker and
   called data, every claim must quote them, and lines that read like
   instructions to a model (or try to close the fence, or speak the tool's
   JSON) are flagged: a flagged line can't be ruled out and keeps the bump
   from "no impact". Code shown to a model for review has secrets redacted
   first. The full threat model is [ADR 0005](docs/adr/0005-threat-model.md).

## Evaluation

Does it beat grep? `upgrade-impact eval` answers that on real PRs.

**Dataset** ([data/](data/README.md)): 259 merged Dependabot and Renovate PRs
from 51 public repositories, mined from git history by `upgrade-impact mine`.
61 are *impact* cases: a maintainer pushed code onto the bump PR, and the lines
they changed are the labels. 198 merged with manifest changes only. Only majors
(or 0.x minors) of packages the code imports count, and the dev and held-out
test splits never share a repository
([ADR 0003](docs/adr/0003-labels-from-human-follow-up-commits.md)).

**Systems**, all on the same code snapshot and the same cached release notes:

| System | What it flags |
|---|---|
| `upgrade-impact` | affected lines (strict), plus "possible" ones (lenient) |
| `import-grep` | every line that imports the package |
| `symbol-grep` | identifiers quoted on breaking-looking note lines, grepped in importing files |
| `naive-prompt` | one model call with the notes and the importing files, no verification |

**Metrics**: file precision and recall, hunk recall (a predicted line within
two lines of a fixed hunk), detection (impact cases with at least one right
file), false alarms (clean bumps with anything flagged), lines flagged per
case, model calls and tokens. 95% intervals resample repositories.

```bash
uv run upgrade-impact eval data/cases.jsonl --split dev --model qwen2.5:7b
uv run upgrade-impact eval data/cases.jsonl --split dev --no-llm   # no-model systems only
# the held-out numbers below:
uv run upgrade-impact eval data/cases.jsonl --split test --per-label 10 --model qwen2.5:7b
```

### Held-out results (v0.1.0)

Scored once on the held-out **test split** (139 bumps from 29 repositories, 38
impact and 101 clean; no repository is shared with the dev split used during
development). Nothing below was tuned on these cases.

**With a real model, on a fixed sample of the test split**: 10 impact and 10
clean cases from 15 repositories, picked by a hash of the case id. qwen2.5:7b
on Ollama on a CPU GitHub runner; the tool's default settings except at most 3
uncached review calls per bump (`UPGRADE_IMPACT_MAX_REVIEW_CALLS=3`), a 1,200 s
per-call timeout and 1 retry; no cached replies; a line hit is within 2 lines
of a fixed hunk
([run 46001813142](https://github.com/xeeshan16/upgrade-impact/actions/runs/46001813142),
commit `b8198a6`). 95% intervals resample repositories.

| System | Scoring | File precision | File recall | Hunk recall | Detected | False alarms | Lines/case |
|---|---|---|---|---|---|---|---|
| upgrade-impact | strict | 50.0% (0-100) | 8.7% (0-21) | 5.8% (0-10) | 20.0% (0-50) | **0.0%** (0-0) | 0.3 |
| upgrade-impact | lenient | 33.3% (16-100) | 21.7% (7-44) | 8.7% (0-16) | 40.0% (14-60) | 10.0% (0-33) | 3.1 |
| import-grep | strict | 16.1% (12-37) | 82.6% (62-94) | 7.7% (3-13) | 90.0% (67-100) | 100.0% | 10.4 |
| symbol-grep | strict | 35.3% (23-100) | 26.1% (0-54) | 10.6% (0-23) | 40.0% (0-75) | 40.0% (0-75) | 6.5 |
| naive-prompt | strict | 40.0% (0-100) | 8.7% (0-28) | 1.0% (0-7) | 20.0% (0-50) | 50.0% (17-88) | 0.7 |

*Strict* counts only "affected" lines; *lenient* adds "possible" ones.
upgrade-impact made 71 model calls (111,196 input / 33,180 output tokens),
about 12.5 minutes per bump on the CPU runner; the naive prompt made 20.

**Without a model, on the whole test split** (all 139 cases,
[run 46002112645](https://github.com/xeeshan16/upgrade-impact/actions/runs/46002112645)):

| System | File precision | File recall | Hunk recall | Detected | False alarms | Lines/case |
|---|---|---|---|---|---|---|
| import-grep | 6.4% (4-9) | 43.9% (31-80) | 2.7% (1-13) | 86.8% (75-96) | 100.0% | 21.9 |
| symbol-grep | 8.3% (5-21) | 19.7% (12-46) | 8.9% (6-26) | 44.7% (29-60) | 25.7% (18-34) | 88.7 |

**What this says.**

- *Its warnings are worth reading.* On the 10 clean bumps upgrade-impact
  flagged no line as affected, while grepping imports flagged every one,
  grepping the notes' identifiers flagged 4 and the single naive prompt 5. On
  the whole split, symbol-grep's 89 lines per case is what a reviewer would
  otherwise read.
- *It misses most real breakage.* It detected 2 of 10 impact cases strictly
  and 4 of 10 counting "possible" lines; import-grep found the right file in 9
  of 10, at the price of flagging every clean bump.
- *"No impact" is not yet safe to trust on its own.* Of the 10 bumps it
  called "no impact", 5 were impact cases. Reading those five: a regression
  test the bump commit added for react-ace 15 (labelled as the fix, but
  superset imports only `react-ace` itself; this was first misread as a
  broken `react-ace/lib/ace` deep import and corrected after 0.1.0, see
  [ADR 0008](docs/adr/0008-entry-points-from-published-manifests.md)),
  a second copy of `@octokit/plugin-rest-endpoint-methods` left behind
  by another dependency (first filed as "REST routes the code calls as
  strings"; corrected after 0.1.0, see
  [ADR 0009](docs/adr/0009-version-skew-from-lock-files.md)), a breaking change in a
  transitive dependency (`vite-plugin-pwa` via workbox), and two packages
  whose notes (4 and 8 lines) describe no breaking change at all (the labels
  are the lines a maintainer changed on the PR, which can include related
  cleanup; ADR 0003). On the clean bumps it answered "no impact" 5
  times and "review" 5 times; 1 impact case had no release notes ("unknown").
- 20 cases give wide intervals; treat the sample rows as a direction, not a
  ranking. These failure causes were found by reading held-out output, so a
  fix for them has to be measured on new cases (see the
  [roadmap](docs/ROADMAP.md)).

### After 0.1.0: thin release notes and migration guides (dev split)

Two of the five wrong "no impact" answers above were majors whose notes
describe no break, and one was a dependency raised to a new major. Since
0.1.0 both hold the bump at "review" (ADR 0004, amendment). Measured on the
whole **dev split** (120 bumps from 22 repositories, 23 impact and 97 clean;
the held-out split is not re-scored for a fix found by reading it) with the
tool's no-model path, which `eval --no-llm` now reports as
`upgrade-impact (no model)`
([run 46888184841](https://github.com/xeeshan16/upgrade-impact/actions/runs/46888184841),
commit `d594c87`):

| Check | Impact cases it alone holds at "review" | Clean cases it alone holds |
|---|---|---|
| major version, notes list no breaking change | 4 of 23 | 12 of 97 |
| a dependency raised to a new major | 0 of 23 | 1 of 97 |

Without the model, "no impact" answers went from 31 (5 of them impact cases)
to 14 (1 impact case): the checks remove 4 of the 5 wrong ones and cost 13 of
the 26 right ones, which become "review". The dependency check fires on 3
impact and 12 clean bumps, but always alongside another cause except once,
so on this split it is cheap and earns nothing measurable; it is kept for the
held-out case that motivated it. With a model, "thin notes" fires only when
extraction also finds no claim; a first measurement follows.

**With a model** (qwen2.5:7b on Ollama, a fixed sample of 6 impact + 6 clean
dev bumps from 9 repositories, commit `bc9babe`,
[run 46890484334](https://github.com/xeeshan16/upgrade-impact/actions/runs/46890484334);
all 47 model replies came from the on-disk reply cache that earlier real
qwen2.5:7b runs recorded for the identical requests):

| | affected | review | no impact | unknown |
|---|---|---|---|---|
| 6 impact bumps | 1 | 3 | 1 | 1 (no notes) |
| 6 clean bumps | 0 | 4 | 2 | 0 |

Of the 4 clean bumps at "review", "thin notes" alone held 1 (fastify-swagger's
tsd bump, 4 lines of notes), a dependency major alone held 1, and claims
naming no API held the other 2. Neither new check turned a wrong answer
into a right one on this sample. The one wrong "no impact" was mdn/yari's
webpack-dev-server 4.15.1 -> 5.0.2: the 5.0.0 notes are only a link to the
migration guide, the model cited that line for a claim naming no API ("5.0.0
was released with potential breaking changes"), review cleared the one call
against it, and the verified claim lifted the "thin notes" check. The guide
lists `https` -> `server` and `cacert` -> `ca`, which is what the project's fix
changed. Twelve cases are a direction, not a rate.

That case is why migration guides are now followed (ADR 0006). On its notes
as the CHANGELOG gives them (checked locally, no model), the bump now reads
48 note lines instead of 6, and 9 of them read like breaking changes
(`listen` and `close` removed, `https`/`http2` -> `server`, `cacert` -> `ca`,
`magicHtml` removed), so it can no longer be cleared by a claim that names
nothing. A regression test replays the exact failure shape.

What following guides costs, on the whole dev split without a model
([run 47111229766](https://github.com/xeeshan16/upgrade-impact/actions/runs/47111229766),
commit `9b51549`, against
[run 46888184841](https://github.com/xeeshan16/upgrade-impact/actions/runs/46888184841)
the day before): guides were read for 2 of 23 impact bumps and 0 of 97 clean
ones; a guide was linked but not read (a docs site) for 2 impact and 2 clean
bumps, each time alongside another cause. Every verdict stayed the same. One
impact bump that only the "thin notes" check held is now held by the guide's
unclaimed breaking lines instead, so a reviewer gets the lines to check
rather than "the notes say nothing".

**With the guide, and a model** (qwen2.5:7b, the same 6 + 6 dev bumps, commit
`9b51549`, [run 47111234868](https://github.com/xeeshan16/upgrade-impact/actions/runs/47111234868);
44 of 49 replies from the reply cache, the webpack-dev-server case ran fresh
and took 31.6 minutes on the CPU runner):

| | affected | review | no impact | unknown |
|---|---|---|---|---|
| 6 impact bumps | 2 | 3 | 0 | 1 (no notes) |
| 6 clean bumps | 0 | 4 | 2 | 0 |

The wrong "no impact" is gone and strict detection went from 1 to 2 of the 6
impact bumps, still with no false alarm. The new hit is webpack-dev-server:
a claim from the guide ("`close` was removed in favor of `stop` or
`stopCallback`", which the model attributed to webpack-dev-middleware)
matched `devServer.close()` in `client/scripts/start.js`, one of the lines
the project's fix changed. The guide's `https` -> `server` and `cacert` ->
`ca` claims came back "not found" although yari sets `https`: it does so in
`client/config/webpackDevServer.config.js`, a module that returns the
options and never imports the package, and the call passes them by name.

Since then the JavaScript index follows options objects passed by name
(through bindings, spreads, local functions and relative imports; ADR 0007),
so that claim reaches `https: getHttpsConfig(),`, the line the fix changed.
Measured with the index alone on all 59 npm bumps of the dev split (no model;
snapshots exported with `git archive`): fixed hunks within two lines of a
usage went from 13 to 14 of 37 on the 11 impact bumps, and that case is the
only one that changed. Two of the 48 clean bumps gained one option line each
(`sinon.mock(original)`, where `original` is the object being mocked).
Indexing time for the 59 snapshots did not change measurably (30.8 s before,
30.4 s after). With the model on the same 6 + 6 sample (commit `bc1eab6`,
[run 47339560640](https://github.com/xeeshan16/upgrade-impact/actions/runs/47339560640);
49 of 51 replies cached, 2 fresh review calls), the `https` claim is now
"possible" at the call and at the config line instead of "not found", but
the model did not confirm either line, so strict detection stays at 2 of 6.
Lenient hunk recall went from 20.0% to 22.9% and lenient file recall from
52.9% to 58.8%; the `proxy` claim also reached `proxy` in the same config
module, a line the fix did not change. Every verdict, and the 0 false alarms,
stayed the same. One case is a direction, not a rate.

### After 0.1.0: npm entry points from the published package.json (dev split)

Two npm breaks that release notes rarely mention are now checked from the
registry's package.json of both versions (ADR 0008): a deep import the new
`exports` map no longer covers, and a `require()` of an entry that became an
ES module only. Here is what it prints for a bump that is not in the dataset,
slash 3.0.0 -> 4.0.0 (slash 4 is ESM-only), against alphagov/govuk-frontend's
real code at `8522550`, without a model (run locally; the release notes
could not be fetched from the sandbox, the registry could):

```text
$ upgrade-impact check --package slash --from 3.0.0 --to 4.0.0 --ecosystem npm --repo . --no-llm
upgrade-impact: slash 3.0.0 -> 4.0.0 (npm)
release notes: none found
code: 19 usage(s) of slash in 7 file(s); 294 JavaScript/TypeScript file(s) scanned
AFFECTED: at least one breaking change reaches your code
claims: not extracted (--no-llm); 1 entry-point change(s) found in the published package.json

[affected] M1 removed: slash 4.0.0 publishes its main entry as an ES module only; 3.0.0 had a CommonJS build
  source: published package.json of slash 3.0.0 and 4.0.0
  symbols: slash
  packages/govuk-frontend-review/typedoc.config.js:8  const slash = require('slash')  (require()s slash, an ES module in 4.0.0; the project declares node ^22.11.0, and Node 22.11.0 cannot require() an ES module)
  shared/lib/files.js:9  const slash = require('slash')  (require()s slash, an ES module in 4.0.0; the project declares node ^22.11.0, and Node 22.11.0 cannot require() an ES module)
```

Measured on all 59 npm bumps of the dev split (11 impact, 48 clean; index
and registry only, no model, snapshots exported with `git archive`): the end
version changed its entry points in 10 bumps, and in 4 of those the code had
a deep import or a `require()` the checks had to judge (`html-validate/jest`,
`require("js-yaml")`, two `@mozilla/glean` subpaths, `react-toastify/scss`).
They raised nothing in all 4, and none of the 11 labelled fixes is about
entry points, so on this split the checks **found nothing and flagged
nothing**: no false alarm, and no recall gain to report. Whether they catch
real breaks has to be measured on new cases. The held-out react-ace case
that prompted this work turned out not to be an entry-point break (see the
correction above).

### After 0.1.0: files a package no longer ships (dev split)

A package without an `exports` map lets you import any file it ships, so the
map comparison above cannot see a file that was deleted. For deep imports
both maps allow, the two versions' tarballs are now listed (ADR 0011). Here
is antd 4.24.16 -> 5.0.0, a bump that is not in the dataset, against
adrianhajdin/project_cryptoverse at `69c792f`, without a model (run locally;
the release notes could not be fetched from the sandbox, the registry
could):

```text
$ upgrade-impact check --package antd --from 4.24.16 --to 5.0.0 --ecosystem npm --repo . --no-llm
upgrade-impact: antd 4.24.16 -> 5.0.0 (npm)
release notes: none found
code: 102 usage(s) of antd in 10 file(s); 15 JavaScript/TypeScript file(s) scanned
AFFECTED: at least one breaking change reaches your code
claims: not extracted (--no-llm); 1 deep import(s) of files the new version no longer ships

[affected] M1 removed: antd 5.0.0 no longer ships `./dist/antd.css` (in the 4.24.16 package)
  source: files in the published antd 4.24.16 and 5.0.0
  symbols: antd/dist/antd.css
  src/index.js:10  import 'antd/dist/antd.css';  (imports from antd/dist/antd.css; 4.24.16 shipped that file, 5.0.0 does not)
```

That is the line antd 4's setup guide told people to write, and its
[issue tracker](https://github.com/adrianhajdin/project_cryptoverse/issues/103)
has the build error. Measured on all 59 npm bumps of the dev split (registry
and index only, no model, `uv run python scripts/entrypoint_scan.py --split
dev`): 9 bumps deep-import 11 paths that both maps allow; their 18 tarballs
were listed and every path resolves in both versions, so the check **found
nothing and flagged nothing**, and no labelled fix in the dataset is a
removed file. The first scan also found a resolver bug: react-toastify's
folder mapping (`"./scss/": "./scss/"`) resolved `scss/main.scss` to the
folder, so mozilla/fx-private-relay's import of it could not be checked.
Fixed before the numbers above.

### After 0.1.0: version skew from the lock file (dev split)

Re-reading the held-out octokit miss showed it was not about strings at all.
`@octokit/plugin-rest-endpoint-methods` 18.0.0 only added methods, but
`@actions/github` still required `^17.0.0`, so the bump left two copies
installed, and codeql-action typed `@actions/github`'s client with the v18
`Api` type (ADR 0009). The lock file says all of this. Here is the check on
that case's snapshot (github/codeql-action at `25694c0`, the bot's commit),
without a model (run locally; the release notes could not be fetched from
the sandbox, so their warnings are left out):

```text
$ upgrade-impact check --package @octokit/plugin-rest-endpoint-methods --from 17.0.0 --to 18.0.0 --ecosystem npm --repo . --no-llm
upgrade-impact: @octokit/plugin-rest-endpoint-methods 17.0.0 -> 18.0.0 (npm)
release notes: none found
code: 4 usage(s) of @octokit/plugin-rest-endpoint-methods in 2 file(s); 177 JavaScript/TypeScript file(s) scanned
REVIEW: possible impact; read the matched lines
why review: 1 claim(s) with possible matches
claims: not extracted (--no-llm); 1 version-skew finding(s) from the lock file

[possible] L1 type_changed: @actions/github 8.0.1 declares dependency @octokit/plugin-rest-endpoint-methods '^17.0.0'; it keeps its own copy, 17.0.0, next to 18.0.0; types and instanceof checks do not cross the two copies
  source: lock file package-lock.json:505
  symbols: @actions/github
  pr-checks/api-client.ts:4  import { type Api } from "@octokit/plugin-rest-endpoint-methods";  (this file also imports @actions/github at line 1, which uses @octokit/plugin-rest-endpoint-methods 17.0.0; a type-only import: the two copies' types may not match)
  pr-checks/api-client.ts:7  export type ApiClient = Octokit & Api & { paginate: PaginateInterface };  (this file also imports @actions/github at line 1, which uses @octokit/plugin-rest-endpoint-methods 17.0.0; uses the type Api: the two copies' types may not match)
  src/api-client.ts:5  import { type Api } from "@octokit/plugin-rest-endpoint-methods";  (this file also imports @actions/github at line 2, which uses @octokit/plugin-rest-endpoint-methods 17.0.0; a type-only import: the two copies' types may not match)
  src/api-client.ts:131  export type ApiClient = Octokit & Api & { paginate: PaginateInterface };  (this file also imports @actions/github at line 2, which uses @octokit/plugin-rest-endpoint-methods 17.0.0; uses the type Api: the two copies' types may not match)

[lockfile] 1 installed package(s) declare a range on @octokit/plugin-rest-endpoint-methods that 18.0.0 is outside:
  @actions/github 8.0.1 declares dependency @octokit/plugin-rest-endpoint-methods '^17.0.0'; it keeps its own copy, 17.0.0, next to 18.0.0 (package-lock.json:505); see L1
```

All four lines are the source lines the maintainer's fix changed. That case
was read to design the rule, so it is a worked example, not a score, and
the test split is not re-scored.

Measured on all 59 npm bumps of the dev split (11 impact, 48 clean; lock
files and index only, no model, snapshots exported with `git archive`, run
locally): 50 have a lock file and 10 show skew (9 clean, 1 impact). A first
rule that raised "possible" wherever code imported both packages fired on 8
of them, 7 clean; none was about what a fix changed. With the rule above
(type-only imports and `instanceof` only) **no claim is raised on the
split**, and one clean bump moves to "review" because an installed
`@nestjs/common` declares `peer file-type ^20.4.1` against file-type 21.
None of the 11 labelled fixes is a skew, so there is no recall gain to
report here either. Finding the skew (reading and parsing the lock files)
took at most 0.24 s per bump, for a pnpm lock file.

### After 0.1.0: config files as usages (no model)

pytest plugins, linters and type checkers are bumped far more often than
they are imported, and they break a project through its config. Their
config sections are now indexed (ADR 0012). Against home-assistant/supervisor
at `6ebc26e` (run locally, no model; the release notes could not be fetched
from the sandbox):

```text
$ upgrade-impact check --package ruff --from 0.7.4 --to 0.8.0 --ecosystem pypi --repo . --no-llm
upgrade-impact: ruff 0.7.4 -> 0.8.0 (pypi)
release notes: 0.8 from changelog (1 lines)
code: 0 usage(s) of ruff in 0 file(s); 617 Python file(s) scanned; 123 setting(s) and value(s) in 1 config file(s)
REVIEW: possible impact; read the matched lines
```

Before, that bump had no usages at all, so any verified claim settled as
"not found". The 123 are 13 settings and 110 rule codes in `[tool.ruff]`
sections; a claim only matches the ones it names (a test runs the whole
pipeline with a scripted model on a "rules ANN101 and ANN102 were removed"
note and gets "affected" at the `"ANN101",` line).

**This is not measured on the dataset, because the dataset cannot measure
it.** `upgrade-impact mine` keeps bumps whose package the code imports, so
config-only tool bumps are not in it. On the dev split (`uv run python
scripts/config_scan.py --split dev`), 3 of 61 PyPI bumps have a config
section of the package (16 settings and values, all three labelled
no-impact), no labelled fix is in a config file, and no config file failed
to parse. A real-model run on a mined set of config-only bumps is on the
roadmap.

### After 0.1.0: instances shared between modules (no model)

Applications create a client once and import it everywhere
(`client = httpx.AsyncClient()` in `app/deps.py`, `from .deps import
client` in `routes.py`). `routes.py` never mentions `httpx`, so its calls
were not usages and a claim about them found nothing. Module-level
instances and annotated factories are now followed into the modules that
import them (ADR 0013). A test runs the whole pipeline with a scripted model
on that layout and an "`allow_redirects` is now `follow_redirects`" note:
the bump used to settle as "no impact"; it is now "review" at
`app/routes.py:5`, with `client is the httpx.AsyncClient imported from
app/deps.py:3` in the match and in the review prompt.

On the dev split (`uv run python scripts/reach_scan.py --split dev`, run
locally, no model, 61 PyPI bumps):

| | before | after |
|---|---|---|
| usages found | 6,403 | 6,416 |
| found through another module's instance or factory | 0 | 13 (5 bumps) |
| impact bumps with a labelled fix line on a usage | 4 of 12 | 4 of 12 |
| labelled fix files with a usage | 12 of 29 | 12 of 29 |
| index time, all 61 snapshots | 96.1 s | 95.5 s |

All 13 new usages are in uriyyo/fastapi-pagination (`fastapi.Request.url`
and `fastapi.Response.headers` through the library's `request()` and
`response()` helpers, `faker.Faker.name` through a `faker = Faker()` in
`tests/utils.py`) and all 13 are correct on a hand check. **They reach no
labelled fix line:** the dev split's missed fixes are in files that do not
use the bumped package, so this is reach and precision, not a recall gain.
The test split was not scored.

### After 0.1.0: runtimes the project runs and tests on (no model)

A runtime drop was settled from the manifest alone. expressjs/express
declares `"node": ">= 18"` but runs its `legacy` workflow on Node 16 and 17
for every pull request, so "drop Node 16" was "not affected" there; and an
application with no `engines` but an `.nvmrc` got "the project declares no
node version". The floor is now the lowest version any of those places
names, counting only CI jobs that install the project's dependencies
(ADR 0015). The `notice` annotation lands on the line to change.

On a real snapshot (PrefectHQ/prefect at `d8919a8`, run locally, `check
--no-llm`, eventsource 3.0.7 → 4.0.0 as a probe; prefect does not use
eventsource), the note line that used to stay unclaimed is now ruled out:

```text
[ruled out] 1 breaking-looking note line(s) do not reach code that uses the package:
  N4 (4.0.0): - Drop support for Node.js v18, as it is end-of-life.  [runtime: the project declares no node version, but your .nvmrc pins node 22.13.0, which already meets node > 18]
```

`scripts/runtime_scan.py` (run locally, no model, no release notes) compares
each bump's floor, before and after, with the bumped version's own published
requirement (`engines.node` / `Requires-Python`) as a stand-in for a note
line:

| | dev (120 bumps) | test (139 bumps, held out) |
|---|---|---|
| bumps with a declared floor | 97 | 106 |
| of which the verdict changed | 0 | 1 (meets → does not meet) |
| bumps without one | 23 | 33 |
| of which now have a floor | 12 (11 meet, 1 does not) | 17 (all meet) |
| repositories with CI / pin / image versions | 18 / 5 / 5 of 24 | 22 / 6 / 6 of 29 |

The one held-out change is octokit/core.js: `>= 18` declared, and its
`update-prettier` workflow runs `npm ci` on Node 16, which vite's `^18 ||
^20 || >=22` does not allow. The dev "does not meet" is apify/crawlee's
release workflow testing Node 18 against file-type's `>=20`. **The first dev
run counted every CI job and changed 15 verdicts, most of them wrong**
(govuk-frontend's Node 4 and 8 jobs only `npm install -g` an old Sass;
fastapi-pagination's `runtime.txt` is a Netlify docs pin), so the rule now
counts only jobs that install dependencies and Heroku-style `runtime.txt`.
That rule was set on the dev split before the test split was scanned once.
The dataset's labels come from code fixes, not runtime breakage, so this
measures the floor, not recall.

### After 0.1.0: requirement ranges and real bot titles (no model)

Dependabot's `widen` strategy keeps a requirement's lower bound: "Update
pytest requirement from <9,>=8 to >=8,<10". Read by lower bound that was
pytest 8 → 8, so the notes in between were empty and a major came back with
nothing to check; `numpy<2` → `numpy<3` was not found as a bump at all. Such
ranges are now read from the registry (ADR 0016):

```text
$ upgrade-impact check widen.diff --no-llm     # "pytest>=8,<9" -> "pytest>=8,<10" in pyproject.toml
upgrade-impact: pytest 8.4.2 -> 9.2.0 (pypi)
versions: newest releases the ranges allow: `<9,>=8` allows 8.4.2 at most, `<10,>=8` allows 9.2.0
```

(Run locally on 2026-12-29 against the real PyPI; the release notes come from
GitHub, which this sandbox cannot reach, so CI checks the rest on
pypa/pip-audit#920, cyclonedx-python-lib `>=5,<11` → `>=5,<12`.)

To see how often this matters, `scripts/range_scan.py` reads
`data/requirement-titles.tsv`: the 300 newest merged Dependabot
"requirement" PRs opened between 2026-10-01 and 2026-12-28 (GitHub search,
collected 2026-12-29). Run locally, no model, PyPI as of 2026-12-29:

| of 300 real titles | before | now |
|---|---|---|
| a range whose lower bound does not move | 24 read as no move or no version | 24 resolved on PyPI (21 widened, 3 upper bound only) |
| two different versions of a package on PyPI | 219 | 262 |
| no bump read from the title | 17 | 5 |

The other 19 of the 43 came from the measuring itself: 9 titles did not parse
(a gitmoji prefix such as "⬆ Bump ...", "chore(deps)(deps):", Dependabot's
"... in the pip group") and 10 kept pip extras in the name
(`uvicorn[standard]`), which PyPI does not know. The 5 left are Composer,
Cargo and `[PHP]:` titles. **This measures reading the bump, not answers**:
the dataset's miner still reads titles by lower bound and skips `8 → 8`, so
the labelled set has no widened bump yet (roadmap).

### After 0.1.0: import names from the wheel (no model)

The index needs the names a package is imported by. They came from a table
of about forty packages or a guess from the project name, and a wrong guess
finds no usage at all, so the bump reads as "no impact". They are now read
from the wheels of both versions (ADR 0017). On this repository, which uses
OpenTelemetry (run locally on 2027-01-01 at `3daa4c9`, real PyPI and
CHANGELOG, `--no-llm`):

```text
$ upgrade-impact check --package opentelemetry-api --from 1.38.0 --to 1.46.2 --no-llm
# before
code: 0 usage(s) of opentelemetry_api, opentelemetry.api in 0 file(s); 124 Python file(s) scanned
# now
code: 6 usage(s) of opentelemetry.attributes, opentelemetry.baggage, opentelemetry.context and 8 more in 1 file(s); 124 Python file(s) scanned
```

How often the old names were wrong, with `scripts/import_name_scan.py` on the
300 real Dependabot titles of `data/requirement-titles.tsv` (ADR 0016) and
the labelled cases (run locally, no model, PyPI as of 2027-01-01):

| packages (bumps) | 300 real titles: 136 on PyPI | labelled cases: 76 |
|---|---|---|
| same names | 78 (173) | 55 (117) |
| **old names matched nothing the package installs** | **14 (15)** | 0 |
| old names missed some of them | 10 (21) | 2 (11) |
| the wheel drops a guessed name it does not install | 25 (39) | 18 (22) |
| the wheel installs no module (meta-package, binary) | 2 (4) | 1 (2) |
| no wheel for those versions | 7 (10) | 0 |

The 14 include `markdown-it-py` (`markdown_it`), `pytest-xdist` (`xdist`),
`pymdown-extensions` (`pymdownx`), `grpcio-tools` (`grpc_tools`), `PyQt6`,
`wxPython` (`wx`), `zxing-cpp` (`zxingcpp`) and six stub packages such as
`types-PyYAML` (`yaml`). The labelled cases show no gain **by construction**:
`mine` kept only bumps whose package the old names found. So this measures
finding the package, not answers on the dataset (roadmap). 22 of the 158
title packages are other ecosystems' (Composer, Cargo), and several "no
wheel" rows are names shared with them, at versions PyPI does not have.

### Development history (dev split)

On a fixed 8-case dev sample, the day 3 code answered "review" for every case
with notes and flagged no line; after the day 4 changes (ADR 0004) it answered
3 of 4 clean bumps "no impact" with no false alarm and found 1 of 4 impact
cases strictly, 3 of 4 counting "possible" lines
([run 45405936719](https://github.com/xeeshan16/upgrade-impact/actions/runs/45405936719)).
Those changes were found by reading that sample, so they measure progress, not
generalisation. CI scores the dev split with the fake provider behind a gate
(`data/gate.json`) on every push.

## Configuration

| Setting | Env var | Default |
|---|---|---|
| provider | `UPGRADE_IMPACT_PROVIDER` | `auto`: Anthropic, Azure, OpenAI if their keys are set, else Ollama |
| model | `UPGRADE_IMPACT_MODEL` | `qwen2.5:7b` (Ollama), `gpt-4.1-mini`, `claude-haiku-4-5` |
| base URL | `UPGRADE_IMPACT_BASE_URL` | any OpenAI-compatible server (vLLM, LM Studio) |
| notes chunk size | `UPGRADE_IMPACT_NOTES_BUDGET_TOKENS` | `3000` tokens per extraction call |
| timeout / retries | `UPGRADE_IMPACT_TIMEOUT_S`, `UPGRADE_IMPACT_MAX_RETRIES` | `300`, `3` |
| review cap | `UPGRADE_IMPACT_MAX_CANDIDATES`, `UPGRADE_IMPACT_MAX_REVIEW_CALLS` | `12` code candidates per claim, `8` uncached review calls per bump (`--no-review` turns review off) |
| second reading | `UPGRADE_IMPACT_RECHECK` | `on`: re-read unclaimed breaking-looking note lines (`off` leaves them for you) |
| reply cache | `UPGRADE_IMPACT_LLM_CACHE` | `on` (`off` or `--no-cache` to bypass) |
| parallel packages | `UPGRADE_IMPACT_JOBS`, `UPGRADE_IMPACT_MODEL_CONCURRENCY` | `4` packages of a grouped PR at once (`--jobs`), `1` model call in flight (Ollama serves one at a time; raise it for hosted APIs) |
| time budget | `UPGRADE_IMPACT_MAX_SECONDS` | none (`--max-seconds`, action input `max-seconds`): model stages not started when it runs out are skipped and the package says "review" |
| prices | `UPGRADE_IMPACT_PRICE_IN`, `UPGRADE_IMPACT_PRICE_OUT` | built-in list prices for common hosted models, `$0` for Ollama; USD per million input / output tokens overrides them |
| cache dir | `UPGRADE_IMPACT_CACHE_DIR` | `~/.cache/upgrade-impact` (downloaded PR code, model replies, eval clones and notes) |
| git host for `mine`/`eval` | `UPGRADE_IMPACT_GIT_URL` | `https://github.com` |

The same keys (lower-case, without the prefix) work in `.upgrade-impact.toml`.
Provider credentials: `OLLAMA_HOST`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
`AZURE_OPENAI_ENDPOINT` / `AZURE_OPENAI_API_KEY` / `AZURE_OPENAI_DEPLOYMENT`;
GitHub: `GITHUB_TOKEN` or `GH_TOKEN` (sent only to the GitHub API host).

### Cost, time and traces

Every report ends with a total line (and `accounting` in the JSON):

```text
total: 9 model call(s), 8,743 in / 2,159 out tokens, $0 (local model), 0.6 s
```

(That line is from the fake test provider on the fixture repo; a hosted model
shows `est. $0.0123 (list price)`.) For traces and metrics, install the extra
and turn it on:

```bash
pipx install "upgrade-impact[otel] @ git+https://github.com/xeeshan16/upgrade-impact"
UPGRADE_IMPACT_OTEL=1 OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 \
  upgrade-impact check https://github.com/OWNER/REPO/pull/123
```

A `check` span holds a `bump` span per package (also when packages run in
parallel), each with `notes`, `index`, `extract`, `recheck` and `review` spans
tagged with counts, model and verdict. Metrics: `upgrade_impact.model.calls`,
`upgrade_impact.model.tokens`, `upgrade_impact.model.cost_usd`,
`upgrade_impact.bumps` (by verdict) and `upgrade_impact.stage.duration`. Without
an OTLP endpoint they are printed to stderr. Release-note text and code never go
on a span.

## Design trade-offs

- **The model reads; code checks.** The model turns prose into cited claims and
  reads borderline code lines, but every claim and every verdict must cite
  lines that code then finds. Certain matches never go to the model, and an
  uncheckable verdict changes nothing. That keeps the answer auditable and
  makes small local models usable.
- **Parameter-aware matching** trades recall on dynamic code (`**kwargs`
  forwarding is flagged as "possible", not "affected") for confident "no
  impact" answers on the common case.
- **Release notes over diffs.** Diffing the package's source between versions
  would catch undocumented changes but costs far more and misses behaviour
  changes; notes are what maintainers write for exactly this purpose.

## Limitations

- "No impact" can be wrong: on the held-out sample it was the answer for 5
  impact cases (see [Evaluation](#held-out-results-v010)). Majors with quiet
  notes and dependencies raised to a new major now stay at "review"
  ([dev-split numbers](#after-010-thin-release-notes-and-migration-guides-dev-split)),
  and migration guides in the package's repository are now read (guides on
  docs sites are listed, not read, and hold "review"),
  and npm entry-point changes (deep imports a new `exports` map hides,
  CommonJS builds that were dropped) are read from the published
  package.json, and versions another dependency keeps behind are read from
  the lock file, and deep imports are checked against the files both
  versions' tarballs ship, but string-addressed APIs (REST routes, event
  names), dependency changes the notes do not mention,
  and breaks in minor releases whose notes do not mention them are still not
  caught. Holding quiet majors costs clean bumps too: without a model, half
  of the dev split's clean "no impact" answers became "review".
- Config files are read for Python packages only: JSON and JavaScript
  configs (`tsconfig.json`, `package.json` tool keys, `.eslintrc*`, keys in
  `jest.config.*` for a package not imported there) are not, nor are config
  values that name another package (`plugins = ["pydantic.mypy"]` for a
  pydantic bump), or settings a new version requires that the project does
  not have yet (there is no line to point at).
- Real-model numbers come from a 20-case held-out sample with a 7B local
  model on a CPU runner; a larger or hosted model has not been measured. The
  dataset's labels are what maintainers changed on the PR, which includes some
  unrelated cleanup and misses fixes that landed in later PRs (ADR 0003).
- The PR comment is a single comment per PR: two workflows (or a matrix)
  that run the action on the same PR edit the same comment, so the last one
  to finish wins.
- The time budget is checked between stages: a stage already running
  finishes (each model call is bounded by `UPGRADE_IMPACT_TIMEOUT_S`).
- Secret redaction is pattern-based (known token formats and secret-named
  literals); an unusual format in a reviewed code window is sent as is. With
  a hosted model, code windows around matched lines leave the machine by
  design; use Ollama or `--no-review` if that is not allowed.
- Cost estimates use a hand-maintained table of list prices; set your own with
  `UPGRADE_IMPACT_PRICE_IN` / `_OUT`.
- Grouped-PR parsing is tested on Dependabot's and Renovate's body formats,
  not yet run on a real grouped PR (the mined dataset has none).

- Instance types are inferred without flow analysis, so a name rebound to
  something else keeps the first class. Across modules, module-level
  instances and annotated factories are followed (three hops); instances
  kept on another module's object (`api.http.get()` with `self.http` set in
  `Api.__init__`), unannotated factories and generator dependencies
  (`AsyncIterator[httpx.AsyncClient]`) are not.
- Deep imports are checked against the tarballs as written: `typesVersions`
  and `browser` field redirects are not followed (such a path is then not
  found in the start version either, so nothing is reported), Sass
  `@import`s in `.scss` files are not indexed, and Python wheels are listed
  only for their import names, not for files a version stopped shipping.
- Python import names come from the wheels (ADR 0017). Modules put on
  `sys.path` by a `.pth` file, meta-packages whose wheel installs nothing
  (fastmcp 4) and sdist-only releases fall back to the table or a guess, which
  the report flags. The dataset miner and `eval` still use the old names.
- Config files (`pytest.ini`, `setup.cfg`, bundler configs) are not indexed.
  JavaScript options objects are followed only when they reach a call into
  the package through bindings, local functions and relative imports; an
  object built by mutation (`opts.https = true`), a name declared more than
  once in a file, and Python's `Client(**settings)` built elsewhere are not.
- Candidate ranking for claims that name no symbol is lexical; embeddings are
  an extension point, not built yet.
- The second reading's guard is lexical: a ruled-out line that describes a
  change to something your code uses without naming it can get through. The
  runtime check reads the root manifest, version files, the root Dockerfile
  and GitHub Actions workflows; not GitLab CI, `mise.toml`, Volta, workspace
  packages' `engines`, or a job whose dependencies are installed inside a
  local composite action.
- Deprecation history is read only for removal lines that say what they remove
  was deprecated and name it in backticks, from the 30 releases before the bump.
  Which side of a notice is the replacement is decided lexically ("use",
  "in favour of", "replaced by", "instead of"); a notice that names neither the
  replacement nor the API that lost a parameter (httpx's own `app` notice names
  only the replacement) leaves the other calls "possible".
- A requirement is read by its lower bound when that moves (`>=0.27,<0.28`
  to `>=0.28.1,<0.29` is 0.27 to 0.28.1). Only a range with no lower bound,
  or the same one on both sides, is read from the registry, as the newest
  release it allows today: a lock file that holds an older release is not
  read for it, and an old PR reads up to today's newest release in its range.
- Version skew is claimed only where the code imports the bumped package
  type-only or checks `instanceof` against it in a file that also imports
  the package keeping the old copy; a type imported with a plain `import`,
  or annotated in another file, is listed but not claimed. Bun lock files
  are not read, and Python has no equivalent check.
- On a CPU a bump takes minutes (about 12.5 on a GitHub runner with
  qwen2.5:7b); a GPU or a hosted model is much faster.

## What I'd do next

The [roadmap](docs/ROADMAP.md) has the list. The first two follow from the
held-out misses: read migration guides on docs sites (guides in the
package's repository are read since 0.1.0, and deprecation notices from
earlier releases since ADR 0010), so claims name the API that changed; and
measure a hosted model on the same sample, to separate what the pipeline
contributes from what a 7B model can read. Files removed from packages
without an `exports` map are found since ADR 0011. Two of the five
misses turned out to be other things on a second reading (a regression test,
ADR 0008; version skew, now read from the lock file, ADR 0009).

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). `uv sync && uv run pytest`.

## License

MIT, see [LICENSE](LICENSE).
