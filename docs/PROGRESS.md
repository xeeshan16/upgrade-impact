# Progress

## Day 1 — 2026-11-21: first end-to-end slice

Built:

- Packaging (uv, hatchling, console script), ruff, mypy strict, pytest with an
  85% coverage gate, CI on Python 3.11–3.13 with live API tests on 3.12, and a
  clean-venv wheel install that checks a real Dependabot PR.
- Providers: Ollama / any OpenAI-compatible server, OpenAI, Azure OpenAI,
  Anthropic, with retries, backoff and structured-output fallback; a labelled
  fake for tests.
- Bump resolution from PR titles (Dependabot, Renovate), Renovate body tables
  and manifest diffs (requirements, pyproject incl. Poetry, Pipfile,
  package.json).
- Release notes in `(from, to]` from GitHub Releases, filled from CHANGELOG
  sections (markdown and rst-style headings), PR body as the last resort.
- Claim extraction with a JSON schema, chunking, one repair retry, and
  verification of quotes and symbols (ADR 0001).
- Python AST usage index and deterministic, parameter-aware matching.
- `upgrade-impact check` with text, Markdown and JSON output, `--ref`, `--no-llm`.

Found while building:

- The best demo case came from mining merged Dependabot PRs: in
  `uriyyo/fastapi-pagination#1373` (httpx 0.27.2 → 0.28.0) the maintainer pushed
  `81a3960` onto the bump PR to replace `AsyncClient(app=app, ...)`. That is the
  label shape day 3's miner will use: the bump commit is the input, the human
  follow-up commit marks the affected lines. It also showed that analysing the
  PR *head* can hide the impact (the fix is already there), hence `--ref`.
- The GitHub API and codeload are not reachable from the build sandbox, so PR
  fetching and tarball download are tested with mocked HTTP locally and live in CI.
- The first CI smoke run on a second real PR (`cereja-project/govbr_auth#53`)
  reported `httpx.ASGITransport(app=...)` as *affected* by "the deprecated `app`
  argument has now been removed". That call is the replacement, not the
  problem. The notes name the parameter but not the API, and parameter names
  repeat across APIs, so a parameter-only claim now gives "possible" matches
  with that reason; only a claim with a verified symbol can be "affected".
  Telling `AsyncClient(app=)` from `ASGITransport(app=)` is the day 2
  adjudicator's job.
