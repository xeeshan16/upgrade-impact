# ADR 0008: Entry points from the published package.json

Status: accepted (maintenance, 2026-12-05)

## Context

Two kinds of npm break are rarely written in release notes, because to the
maintainer they are packaging, not API:

- **A new or narrower `exports` map.** Once a package declares `exports`,
  Node, webpack 5, Vite, esbuild and Jest 28+ resolve only the subpaths it
  lists. react-ace 15.0.0 added a map that exports `.` and
  `./package.json` and nothing else, so `react-ace/lib/ace`, importable in
  14.0.1 (no `exports` field), stops resolving. Its notes do not say so.
- **A dropped CommonJS build.** A package that goes ES-module only (chalk 5,
  node-fetch 3, file-type 17 and many others) breaks every `require()` of it
  on Node versions that cannot `require()` an ES module (before 20.19 and
  22.12), and on any Node when the module uses top-level await.

Release-note claims cannot find these, and the second reading has nothing
to dismiss. But the facts are public and exact: the npm registry publishes
every version's package.json, and the tool already downloads the full
document to find the source repository.

The roadmap item that led here ("import paths as usages") was motivated by
a held-out miss described in the README as a deep import of
`react-ace/lib/ace` that stopped working. Reading that case again
(apache/superset#42833) shows that was wrong: superset imports only
`react-ace` itself, and the labelled lines are a regression test the bump
commit added for react-ace 15's switch from lodash's `isEqual` to
fast-equals, whose comment mentions `lib/ace.js`. The README is corrected.
The two packaging breaks above are real and common anyway, so the check is
kept, measured for what it does on the dev split (below), and not credited
with the superset case.

## Decision

1. **Every import usage records its module path and how it is loaded**
   (`import`, `type`, `export`, `require`, `dynamic`, or `mock` for test
   runners and resolvers naming the path: `jest.mock`, `vi.importActual`,
   `require.resolve`). A claim from the notes that names a module path
   matches the import lines that load it or a module below it.
2. **The registry's manifests travel with the notes.** `fetch_notes`
   attaches the start and end versions' `type`, `main` and `exports`
   (`ReleaseNotes.manifests`), so the eval caches them with the notes (cache
   version `v3`) and every system reads the same ones.
3. **Two deterministic checks** (`entrypoints.py`), run with or without a
   model:
   - a module path the code loads that the start version exported (no map
     means every file) and the end version does not (no key covers it, or
     the most specific key maps to `null`) is **affected** at every import,
     `require`, `import()`, re-export and mock of it; a TypeScript type-only
     import is **possible** (erased at run time, but type checking breaks
     under `node16` or `bundler` resolution);
   - a module path the start version resolved to CommonJS for `require` and
     the end version resolves only to an ES module makes each `require()`
     of it **possible**, or **affected** when the project declares a Node
     floor that predates `require()` of ES modules.
4. **They report as claims whose `source` is `package.json`**, numbered
   `M1`, `M2`, with no note lines. They go through the same report, JSON,
   Markdown, annotations, MCP and eval paths as cited claims; the model
   review skips them (there is no note line to cite, and nothing to judge:
   the registry is the evidence).

The resolver follows Node's rules closely enough for this purpose: subpath
keys, `*` patterns with the most specific match winning, deprecated
trailing-slash folder keys, condition objects in key order, fallback
arrays, and `null` targets. It does not check that a file exists inside the
tarball: a folder mapping or a package without `exports` makes any path
"exported", so a file deleted from such a package is not found.

## Consequences

- One more class of "no impact" that was never earned can now be
  "affected" with a reason a reviewer can verify in one click (the two
  published package.json files), at no model cost, including in the
  no-model path.
- Measured on the dev split (59 npm bumps, 11 impact and 48 clean, index
  and registry only): the end version changed its entry points in 10 bumps,
  and in 4 of those the code had a deep import or a `require()` the check
  had to judge. It raised nothing in all 4, and none of the 11 labelled
  fixes is about entry points, so it **found nothing and flagged nothing**
  there: no false alarm, and no recall gain measurable on this split.
  Whether it catches real breaks has to come from new cases; it is not
  credited with any.
- Python is not covered: PyPI does not publish a module list without
  downloading the wheel. Claims that name a module path (decision 1) still
  match Python imports.
- The packument for a large package can be several megabytes. It was
  already fetched; only the three fields per version are kept.
