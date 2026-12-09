# ADR 0009: Version skew from lock files

Status: accepted (maintenance, 2026-12-09)

## Context

One of the five held-out bumps that upgrade-impact called "no impact" in
0.1.0 was github/codeql-action's `@octokit/plugin-rest-endpoint-methods`
17.0.0 -> 18.0.0. The README filed it under "REST routes the code calls as
strings". Re-reading the fix commit
([1bcdd0c](https://github.com/github/codeql-action/commit/1bcdd0c019f29ad522ba46d210df10af670d96ec))
showed that was wrong. 18.0.0 *added* twelve methods and removed nothing.
The build broke because `@actions/github`, which the code also imports,
depends on the package with `^17.0.0`: after the bump npm installed two
copies, 18.0.0 for the code's own `import { type Api }` and 17.0.0 under
`@actions/github`, and the code typed the client `@actions/github` returns
as `Octokit & Api`. The two `Api` types stopped agreeing. The fix replaced
the three type imports and the alias with
`InstanceType<typeof githubUtils.GitHub>`.

No release note can describe this: it depends on what else the project
installs. The project's lock file does describe it, exactly. Every npm
lock format records the range each installed package declares on its
dependencies, and most record which copy it got.

## Decision

1. **Read the lock files of the analysed code** (`package-lock.json` and
   `npm-shrinkwrap.json` v1 to v3, `yarn.lock` for Yarn 1 and 2+,
   `pnpm-lock.yaml` 5.x to 9.x). A lock file is used only when it installs
   the bump's old or new version line, so sample apps pinned elsewhere are
   ignored. The root and workspace packages are the project's own
   manifests, not dependents. PR downloads and eval snapshots now keep lock
   files (up to 32 MB each; snapshot cache `snapshots-v3`).
2. **Skew = a range that accepted the old version and rejects the new
   one**, evaluated with npm's semver rules (`^`, `~`, x-ranges, hyphens,
   `||`, pre-release handling) in a small module of our own. A range that
   already rejected the old version is an older split, not this bump's.
   pnpm records only the resolved version of ordinary dependencies; those
   count only in a lock file that already holds the new version, where a
   different version is a second copy.
3. **Two copies side by side are not a finding by themselves.** On the dev
   split, code imported a package that keeps the old copy next to the
   bumped one in 7 clean bumps (glob, minimatch, send, file-type twice,
   esbuild, light-my-request) and in one impact case whose fix had nothing
   to do with it. A first version that claimed every such file raised
   "possible" on all 8, none of them about what a fix changed (the js-yaml
   claim touched the changed import line by coincidence: its fix was for
   js-yaml 5's own API). What breaks is a value or type
   crossing from one copy to the other, and the code shows two places where
   that happens: a TypeScript type-only import of the bumped package, or an
   `instanceof` check against it, in a file that also imports the package
   keeping the other copy. Only those become a claim.
4. **Report shape.** Such a claim has `source: lockfile` (ids `L1`, …),
   status "possible" (whether the types still agree is the compiler's
   call), and lists the bumped package's usages in that file, each with
   the line where the other package is imported. A **peer** range the new
   version is outside holds the bump at "review" (npm 7+ reports it as a
   peer conflict, and the plugin then runs against a version of its host it
   does not declare support for). Every other skew is listed in the report and the
   MCP assessment (`version_skew`) with its lock-file line and where the
   code imports the other package, and changes nothing.
5. **No model, no network.** All of this is deterministic and runs with
   `--no-llm`. Python is out of scope: an environment holds one copy of a
   distribution, and a conflicting range is a resolver error, not a silent
   second copy.

## Consequences

- On the 59 npm bumps of the dev split (index and lock files only, no
  model): 50 have a lock file, skew appears in 10 (9 clean, 1 impact),
  no claim is raised, and one clean bump (nestjs/nest's file-type 20 -> 21,
  where an installed `@nestjs/common` declares `peer file-type ^20.4.1`)
  moves to "review". No recall gain on this split: none of its 11 labelled
  fixes is a skew.
- On the held-out case that prompted it, the claim lands on all four
  source lines the fix changed (`src/api-client.ts:5,131`,
  `pr-checks/api-client.ts:4,7`). That case was read to design the rule,
  so it is a worked example, not a measurement; the test split is not
  re-scored.
- A type that crosses copies without a type-only import (a type imported
  with a plain `import { Api }`, a value annotated in another file) is
  missed, and a type-only import of something both copies define
  identically is flagged. The claim says "possible", and the listing keeps
  the evidence for a reviewer either way.
- Lock files from Bun (`bun.lock`, `bun.lockb`) are not read.