- The first real-model run (qwen2.5:3b on Ollama, CPU runner,
  [run 44907695785](https://github.com/xeeshan16/upgrade-impact/actions/runs/44907695785))
  returned `{"claims": []}` in 6 output tokens for both PRs, and the report said
  "NO IMPACT FOUND". Under constrained decoding an empty list is the shortest
  valid answer. Two changes: the schema now asks for `breaking_lines` first
  (the model points at lines before writing claims) and a reply that flags
  lines but claims nothing gets one follow-up asking for those claims; and a
  deterministic safety net lists note lines that read like breaking changes
  ("removed", "renamed", "no longer", ...) but that no verified claim cites,
  which turns the verdict into "review". A model that returns nothing can no
  longer produce a confident "no impact".
- qwen2.5:7b on the same run did find the four httpx 0.28 changes, but put
  `app`, `proxies`, `verify` and `cert` in `symbols` rather than `parameters`,
  so nothing matched and fastapi-pagination came out "no impact". A bare
  lower-case name that the cited line calls an argument, parameter or option
  (or writes as `name=`) is now treated as a parameter. On govbr_auth's 28
  lines the 7B model looped until the 2,048-token limit (42 claims dropped,
  535 s); a cut-off, unparseable reply is now retried as two halves of the
  notes instead of being "repaired".
- With `breaking_lines` first, qwen2.5:3b now proposes 12 claims per PR
  ([run 44908293787](https://github.com/xeeshan16/upgrade-impact/actions/runs/44908293787)),
  but every one was dropped by citation checking, and the safety net listed the
  `proxies` and `app` lines for review instead of reporting "no impact". The
  artifacts can't be read from the build sandbox, so dropped claims are now
  kept in the JSON report and printed by the demo script. Two likely causes
  are handled: quotes that start with the `N12:` line prefix or a bullet, and
  citations one or two lines off; a quote found within two lines is re-pointed
  at the line that actually holds it, so the citation stays exact.
- Printing the dropped claims showed why
  ([run 44909317658](https://github.com/xeeshan16/upgrade-impact/actions/runs/44909317658)):
  qwen2.5:7b returned the four correct httpx 0.28 claims, with summaries close
  to verbatim, but every `evidence` list was empty, while `breaking_lines`
  pointed at the right lines. The schema now requires at least one evidence
  item, and a claim that still arrives without evidence is cited to a flagged
  line that names its symbol or parameter (or contains its summary verbatim),
  marked as inferred in the report. A claim that names nothing a flagged line
  mentions is still dropped. A cited line such as "the deprecated `app`
  argument has now been removed" also supplies the parameter when the model
  left both lists empty.
- With those fixes, both models produce cited claims
  ([run 44910332828](https://github.com/xeeshan16/upgrade-impact/actions/runs/44910332828),
  commit `ee6fc7a`). qwen2.5:7b: four clean claims for httpx 0.28.0 (94.6 s,
  880 tokens in, 319 out), with `tests/conftest.py:271` as the one "possible"
  hit and `proxies`, `verify`, `cert` "not used". qwen2.5:3b also finds
  conftest.py:271 but adds a catch-all claim citing seven lines. On
  govbr_auth#53 both report the `app` claim as "possible" for its
  `ASGITransport(app=...)` calls: false alarms that day 2's adjudicator must clear.
  The README sample now comes from the 7B run.

Next (day 2): tree-sitter indexing for Python and JS/TS, attribute-name
candidates for method calls, and a model adjudication step that reads each
"possible" or "needs review" match with its code context and cites both sides.

## Day 2 — 2026-11-22: usage analysis core

Built:

- Python index: method calls on instances whose class is visible in the same
  file (`c = httpx.Client()`, `with ... as c`, `self.c = ...`, annotated
  parameters, local functions with a return annotation) resolve to
  `httpx.Client.get`, and names re-exported by local modules (compat shims,
  `__init__` barrels, `src/` layouts) are followed one hop. Every usage found
  this way records how (`via`), and the report shows it.
- JavaScript/TypeScript index with tree-sitter for npm bumps (ESM, type and
  namespace imports, `require` with destructuring, dynamic `import()`,
  re-exports and barrel files, calls and `new` with object-literal keys as
  options (nested objects included), JSX props, type references, methods on
  `new` instances). On `alan2207/bulletproof-react` (447 files) it indexes 243
  `@tanstack/react-query` usages in 58 files in well under a second, no parse
  errors.
- Review step (ADR 0002): uncertain matches go back to the model with a
  numbered code window and the note lines around the claim; each verdict
  cites a code line and a note line, both verified. Unverified verdicts are
  "unclear"; cleared lines stay in the report. Capped at 12 candidates per
  claim and 8 uncached calls per bump.
- On-disk reply cache keyed by the full request; fence markers are now derived
  from the fenced content so identical requests stay identical. A second run
  of the same check makes 0 paid calls (tested end to end with the fake).

Found while building (real runs, `real-model` workflow, Ollama on CPU):

- First run of the review
  ([run 45025347211](https://github.com/xeeshan16/upgrade-impact/actions/runs/45025347211),
  `cc01fcb`), qwen2.5:7b: on fastapi-pagination it called
  `tests/conftest.py:271` (the line the maintainer fixed) affected, as hoped.
  On govbr_auth it called six `httpx.ASGITransport(app=...)` lines affected
  and two unclear: it made the false alarms *worse*, promoting them from
  "possible" to "affected". The notes ("the deprecated `app` argument has now
  been removed") never name the API, and the model filled the gap with a
  guess ("which is the API mentioned in the notes").
- So for a claim that names no symbol, an "affected" verdict must now name,
  from the shown notes, what the line uses (`notes_api`), and that name must
  be what the line calls. With that rule
  ([run 45027489304](https://github.com/xeeshan16/upgrade-impact/actions/runs/45027489304),
  `5501a54`): qwen2.5:7b again said "affected" for six ASGITransport lines,
  naming `httpx.ASGITransport` as "the API mentioned in the notes"; none is
  accepted, and govbr_auth is back to "possible" with no line promoted. The
  cost is that conftest.py:271 is "possible" again too; with these notes,
  that is the honest answer. Clearing the ASGITransport lines needs the 0.27.0
  deprecation notice ("use the explicit style of
  `transport=httpx.ASGITransport()`"), which lies before the bump's range:
  added to day 4 (deprecation history as review context).
- qwen2.5:3b on the same run ran its 8-call budget on govbr_auth (14 claims,
  810 s of review) and promoted three vague claims ("the 0.28 release includes
  a limited set of deprecations") to "affected"; it also produced 12 verdicts
  whose quotes were not on the cited lines, all correctly counted as unclear.
  The named-API rule now applies to every claim without a symbol, and the
  package name does not count. On the next run
  ([run 45029569598](https://github.com/xeeshan16/upgrade-impact/actions/runs/45029569598),
  `321c769`) it rejected 11 unsupported "affected" verdicts from 3b, and the
  vague claims stayed "needs review". One false positive got through: for
  "JSON request bodies use a compact representation" 3b called two
  `response.json()` lines affected, and "JSON" matched the method name
  case-insensitively. The request/response distinction is beyond a name rule;
  it goes on the day 3 eval's list of measured failure modes. qwen2.5:7b on
  the same run: both PRs "possible", no line promoted, no false "affected".
- The first 3b run had no call budget and was still reviewing govbr_auth after
  40 minutes when it was cancelled; hence the per-bump cap.
- Review is slow on a CPU runner: 2 calls for 12 candidates took 619 s with
  the 7B model. Concurrency and timeouts come on day 6; caching already makes
  re-runs free.
- Plan changes: Python stays on the stdlib `ast` (exact, no extra dependency);
  embedding ranking and config-file usages move to day 4, where they can be
  measured on the dev split. No npm demo PR yet: the axios 0.x to 1.x bumps
  found span hundreds of note lines, too slow for the CPU workflow; day 3's
  miner will supply npm cases.

Next (day 3): the dataset miner (Dependabot/Renovate PRs with human follow-up
commits as labels, clean merges as no-impact), splits by repo, the import-grep,
symbol-grep and naive-prompt baselines, and `upgrade-impact eval` with
precision/recall, false-alarm rate and bootstrap CIs, with and without review.


## Day 3 — 2026-11-23: dataset and eval harness

Built:

- `upgrade-impact mine`: scans the first-parent history of public
  repositories (bare partial clones over HTTPS, no token) for merged
  Dependabot/Renovate PRs. Merge commits give the PR's own commits; bot-authored
  squash merges give human `Co-authored-by` trailers. A human commit that
  changed an existing source file makes an impact case, labelled with the
  old-side hunks in the snapshot (the bot's commit, or the squash's parent);
  a bot-only, manifest-only PR is a no-impact case unless a later human commit
  names the package or reverts it. Majors and 0.x minors of imported packages
  only; at most 6 clean cases per repository; split by repository (ADR 0003).
- `data/cases.jsonl`: 154 repositories scanned, 51 contributed. 259 cases:
  dev 23 impact + 97 no-impact (22 repositories), test 38 + 101
  (29 repositories). 46 of the 61 impact cases are squash merges with a human
  co-author. The `httpx` 0.28 case from day 1 (`fastapi-pagination#1373`) came
  out of the miner with the same label (`tests/conftest.py:271`, plus the
  import line the maintainer also changed).
- `upgrade-impact eval`: the tool, import-grep, symbol-grep and a naive single
  prompt on the same snapshot and the same cached notes; file and line
  precision/recall, detection, false alarms, strict and lenient scoring,
  repository-level bootstrap intervals, call and token totals, per-case
  predictions in `cases.jsonl`, `--gate`, `--per-label` sampling.
- CI: an eval job on the dev split with the fake provider, gated by
  `data/gate.json` (every case scored, no system errors, sanity floors); the
  installed wheel runs a two-case eval. The `real-model` workflow takes
  `eval_per_label` to run the eval with Ollama on a fixed dev sample.

Found while building:

- The first miner pass labelled `github/codeql-action` bumps with ~1,000-hunk
  changes to `lib/*.js`: the repository commits its compiled bundle. Fix files
  with more than 40 hunks or 300 changed lines are now dropped as generated.
- Impact cases are rare: across 154 active repositories only 61 bumps had a
  human push a fix onto the bot's PR. Many large projects (fastapi, pydantic-ai,
  moto, kombu) had none; maintainers there fix in separate PRs, which this
  miner cannot see. The set over-represents projects that fix on the bot's
  branch.
- Release notes are the bottleneck for "unknown" answers: in the build sandbox
  (no GitHub API) most cases had no notes; in CI, with GitHub Releases, 3 of 23
  dev impact cases and 11 of 97 clean ones still had none (packages without a
  GitHub repository in their registry metadata, or without releases or a
  CHANGELOG).
- Measured in CI on the dev split
  ([run 45184488973](https://github.com/xeeshan16/upgrade-impact/actions/runs/45184488973)),
  no model involved: import-grep detects 91.3% (81-100) of impact cases with
  63.5% file recall, but flags 100% of clean bumps and 10.5 lines per case;
  symbol-grep detects 26.1% (12-38) with 37.0% file precision and 23.7%
  (14-34) false alarms. The fake provider's numbers for upgrade-impact and the
  naive prompt are pipeline checks, not results.
- A real-model eval on a dev sample (4 impact + 4 clean cases, qwen2.5:7b,
  at most 3 review calls per bump) was started in the `real-model` workflow;
  its numbers go into tomorrow's entry.

Next (day 4): treat release notes as untrusted input (fencing is in place;
injection checks and output validation), slice long changelogs by version,
follow migration-guide links, the deprecation-history context for the
govbr_auth false alarms, and calibrate "no impact", each measured on the dev
split with a real model.


## Day 4 — 2026-11-24: quality and safety ("no impact" has to be earned)

Day 3's real-model eval on the fixed dev sample (qwen2.5:7b, 4 impact + 4
clean cases,
[run 45186482397](https://github.com/xeeshan16/upgrade-impact/actions/runs/45186482397))
answered "review" for every case that had release notes and flagged no line:
0% false alarms, but 0% detection, and never a "no impact". Its artifacts are
not readable from the build sandbox, so the first change made the eval explain
itself in the CI log; everything after that was found by reading it.

Built:

- **Runtime floor check** (`runtime.py`): "Drop support for Node.js v18",
  "requires Python 3.10 or later" and similar are compared with the floor the
  project declares (`engines.node`, `requires-python`, Poetry's `python`,
  `python_requires`), at the precision the note uses, citing the manifest
  line. Eval snapshots and PR downloads now include the root manifests.
- **Second reading** (`recheck.py`): unclaimed breaking-looking note lines go
  back to the model, 20 per call, one verified answer per line. "Yes" becomes
  a claim; "no" dismisses the line unless it names something the code uses
  from the package (the reachability guard). Failures keep the line.
  `UPGRADE_IMPACT_RECHECK=off` disables it.
- **Injection tripwire** (`guard.py`): note lines that read like instructions
  to a model are reported, can't be dismissed, and keep a bump from "no
  impact" (ADR 0004).
- Section headings no longer count as unclaimed changes.
- **Changed defaults**: matched to the calls that do *not* pass the parameter
  (calls that set it are unaffected); changed-default phrasings mark a line as
  breaking-looking; bare names in a default-change claim are parameters.
- Reports say why a bump is "review" and list ruled-out lines; the eval
  counts review causes and dismissals, lists injection-flagged lines and, for
  small runs, every case and its claims.
- ADR 0004.

Found while building (each from the per-case output of a real-model run):

- The clean bumps were held by `### ⚠ BREAKING CHANGES` headings, "Remove old
  template" / "Remove outdated info from README" (sinon), "Remove
  sinon.defaultConfig" (never called by nestjs/nest), and "Drop support for
  Node.js v18" in a repository whose `package.json` requires `>= 20`.
- With those settled, mdn/yari's dotenv 16 -> 17 bump turned into a false
  "no impact"
  ([run 45399424834](https://github.com/xeeshan16/upgrade-impact/actions/runs/45399424834)):
  17.0.0 flipped the `quiet` default and the maintainer added `quiet: true` to
  four `config()` calls. Three bugs stacked: the parameter rule matched only
  calls that pass `quiet` (right for a removed argument, wrong for a default),
  "Default `quiet` to false" matched no breaking keyword, and the model put
  `quiet` in `symbols`. The safety net had been hiding all three behind
  unrelated unclaimed lines. Fixed in that order, re-measured after each
  ([45401201509](https://github.com/xeeshan16/upgrade-impact/actions/runs/45401201509),
  [45404111514](https://github.com/xeeshan16/upgrade-impact/actions/runs/45404111514)).
- The tripwire's first patterns flagged two real note lines in the dev split
  (CI eval, fake provider): uvicorn's "waiting for the client's close reply
  with a 10 second timeout" and an agent SDK's "...out of the system
  prompt". The eval now lists flagged lines; "reply with" now has to start a
  sentence (or say "only"), and a bare "system prompt" no longer counts. Both
  lines are regression tests.

Measured (qwen2.5:7b, same 8-case dev sample, at most 3 review calls per bump,
[run 45405936719](https://github.com/xeeshan16/upgrade-impact/actions/runs/45405936719)):

| | day 3 code | day 4 code |
|---|---|---|
| clean bumps answered "no impact" | 0 of 4 | 3 of 4 |
| false alarms (strict / lenient) | 0% / 0% | 0% / 0% |
| impact cases detected (strict / lenient) | 0% / 0% | 25% / 75% |
| file recall (strict / lenient) | 0% / 0% | 20% / 80% |
| lines flagged per case (lenient) | 0.0 | 7.4 |

On the same sample symbol-grep detects 75% with 0% false alarms but flags 22.1
lines per case; import-grep detects 100% with 100% false alarms. These cases
drove today's fixes, so this is development progress on a tiny sample, not a
result; the held-out split is scored on day 7. The remaining "review" on a
clean bump (sinon) is a claim with no API ("one breaking change, which only
affects sinon-test"); redis's 49 "possible" lines come from a default-change
claim naming four options; ormar's `engine=` matches stay "possible" because
the notes never name the API in a form the review accepts.

Plan changes: following migration-guide links and the deprecation-history
context move to day 6 if the real-model runs there show misses they would fix;
embedding ranking and config-file usages move to the roadmap (no measured case
needed them). See PLAN.

Next (day 5): the GitHub Action (job summary, annotations, JSON output),
grouped PRs with many packages, and the MCP server (`assess_bump`,
`find_usages`, `get_release_notes`) with configs for Claude Code, Cursor and
VS Code.


## Day 5 — 2026-11-25: where developers work

Built:

- **Grouped PRs.** Dependabot's grouped updates list packages that moved only
  in a lock file in the PR body, as "Updates `pkg` from A to B" lines or, for
  bigger groups, a `| Package | From | To |` table. Both are read; notes that
  Dependabot quotes inside `<details>` are skipped (they can contain their own
  "Updates ..." lines). Each package is checked on its own, bumps are listed
  worst first, and the PR's verdict is the worst one. `--only` picks packages.
- **CI outputs for `check`:** `--json-out`, `--summary-file`, `--annotate`
  (a warning per affected line, a notice per possible one, capped at GitHub's
  10 per level with a count of the rest) and `--fail-on` (exit code 3). The
  JSON now carries the verdict of the report and of each bump.
- **GitHub Action** (`action.yml`, composite): installs from the action's own
  checkout, checks the triggering PR (or `pr-url`), writes the job summary,
  annotates lines, and outputs `verdict`, `affected-lines`, `packages` and
  `report-json`. With no model configured it says so and runs the no-model
  check rather than failing on a missing Ollama. Example workflow in
  `examples/workflows/`.
- **MCP server** (`upgrade-impact mcp`): `assess_bump` (PR URL, manifest diff,
  or package and versions), `find_usages` and `get_release_notes` (no model),
  with structured output, progress per package, local paths limited to the
  working directory or `UPGRADE_IMPACT_MCP_ROOTS`, one model call at a time,
  release-note text labelled as untrusted and instruction-like lines flagged.
  The JSON-RPC layer is the stdio implementation from ci-pinpoint. Configs for
  Claude Code, Cursor and VS Code in `examples/mcp/`.

Found while building:

- The PR-body fallback for release notes handed a grouped PR's whole body to
  every package. In the grouped test PR, `rich` (no notes found anywhere) came
  out "no impact" by reading the httpx notes quoted in the body. Each package
  now gets only its own block of the body, and `rich` is "unknown", as it
  should be.
- Workflows triggered by Dependabot don't get repository secrets, so an Action
  that needs an API key would fail on exactly the PRs it is for. The example
  workflow and README say to add the key as a Dependabot secret, and without
  any key the Action degrades to the no-model check instead of erroring.

Verified:

- Locally: ruff, mypy strict and 332 tests (92% coverage), including the
  official MCP client SDK driving `upgrade-impact mcp` as a subprocess, and
  the action's shell script against a manifest diff with the fake provider
  and with no model.
- In CI
  ([run 45619033448](https://github.com/xeeshan16/upgrade-impact/actions/runs/45619033448),
  `5646d63`): the action itself (`uses: ./`) on the real fastapi-pagination
  httpx bump returns `verdict=review` with `tests/conftest.py:271` among the
  matched lines, `fail-on: review` fails the step, and the no-model path runs;
  the installed wheel's MCP server answers the handshake and lists its three
  tools.
- Not yet: a real grouped PR (the dataset has none; the formats are tested
  from their documented shapes) and the Action with a real model (added to
  the `real-model` workflow, which runs after CI on main).

Next (day 6): OpenTelemetry traces and metrics, token and cost accounting,
concurrent checks of grouped PRs, timeouts, a Docker image smoke-tested in
CI, the threat-model ADR, and a larger real-model eval run on the dev split.


## Day 6 — 2026-11-26: production concerns

Built:

- **Cost accounting.** Every report ends with the check's model calls (cached
  ones counted), tokens, estimated cost and wall time; the JSON has an
  `accounting` object and per-bump `elapsed_s`. Prices: a small table of
  published list prices for common hosted models, `$0` for Ollama and the
  fake, `UPGRADE_IMPACT_PRICE_IN` / `_OUT` override both, and an unknown hosted
  model says "cost unknown" instead of a guess.
- **Parallel grouped PRs and a time budget.** Packages run on a pool
  (`--jobs`, default 4) with model calls capped by
  `UPGRADE_IMPACT_MODEL_CONCURRENCY` (default 1, since Ollama serves one
  request at a time and queued requests would hit the timeout). Bumps keep
  their order; progress numbers stay monotonic for MCP clients. `--max-seconds`
  (action input `max-seconds`) bounds a check: model stages not started when
  it runs out are skipped, listed in `skipped`, and the bump is "review",
  never "no impact". Per-call timeouts and retries with backoff already
  existed (day 1).
- **OpenTelemetry** (`upgrade-impact[otel]`, `UPGRADE_IMPACT_OTEL=1`): a
  `check` span, a `bump` span per package (context is copied onto the worker
  threads, so a parallel check is still one trace), and `notes`, `index`,
  `extract`, `recheck`, `review` spans with counts; counters for model calls,
  tokens, cost and verdicts, and a stage-duration histogram. OTLP/HTTP with
  `OTEL_EXPORTER_OTLP_ENDPOINT`, stderr otherwise. Spans carry metadata only.
- **Docker image**: non-root, with the OpenTelemetry extra.
- **Secret redaction** in the code windows the review step shows the model
  (token formats, authorization headers, URL credentials, string literals
  assigned to secret-sounding names); the report counts redactions. Found
  while writing the threat model: the calls the review reads are HTTP and SDK
  client calls, which is where hard-coded bearer tokens sit, and with a
  hosted provider those windows leave the machine. The first version of the
  name pattern backtracked catastrophically on long identifier runs (a test
  hung); it is now bounded, with a test on a 4,000-character line.
- **ADR 0005, threat model**: inputs by who controls them, nine threats
  (injection aimed at the verdict or at the agent, code execution, archive
  extraction, leaking code and credentials, MCP paths, cost, cache poisoning),
  what the code does and what is left.
- The `real-model` workflow takes the eval split as an input, so day 7 can
  score the held-out split with Ollama.

Verified:

- Locally: ruff, mypy strict, 377 tests (92% coverage), including spans and
  metrics read back from the OpenTelemetry SDK's in-memory exporters (bump
  spans parented to the check span across threads), the model-call cap under
  8 concurrent callers, and a review prompt that contains the call but not
  the hard-coded key. A CLI run with `UPGRADE_IMPACT_OTEL=1` on the fixture
  repo printed all seven span types and four metrics to stderr. The Docker
  image could not be built locally (Docker Hub is not reachable from the
  sandbox).
- In CI ([run 45825534275](https://github.com/xeeshan16/upgrade-impact/actions/runs/45825534275),
  `3676623`): the image builds, prints its version, answers the MCP handshake
  over `docker run -i`, and checks a mounted repository with real httpx notes
  and the fake provider, with all span types on stderr.
- Started: the real-model eval on 6 impact + 6 clean dev cases with
  qwen2.5:7b ([run 45826198009](https://github.com/xeeshan16/upgrade-impact/actions/runs/45826198009));
  CPU inference takes hours, so its numbers go into tomorrow's entry.

Next (day 7): run the held-out split (deterministic baselines on all of it,
upgrade-impact and the naive prompt with qwen2.5:7b on a fixed sample),
report the measured table with dataset, provider, model and settings, README
polish with the architecture diagram, ROADMAP, a clean-install check and the
`v0.1.0` tag.

## Day 7 — 2026-11-27: finish

Built:

- **Held-out evaluation, scored once.** A manual `baselines` workflow scores
  the no-model systems on a whole split; it ran on all 139 test cases. The
  real-model eval ran on a fixed 10 + 10 sample of the test split with
  qwen2.5:7b on Ollama (CPU runner, no cached replies, at most 3 review calls
  per bump): about 5 hours, 71 model calls for upgrade-impact.
- **Results** (README, "Held-out results"): on the 10 clean bumps
  upgrade-impact flagged no affected line (import-grep flagged all 10,
  symbol-grep 4, the naive prompt 5); it detected 2 of 10 impact cases
  strictly and 4 of 10 with "possible" lines (import-grep 9 of 10). It called
  5 impact cases "no impact". Reading them: a deep import path
  (`react-ace/lib/ace`), REST routes called as strings
  (`@octokit/plugin-rest-endpoint-methods`), a transitive dependency
  (`vite-plugin-pwa` via workbox) and two packages whose short notes describe
  no break. The README says this plainly, in the status, the evaluation and
  the limitations.
- **ROADMAP** ordered by those misses: import paths and string-addressed APIs
  as usages, holding "no impact" when the notes are thin, deprecation history,
  migration-guide links, embeddings, config files, a hosted-model comparison,
  plus good-first-issue items. Anything that fixes a held-out miss has to be
  measured on new cases.
- README polish (status, held-out tables with dataset, provider, model and
  settings, "What I'd do next"), version 0.1.0, CHANGELOG 0.1.0.

Verified:

- Locally: ruff, ruff format, mypy strict, 377 tests. A clean clone of
  `7d4892f` installed with `uv tool install .` prints `upgrade-impact 0.1.0`,
  checks a small httpx project (`--no-llm` and the fake provider; release
  notes came from the CHANGELOG because the sandbox cannot reach the GitHub
  Releases API for other repositories) and answers the MCP `initialize` and
  `tools/list` requests with its three tools.
- In CI: [run 46046208425](https://github.com/xeeshan16/upgrade-impact/actions/runs/46046208425)
  on `7d4892f` (lint, tests on 3.11-3.13, dev eval gate, the Action on the
  real PR, package and Docker smoke tests); held-out runs
  [46001813142](https://github.com/xeeshan16/upgrade-impact/actions/runs/46001813142)
  (real model) and
  [46002112645](https://github.com/xeeshan16/upgrade-impact/actions/runs/46002112645)
  (baselines).
- The `v0.1.0` tag push was refused (HTTP 403); the maintainer pushes it:
  `git tag -a v0.1.0 7d4892f -m "upgrade-impact 0.1.0" && git push origin v0.1.0`.

## Maintenance — 2026-12-02: thin release notes no longer earn "no impact"

Why: the held-out eval's worst result was "no impact" on 5 of 10 breaking
bumps. Three of those came from notes that never describe the break (two
quiet majors, one dependency raised to a new major); the ROADMAP's third
"Answers" item.

Built:

- `gaps.py`: quiet majors (a semver-major bump whose notes have no
  breaking-looking line and gave no verified claim) and dependency majors
  (note lines raising a runtime dependency to a new major, tooling and dev
  dependencies skipped) become review causes `thin_notes` and `dependency`,
  with their own reasons; dependency lines can't be dismissed by the second
  reading and are listed in the text, Markdown and MCP output
  (`d069aa4`). ADR 0004 amendment.
- `eval --no-llm` runs the tool's no-model path as
  `upgrade-impact (no model)` (`5627dc4`), and the eval counts the cases a
  cause alone holds at "review" (`d594c87`), which is what a check costs.

Measured (dev split, 120 cases, no model, baselines run
[46888184841](https://github.com/xeeshan16/upgrade-impact/actions/runs/46888184841)):
quiet majors alone hold 4 of 23 impact and 12 of 97 clean bumps; dependency
majors alone hold 0 and 1. The no-model path's "no impact" answers went from
31 (5 impact) to 14 (1 impact). Not re-scored on the test split, because the
causes were found by reading it. Not yet measured with a model.

Verified locally: ruff, ruff format, mypy strict, 412 tests (35 new). In CI:
green on `5627dc4` and `d594c87`.

## Maintenance — 2026-12-03: migration guides the notes link to

Why: the first model run since the thin-notes checks
([run 46890484334](https://github.com/xeeshan16/upgrade-impact/actions/runs/46890484334),
qwen2.5:7b, 6 + 6 dev cases, all replies from the reply cache of earlier real
runs) still answered "no impact" on mdn/yari's webpack-dev-server 4 -> 5 bump.
The notes were only a link to `migration-v5.md`; a claim naming nothing cited
that line, review cleared the one call, and the verified claim lifted the
quiet-major check. The guide lists the options the project's fix changed.

Built:

- `guides.py` (`5a8c30b`): on major bumps, follow migration-guide links into
  the package's own GitHub repository (one hop, two guides, 300 lines, code
  fences dropped, version-sliced). Guides become `migration-guide` notes
  sections. A guide linked but not read is listed (text, Markdown, MCP
  `unread_migration_guides`, `get_release_notes`) and is a review cause
  (`guide`) that a verified claim does not lift. `versions.crosses_major` is
  shared so `notes`-level code needs no import of `gaps`. The eval notes
  cache is versioned and the CI/baselines cache keys follow it. ADR 0006,
  threat model T8b. A real fixture (the first 120 lines of the guide, MIT)
  and a regression test that replays the failure.
- Eval guide counts per label (`9b51549`).

Measured: the model run above (README, "After 0.1.0"); the whole dev split
without a model
([run 47111229766](https://github.com/xeeshan16/upgrade-impact/actions/runs/47111229766)):
guides read for 2 of 23 impact and 0 of 97 clean bumps, linked but unread for
2 and 2, no verdict changed. A qwen2.5:7b run on the same 6 + 6 dev cases with
guides is in progress
([run 47111234868](https://github.com/xeeshan16/upgrade-impact/actions/runs/47111234868));
the webpack-dev-server case has new prompts, so it runs on CPU for real.

Verified locally: ruff, ruff format, mypy strict, 429 tests (17 new). Each of
the two commits passes on its own. In CI: green on `9b51549`
([run 47111152865](https://github.com/xeeshan16/upgrade-impact/actions/runs/47111152865)),
including the dev eval gate with re-fetched notes.

## Maintenance — 2026-12-04: options objects passed by name

Why: the qwen2.5:7b run on the 6 + 6 dev cases with migration guides
([run 47111234868](https://github.com/xeeshan16/upgrade-impact/actions/runs/47111234868),
commit `9b51549`) fixed the wrong "no impact" on mdn/yari's
webpack-dev-server bump (impact bumps: 2 affected, 3 review, 0 no impact,
1 unknown; clean bumps unchanged at 2 no impact, 4 review; strict detection
1 -> 2 of 6, no false alarm). The hit came from the `close` claim. The guide's
`https` -> `server` claim was "not found": yari writes `https` in a config
module that returns the options and never imports the package, and
`start.js` passes the result by name. The index recorded that call with no
keywords at all.

Built (`bc1eab6`):

- `index/js_options.py`: resolves a call argument (or a spread inside a
  literal argument) through object literals and spreads, same-file
  bindings, local functions that return an object, and relative ESM and
  CommonJS modules; stops at parameters, names declared more than once,
  other packages, cycles and after 8 hops.
- The call's keywords include the followed keys; each key is also an
  `option` usage at its own line, matched by parameter claims only (not by
  changed defaults or symbol claims, and not a review candidate for claims
  that name no API). ADR 0007. Shared tree-sitter helpers moved to
  `index/_ts.py`.
- A fixture repository (`tests/fixtures/repos/jsoptions`) and 7 tests: a
  config module reached through a spread and a default export, CommonJS
  with an unresolved spread, a shadowed name, TypeScript named exports and
  nested keys, and the matching rules.

Measured (index only, no model, all 59 npm bumps of the dev split, snapshots
exported with `git archive`, the 0.1.0+ code at `2a928fe` against `bc1eab6`):
fixed hunks within two lines of a usage 13 -> 14 of 37 on the 11 impact
bumps (only the webpack-dev-server case changed); 2 of 48 clean bumps gained
one option usage each; indexing time 30.8 s -> 30.4 s for all 59. On yari's
snapshot the call at `start.js:112` now carries 27 keywords instead of none
and `https` is recorded at `webpackDevServer.config.js:97`.

With the model (qwen2.5:7b, same 6 + 6 sample, commit `bc1eab6`,
[run 47339560640](https://github.com/xeeshan16/upgrade-impact/actions/runs/47339560640),
49 of 51 replies cached): the `https` claim went from "not found" to
"possible" at `start.js:112` and `webpackDevServer.config.js:97`; review did
not confirm them, so strict detection is unchanged (2 of 6). Lenient hunk
recall 20.0% -> 22.9%, lenient file recall 52.9% -> 58.8%; the `proxy` claim
also reached a config line the fix did not touch. Verdicts and false alarms
(0 of 6) unchanged.

Verified locally: ruff, ruff format, mypy strict (src and tests), 436 tests
(7 new). In CI: green on `bc1eab6`
([run 47339553675](https://github.com/xeeshan16/upgrade-impact/actions/runs/47339553675))
and `edaedac`
([run 47340331872](https://github.com/xeeshan16/upgrade-impact/actions/runs/47340331872)).

## Maintenance — 2026-12-05: module paths and npm entry points

Why: the next roadmap item was "import paths as usages", motivated by the
held-out react-ace 14.0.1 -> 15.0.0 miss in apache/superset, described as a
`react-ace/lib/ace` deep import that stopped working. react-ace 15.0.0 did
add an `exports` map that hides `lib/ace` (checked in the registry), but
re-reading the case showed superset imports only `react-ace`, and the
labelled lines are a regression test the bump commit added for react-ace
15's switch to fast-equals. The README's description was wrong and is
corrected. The packaging breaks themselves (a new `exports` map, a package
going ESM-only) are common and notes rarely mention them, so they were
built anyway and measured on the dev split for what they do.

Built:

- `449a2ac`: import usages carry `module` and `import_style`; `jest.mock`,
  `vi.mock`, `vi.importActual`, `require.resolve` and similar calls are
  indexed as imports of the path they name; a claim naming a module path
  matches imports of it or of a module below it (Python too). 6 tests.
- `6c60093`: `fetch_notes` attaches the npm manifests (`type`, `main`,
  `exports`) of both versions from the registry document it already
  downloads (eval notes cache `v3`); `entrypoints.py` resolves subpaths the
  way Node does (subpath keys, `*` patterns with the most specific winning,
  folder keys, conditions in key order, fallback arrays, `null`) and reports
  deep imports the new map hides (affected; type-only possible) and
  `require()` of entries that lost their CommonJS build (possible, affected
  under a declared Node floor below 20.19 / 22.12) as `package.json` claims,
  with or without a model; the review skips them; text, Markdown,
  annotations and MCP name the source. ADR 0008. 34 tests, using the real
  published manifests of react-ace 14.0.1 / 15.0.0 and chalk 4.1.2 / 5.0.0.

Measured (index and registry only, no model, all 59 npm bumps of the dev
split, snapshots exported with `git archive`, locally): the end version
changed its entry points in 10 bumps; in 4 of them the code had a deep
import or a `require()` to judge (`html-validate/jest` and `js-yaml`, which
kept their CommonJS builds; two `@mozilla/glean` subpaths and
`react-toastify/scss/`, still exported). The checks raised nothing in all 4,
and none of the 11 labelled fixes is about entry points: no false alarm and
no recall gain on this split. No `jest.mock`-style module reference occurs
in any of the 59 snapshots. Worked example, not a dataset case: a
hypothetical slash 3.0.0 -> 4.0.0 bump on alphagov/govuk-frontend at
`8522550` gives "affected" on its two `require('slash')` lines, because the
project declares node `^22.11.0` (README).

Verified locally: ruff, ruff format, mypy strict (src and tests), 476 tests
(40 new), 94% line coverage of `entrypoints.py`.

## Maintenance — 2026-12-09: version skew from lock files

Why: the next answer-quality roadmap item was "string-addressed APIs",
motivated by the held-out `@octokit/plugin-rest-endpoint-methods` 17 -> 18
miss in github/codeql-action, filed as "REST routes the code calls as
strings". Reading the fix commit (`1bcdd0c`) showed something else: 18.0.0
only added methods, `@actions/github` still required `^17.0.0`, so npm kept
a second copy for it, and the code typed `@actions/github`'s client with
the v18 `Api` type. The fix changed the type imports and the alias. The
README's description was wrong and is corrected, and the cause that is
actually in the data (version skew) was built instead.

Built:

- `npm_semver.py`: npm's range grammar (`^`, `~`, x-ranges, hyphens, `||`,
  pre-release rules); aliases, tags, git and file specifiers are unknown,
  not guessed. 53 table tests.
- `lockfiles.py`: one reader for `package-lock.json` / `npm-shrinkwrap.json`
  v1 to v3 (with Node's lookup for which copy a dependent gets), Yarn 1 and
  2+ (descriptors name the entry that resolves them), and pnpm 5.x to 9.x
  (peer ranges; resolved versions only for ordinary dependencies; pnpm 10's
  two-document files). Unrelated lock files are skipped on a text check
  before parsing. PyYAML is a new runtime dependency.
- `skew.py`: a range that accepted the old version and rejects the new one
  is skew; lock files that install neither version line are ignored. A
  file that imports the package keeping the old copy and imports the
  bumped one type-only (or checks `instanceof` against it) gives a
  `lockfile` claim, "possible"; a peer range left behind holds "review";
  the rest is listed. Wired into `check_bump` (with and without a model),
  text, Markdown, annotations and the MCP assessment (`version_skew`). PR
  downloads and eval snapshots keep lock files (`snapshots-v3`). ADR 0009.

Measured (lock files and index only, no model, all 59 npm bumps of the dev
split, locally): 50 have a lock file and 10 show skew (9 clean, 1 impact).
The first rule, "possible wherever the code imports both packages", raised
claims on 8 of them, 7 clean, none about what a fix changed; that is why
claims now need a type-only import or an `instanceof` check. With it, no
claim on the split, one clean bump at "review" for a peer range (nestjs/nest
file-type 20 -> 21), no recall gain (no labelled fix is a skew). On the
held-out octokit case, read to design the rule and not re-scored, the
claim lands on all four source lines the fix changed. The README shows that
run's real output.

Verified locally: ruff, ruff format, mypy strict (src and tests), 548 tests
(72 new).

## Maintenance — 2026-12-10: deprecation history

Why: CI was green on main in all three finished repositories. The README's
own Limitations and "What I'd do next" listed deprecation history first, and
it is behind both demo PRs: httpx 0.28.0 says only "the deprecated `app`
argument has now been removed", so every `app=` call was "possible",
including all 36 `ASGITransport(app=...)` calls in govbr_auth#53 (a clean
bump). The notice that names the replacement is in 0.27.0, outside the range.

Built:

- `history.py` (`e29c7f7`): a note line that says what it removes was
  deprecated, naming it in backticks, triggers a lookup in the notes of the
  30 releases up to the starting version (`notes.earlier_sections`, same
  sources as the bump's notes). Lines that say "deprecat…" and name the same
  thing in code are kept, newest first, 3 per name and 12 in all, never a
  line the injection guard flags. They live in `ReleaseNotes.history`,
  numbered after the notes: never extracted, never unclaimed, not reachable
  by extraction's quote check.
- For parameter-only claims, a notice is split into the deprecated subject and
  the replacement (lexical: "use", "in favour of", "replaced by", "instead
  of"). Calls to a replacement API are cleared with the notice as the reason;
  calls that pass the parameter to the subject API become direct (forwarded
  `**kwargs` stay possible); an API on both sides is never a replacement
  (`Limits(max_keepalive=)` → `Limits(max_keepalive_connections=)`).
- The review prompt shows the linked notice after the claim's lines, marked
  "earlier release", with one sentence on replacements; verdicts may cite it.
  Prompts without history are unchanged, so cached replies stay valid.
- Output: `history` per claim result (JSON), `earlier N…` lines and the reason
  for each deterministic clear in text and Markdown, `earlier_deprecations`
  in MCP `get_release_notes`. ADR 0010.
- `c93315d`: the eval report counts the cases where a notice was read.

Measured:

- Real model (qwen2.5:7b on Ollama, CPU runner,
  [run 48552860163](https://github.com/xeeshan16/upgrade-impact/actions/runs/48552860163)
  vs [run 48309327863](https://github.com/xeeshan16/upgrade-impact/actions/runs/48309327863)
  on the previous commit): govbr_auth#53's `app` claim went from 30 possible
  and 6 model-cleared lines to 0 possible and 36 cleared by the notice, and
  the bump from 5 model calls (9,451 tokens in, 3,119 out, 927 s) to 3 calls
  (5,127 in, 1,659 out; 319 s and 713 s on two runs, CPU runners vary). It stays
  "review" because the model read 0.28.1's SSL fix as a behaviour change
  naming no API. fastapi-pagination#1373's true positive
  (`AsyncClient(app=app)`) is unchanged: "possible", because the notice
  names only the replacement. The model now names `httpx.AsyncClient`
  correctly, but the notes don't, so it does not count.
- Dev split, CI, fake provider: the lookup fires on 1 of 120 bumps (that
  httpx bump, 3 notice lines). The dev metrics in that CI run moved
  (strict detection 13.0% → 8.7%), but not because of this change. The notes
  cache key moved to `v4`, so CI regenerated the fake replies it had been
  restoring from an old cache. A local A/B of `4e0650d` against the new
  commit on the 23 dev impact cases, with fresh fake replies and the same
  notes, gives identical metrics. The test split was not re-scored.

Follow-up fix (`486c8d5`): with the `app` lines no longer using up the review
budget, qwen2.5:3b reached "JSON request bodies use a compact representation"
on govbr_auth and called two `response.json()` lines affected, with verified
citations and `notes_api` "JSON", so a clean bump became "affected" (run
48552860163). For a claim that names nothing, a prose word now confirms a line
only through an argument it passes (`json=`); a function or method name must be
written as code in the notes. ADR 0002 amendment, 3 tests (the `response.json()`
case fails without the fix). On
[run 48558128875](https://github.com/xeeshan16/upgrade-impact/actions/runs/48558128875)
the JSON claim's two "affected" verdicts counted as unclear and the bump was
"review" (0 possible, 36 cleared, 10 claims naming no API). That run's
extraction gave 14 claims rather than 5, so it is not a controlled comparison.

Verified locally: ruff, ruff format, mypy strict (src and tests), 575 tests
(27 new). CI green on all 8 jobs for `c93315d`
([run 48551252447](https://github.com/xeeshan16/upgrade-impact/actions/runs/48551252447));
`78cfc36` ([run 48555352941](https://github.com/xeeshan16/upgrade-impact/actions/runs/48555352941))
and `486c8d5` ([run 48557321454](https://github.com/xeeshan16/upgrade-impact/actions/runs/48557321454));
the push of `e29c7f7` was superseded before its CI finished, and the
real-model run of the docs-only `78cfc36` was cancelled to free the runner.

## Maintenance — 2026-12-14: files a package no longer ships

Why: CI was green on main in all three finished repositories. Of the
README's "What I'd do next" items, migration guides on docs sites need
fetching arbitrary hosts (not reachable from this sandbox to verify), and a
hosted-model comparison needs paid keys; the next one, files removed from
packages without an `exports` map, is deterministic and checkable here.
The ADR 0008 checks stop when the map allows a deep import, so a deleted
file was never found: antd 5.0.0 has no `exports` field and no
`dist/antd.css`, the import antd 4's own guide told people to write.

Built:

- `RegistryClient.tarball_files`: streams a version's tarball (50 MB cap,
  checked on `content-length` and while reading), lists regular files under
  the package folder without extracting, skips absolute names, `..` and
  other top-level folders, and caches the listing on disk by URL (published
  versions are immutable). `PublishedManifest.tarball` keeps the packument's
  `dist.tarball` (https only); without it the registry's usual URL is used.
- `entrypoints.needs_file_lists` picks the deep imports both maps allow; only
  then are the two tarballs listed. `ships` resolves a path like Node,
  bundlers and TypeScript (extensions, `index` files, folder `package.json`,
  bundler queries dropped, `exports` targets). A path the start version
  ships and the end version does not is a `tarball` claim (`M…`), affected,
  or possible for a type-only import. Text, Markdown, JSON, annotations and
  the MCP assessment show the source. A listing failure is a warning that
  names how many deep imports went unchecked. ADR 0011.
- `scripts/entrypoint_scan.py`: the registry-only npm checks over a dataset
  split, no model and no notes, with a JSON dump per case.
- Found on real input: the first dev-split scan showed
  `react-toastify/scss/main.scss` (mozilla/fx-private-relay) not resolving in
  react-toastify 9.1.3, which ships it. ADR 0008's resolver returned the
  target of a deprecated folder mapping (`"./scss/": "./scss/"`) without the
  rest of the path. Fixed, with a test on the real `exports` entry.

Measured (locally, registry and index only, no model):

- antd 4.24.16 -> 5.0.0 against adrianhajdin/project_cryptoverse at
  `69c792f` (not in the dataset): affected, one line, `src/index.js:10
  import 'antd/dist/antd.css'`, in about 3 s. The README shows the output.
  Release notes could not be fetched from the sandbox (GitHub API refused);
  the registry could.
- Dev split, all 59 npm bumps: 9 bumps deep-import 11 paths both maps allow;
  all 18 tarballs were listed and every path resolves in both versions, so
  it found nothing and flagged nothing. One bump (dotenv `16` -> 17.0.0) has
  no exact start version and no manifests. No labelled fix is a removed
  file, so there is no recall gain to report. The test split was not
  scored.

Verified locally: ruff, ruff format, mypy strict (src and tests), the full
test suite, 595 tests (20 new).

## Maintenance — 2026-12-17: config files as usages, and a broken README

Why: CI was green on main in all three finished repositories. Reading this
repository first showed that README.md on main was 31 MB (489,567 lines):
the 2026-12-14 documentation commit replaced an empty string, which put the
new "What I'd do next" paragraph between every character of the file, and
GitHub stopped rendering it. That came first. The feature work is the
roadmap's "config files" item, Python side: a ruff, mypy or pytest-plugin
bump in a project that never imports the tool had no usages at all, so a
verified removal claim settled as "no impact".

Built:

- The README restored exactly: splitting the damaged file on the inserted
  paragraph gives back the 807-line text, with that paragraph then put in
  the place it was meant to replace. `tests/test_docs.py` fails on docs over
  300 KB, a repeated prose paragraph, or a README that does not start with
  its title; it fails on `98922ab` and passes now. Pushed on its own first.
- `index/pyconfig.py`: reads `pyproject.toml`, `setup.cfg`, `tox.ini` and
  each tool's own file, keeps the sections the bumped package reads
  (plugins read their host's), and records settings and name-like values
  as `config` usages at their lines. TOML keys are kept only when `tomllib`
  agrees; strings of several plain words give no values; snippets are
  redacted. Matching rules in `match.py`; the pipeline adds config usages
  for PyPI bumps; reports count them separately. ADR 0012.
- `scripts/config_scan.py`: the index's reach over a dataset split, no
  model.
- Found on real input while building: the first version took every word
  of supervisor's log format and marker descriptions as values (128 ruff
  usages, 33 for pytest-asyncio, most of them words like `the`); strings
  of several words now need each word to look like a code, flag or
  identifier (123 and 13).

Measured (locally, no model):

- home-assistant/supervisor at `6ebc26e`: ruff 13 settings + 110 rule
  codes, pytest and its plugins 13, mypy 9; httpx and pylint's own
  repositories parse with no errors. The `check --no-llm` output is in the
  README. Release notes could not be fetched from the sandbox.
- Dev split, all 61 PyPI bumps: 3 have a config section of the package
  (16 settings and values, all three labelled no-impact), no labelled fix
  is a config file, 0 parse errors. The dataset only holds bumps of
  imported packages, so it cannot show a recall gain; a mined set of
  config-only bumps is now a roadmap item. The test split was not scored.
- Not measured with a model: no real config-break PR was verified in time
  to add to the real-model demo.

## Maintenance — 2026-12-21: instances shared between modules

Why: CI was green on main in all three finished repositories. The roadmap
says making "no impact" trustworthy comes first, and one way it was earned
wrongly is a layout most applications use: a client created once at module
level and imported everywhere. The file that calls `client.get(...)` never
mentions the package, so it was not even parsed, and a verified claim
about those calls found nothing.

Built:

- `index/python.py`: modules export their module-level instances of
  package classes and their top-level functions annotated to return one;
  importers bind them by name, as a module (`from app import deps`,
  `import app.deps as d`) and through barrels, hop by hop up to three
  hops. The usage's `via` names the defining line, so the match reason
  and the review prompt explain why a line that never names the package
  is a candidate. ADR 0013.
- Found while measuring: the first version doubled indexing time on the
  dev split (96 s to 182 s) by re-reading whole files each round and
  parsing every file that mentioned `utils` or `deps`. Rounds now read
  module-level statements only, and a file is parsed only when an import
  statement names a sharing module: 95.5 s, same usages. Pushed as its
  own commit.
- `scripts/reach_scan.py`: how many labelled fix lines and files the code
  index reaches over a split, and how many usages came through another
  module, without a model.
- Tests: by-name, module and barrel imports, factories (sync and async,
  string annotations), the hop limit, names that are not package
  instances, the import-line filter, and the whole pipeline with a
  scripted model, which now answers "review" at the call in `routes.py`
  where it answered "no impact". They fail on the previous code.

Measured (locally, no model):

- Dev split, 61 PyPI bumps: 6,416 usages instead of 6,403; the 13 new ones
  are in 5 uriyyo/fastapi-pagination bumps (`Request.url` and
  `Response.headers` through the library's `request()` and `response()`
  helpers, `Faker.name` through a shared `faker = Faker()`), all correct
  on a hand check. Labelled fix lines reached: 5 of 106 before and after;
  impact bumps with a reached line: 4 of 12 before and after. The missed
  fixes are in files that do not use the bumped package, so this is reach,
  not a recall gain. The test split was not scored.

Verified locally: ruff, ruff format, mypy strict (src and tests), the full
test suite (656 tests; 7 new index tests).

## Maintenance — 2026-12-24: the report as a PR comment

The roadmap's first "where developers work" item. Reviewers of bump PRs read
the conversation, not the checks tab, and the action only wrote the job
summary and annotations.

- `upgrade-impact comment <PR URL> --report report.json` posts the Markdown
  report as one comment and edits it on re-runs; `--when impact` posts
  nothing for a clean bump but keeps an earlier comment current;
  `--dry-run` prints the body. The action's `comment` input (`false`,
  `true`, `on-impact`) runs it after the check and sets `comment-url`.
  ADR 0014.
- Untrusted text is neutralised before posting. The report quotes release
  notes and code, and in a comment `@octokit/...`, `@pytest.fixture` or a
  contributor's handle notifies someone, while `#123`, `owner/repo#123` and
  issue or PR links add "mentioned this" events to upstream issues. Outside
  code spans these get a zero-width space, and issue links go through
  `redirect.github.com`.
- The comment is found again by a marker on its first line, only among
  comments by the token's own account (by a bot, for the Actions token), so
  a person who pastes the marker does not get their comment overwritten.
  A POST is never retried blindly: after a lost reply the comments are
  listed again and the existing one is edited, so a retry never leaves two.
- A read-only token (Dependabot without raised `permissions`, a fork's PR)
  is a warning that names `pull-requests: write`; the step keeps the
  check's exit code.
- Bodies are cut below GitHub's 65,536-character limit at a line, closing
  any `<details>` the cut left open.
- Tests: neutralising (mentions, team handles, cross-repo references,
  `GH-`, issue links, code spans, fenced blocks, emails, HTML entities,
  escaped backticks), the body and its limit, comment ownership, create,
  edit, unchanged, impact mode, a lost POST reply, a 502 on PATCH, a 403,
  the CLI, and the action's shell step with a stub CLI (input mapping,
  output, warning, exit code kept).
- CI renders the comment for the real fastapi-pagination Dependabot PR on
  every push as a dry run (nothing is posted to a repository this project
  does not own), fails if anything in it would still notify or
  cross-reference, and uploads the body as an artifact.

Verified locally: ruff, ruff format, mypy strict (src and tests), the full
test suite (682 tests: 24 new, and the doc guards on the new ADR). A local `check --no-llm` of httpx 0.27.2 →
0.28.0 read the real changelog and `comment --dry-run` rendered it. Posting
for real was not tried: this project's CI token is read-only and the only
real bump PRs it runs on belong to other repositories.

## Maintenance — 2026-12-26: runtimes the project runs and tests on

Why: CI was green on main in all three finished repositories. The runtime
check is one of the ways a bump earns "no impact" (ADR 0004), and it read
only the root manifest. Running the new reader on real repositories first
showed both failure modes: expressjs/express declares `>= 18` and tests
Node 16 and 17 in `legacy.yml` on every pull request, and 23 of the dev
split's 120 bumps had no declared floor at all. This was the roadmap's
`.nvmrc` / `.python-version` / CI-matrix item.

Built:

- `runtime_pins.py`: version files (`.nvmrc`, `.node-version`,
  `.python-version`, `.tool-versions`, Heroku's `runtime.txt`), the root
  Dockerfile's `FROM node:` / `FROM python:`, and every `node-version` /
  `python-version` input in `.github/workflows`, with matrix lists,
  `include`, single-key `exclude` and `env` references resolved. Values come
  from the YAML node tree, so `3.10` is not 3.1 and every value keeps its
  line.
- `project_floor` returns the lowest of all of them (the manifest wins a
  tie) with the others attached; `declared_floor` is the old manifest-only
  floor. A pin or CI version is a release line (`22` is the newest 22.x),
  so it meets `>= 22.12`; a manifest's `>=22` does not. The `require()` of
  an ES module check (ADR 0008) uses the same rule.
- Reports: `runtime.kind` and `runtime.checked` (every place, as
  `path:line (kind: value)`), reasons in the words of each kind, and a
  `notice` annotation on the line that names a runtime the bump drops.
- PR downloads keep the files (`v4` key) and eval snapshots too
  (`snapshots-v4`); the miner still ignores them as labels.
- `scripts/runtime_scan.py`: both floors over a split, compared with the
  bumped version's published `engines.node` / `Requires-Python`.
- ADR 0015.

Found on real input while building:

- The first dev-split scan counted every CI job and changed 15 verdicts.
  Reading them: alphagov/govuk-frontend sets up Node 4 and 8 only to
  `npm install -g` an old Sass and Node 12.18 to `require.resolve` its built
  package, and uriyyo/fastapi-pagination's `runtime.txt` says `3.8` for a
  Netlify docs build while it requires Python >= 3.10. Jobs now count only
  if they install the project's dependencies, and `runtime.txt` only in
  Heroku's `python-3.x` form. After that, 0 of the 97 dev bumps with a
  declared floor changed.

Measured (locally, no model, no release notes):

- Dev split: 97 with a declared floor, 0 changed; 12 of the 23 without one
  now have a floor (11 meet the published requirement, 1 does not: apify/
  crawlee's release workflow on Node 18 against file-type's `>=20`).
- Test split, scanned once after the rule was fixed: 1 of 106 changed
  (octokit/core.js runs `npm ci` on Node 16 in `update-prettier.yml`; vite
  needs 18); 17 of 33 without a declared floor now have one, all meeting
  the requirement.
- PrefectHQ/prefect at `d8919a8`, `check --no-llm` with eventsource
  3.0.7 → 4.0.0 as a probe: "Drop support for Node.js v18" moved from
  unclaimed (2 lines, main) to ruled out by `.nvmrc` 22.13.0 (1 line).
- Not measured: answers with a model. The dataset's labels are code fixes,
  so it has no runtime-breakage labels to score recall on.

Verified locally: ruff, ruff format, mypy strict and the full suite (893
tests; 211 new, most of them parametrised cases).

## Maintenance — 2026-12-29: range requirements and real bot titles

CI was green on main. Took the roadmap's good first issue on version ranges
in titles, and found while reading real Dependabot PRs that it was a
correctness gap, not a cosmetic one: Dependabot's `widen` strategy (the
default for libraries) keeps the lower bound, so "Update pytest requirement
from <9,>=8 to >=8,<10" was read as pytest 8 → 8. The notes in `(8, 8]` are
empty, so a major came back with nothing to check; a `pyproject.toml` diff of
that shape, or `numpy<2` → `numpy<3`, was not found as a bump at all.

Shipped:

- `bump.range_bump` / `parse_title_range`: a bump whose lower bounds are equal
  or missing keeps both requirements (`from_spec`, `to_spec`), from the
  manifest diff (requirements files, PEP 621 and Poetry `pyproject.toml`,
  `package.json`) or the title. Specs must parse as requirements.
- `ranges.resolve_ranges`: before the check, each side becomes the newest
  release its range allows (PEP 440 / npm semver; pre-releases only when
  named; yanked and file-less PyPI releases skipped; deprecated npm versions
  skipped when another fits). The report's `versions:` line, the Markdown
  heading and the JSON say how.
- `PackageInfo.unavailable`; the registry client keeps each package document
  for its lifetime (the check read it twice).
- Found while measuring on real titles: gitmoji prefixes, a second
  conventional scope, the single-update group suffix and pip extras in the
  name stopped titles from parsing or named a project PyPI does not have.
- `scripts/range_scan.py`, `data/requirement-titles.tsv`, ADR 0016.

Measured (locally, no model, PyPI as of 2026-12-29, 300 real titles):

- 24 have a range whose lower bound does not move (21 widened, 3 upper bound
  only); all 24 resolve on PyPI. Titles that give two different versions of a
  package on PyPI: 219 → 262. Titles with no bump: 17 → 5 (Composer, Cargo).
- `check` on a widened `pyproject.toml` diff: pytest 8.4.2 → 9.2.0 and numpy
  1.26.4 → 2.6.0, where it used to stop with "no dependency bump found".
- Not measured: answers. GitHub is not reachable from this sandbox, so the
  notes for these bumps are checked only in CI (`test_live.py`, pypa/
  pip-audit#920), and the dataset has no widened bump to score (roadmap).

CI's first run of the new live test failed on real input: pip-audit#920
resolved to cyclonedx-python-lib 10.5.0 → 11.14.0 and read the 11.0 notes,
but found no usage, because the project imports `cyclonedx` and the import
name was guessed as `cyclonedx_python_lib`. Added to the import-name table,
and reading import names from the wheel is on the roadmap.

Verified locally: ruff, ruff format, mypy strict and the full suite (938
pass, 5 skipped; 45 new, plus 2 live tests: the PyPI one also ran locally,
the GitHub one runs only in CI).

## Maintenance — 2027-01-01: import names from the wheel

CI was green on main in all three finished repositories; upgrade-impact had
waited longest. Took the roadmap's "import names from the wheel" item,
because a wrong import name is a silent "no impact": the index finds no usage
and every claim settles against nothing. The last maintenance day hit it on
real input (pip-audit#920, fixed then by adding one more table entry).

Shipped:

- `sources/wheels.py`: finds a zip's central directory from the file's last
  66 KB (zip64 included), lists its names, and turns them into import names
  (modules, packages, namespaces followed down, `-stubs`, `.data/purelib`;
  private names and stray `tests`/`tools`/`utils`/`src` folders left out).
- `RegistryClient.wheel_import_names`: range requests only, with the body
  checked against `Content-Range`; a 416 for a suffix longer than a small
  wheel asks again by offset; listings cached on disk. `pypi_info` keeps one
  wheel URL per release (pure first).
- `import_names.resolve_import_names`: `--import-name`, then both versions'
  wheels plus table extras, then the table, then a guess reported as a
  warning. Used by `check_bump` and MCP `find_usages`; `eval` and `mine`
  unchanged so earlier numbers stay comparable.
- `scripts/import_name_scan.py`, ADR 0017, threat model T4b.

Found while measuring, fixed in the same change: versions written short
(`protobuf 6.33 -> 7.34` in a title) matched no PyPI key, so no wheel was
read; types-requests' 8 KB wheel answered the 64 KB suffix range with HTTP
416; `google.cloud._storage` leaked in as a name; cron-descriptor ships a
top-level `tools` package; and the first namespace depth limit (3) cut off
`opentelemetry/exporter/otlp/proto/http`.

Measured (locally, no model, PyPI as of 2027-01-01):

- 300 real Dependabot titles, 136 packages on PyPI: the old names matched
  nothing the package installs for 14 (15 bumps) and missed some names for
  10 (21 bumps); 78 unchanged.
- Labelled cases, 76 packages: 0 newly found, by construction (the miner
  kept only bumps the old names found); 2 gain names (`pytest`'s `py`,
  `tiktoken_ext`).
- This repository, opentelemetry-api 1.38.0 -> 1.46.2, `--no-llm`: 0 usages
  before, 6 now.
- Not measured: answers on the labelled set (needs mining with the new
  names, now on the roadmap).

Verified locally: ruff, ruff format, mypy strict and the full suite (977
pass, 6 skipped; 39 new, plus 1 live PyPI test that also ran locally).
