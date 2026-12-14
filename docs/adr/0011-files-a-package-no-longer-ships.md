# ADR 0011: Files a package no longer ships

Status: accepted (maintenance, 2026-12-14)

## Context

ADR 0008 compares the `exports` maps of the bump's two versions. When the
end version has no `exports` field, or allows a deep import through a `*`
pattern or a folder key, the map says the path is importable, and the
check stops there. It never asks whether the file is still in the package.
That is the roadmap item "files removed from packages without an `exports`
map", and the most common way a deep import breaks:

- antd 5.0.0 has no `exports` field and no longer ships `dist/antd.css`
  (it ships `dist/reset.css`). Every `import "antd/dist/antd.css"`, the line
  antd 4's own setup guide told people to write, fails the build with
  "Module not found". The 5.0.0 tarball also has no `lib/` folder at all,
  which 5.0.1 put back.
- The release notes rarely say so: removing a build output is packaging to
  the maintainer, and the model has nothing to extract.

The facts are public and exact. Every published version has an immutable
tarball on the registry, and `dist.tarball` in the packument the tool
already downloads says where.

## Decision

1. **Download only when the files are the only evidence.** After indexing,
   `needs_file_lists` returns the deep imports (not the package's main
   entry) that both versions' `exports` allow. If there are none, nothing is
   downloaded: most bumps import only the main entry.
2. **List, never extract.** `RegistryClient.tarball_files` streams the
   tarball with a 50 MB cap (checked against `content-length` and while
   reading), lists regular files relative to the package folder, and skips
   absolute names, `..` and members outside that folder. Listings are cached
   on disk by URL for good (published versions are immutable), so the eval
   and repeated runs download each tarball once. Without `dist.tarball` the
   registry's usual URL is used.
3. **Resolve generously, report only what nothing finds.** A deep import
   counts as shipped if the path itself, the path plus any extension Node,
   webpack, Vite, esbuild or TypeScript try (`.js`, `.mjs`, `.cjs`, `.jsx`,
   `.ts`, `.tsx`, `.d.ts`, …, `.json`, `.node`), a folder `package.json` or
   a folder `index` file is in the listing. Bundler queries (`?inline`) are
   dropped. With an `exports` map, the map's targets for the path are
   resolved the same way.
4. **Both sides must be checked.** A path is reported only when the start
   version ships it and the end version does not. A path the start version
   does not ship either (a path alias, a file a plugin generates, a Sass
   partial) is not the bump's doing and is never reported.
5. **Report like the other registry checks**: a `removed` claim with source
   `tarball`, numbered after the `package.json` ones (`M1`, `M2`, …),
   **affected** at every import, `require`, `import()`, re-export and mock of
   the path, **possible** for a TypeScript type-only import. No model call,
   no note line; it runs with and without a model. When the tarballs cannot
   be listed (network, size cap), the bump gets a warning naming how many
   deep imports were not checked, and nothing else changes.

Writing it turned up a bug in the ADR 0008 resolver: a deprecated folder
mapping (`"./scss/": "./scss/"`, as react-toastify publishes) resolved
`./scss/main.scss` to the folder itself rather than to `scss/main.scss`. The
target now gets the rest of the path appended, as in Node.

## Consequences

- A deep import of a file the new version dropped is "affected" with a
  reason anyone can check by listing the two tarballs, at no model cost. On
  antd 4.24.16 -> 5.0.0 against adrianhajdin/project_cryptoverse it reports
  the one line, `src/index.js:10`, with no release notes at all.
- On the dev split (59 npm bumps; `scripts/entrypoint_scan.py`, registry and
  index only), 9 bumps have deep imports that both maps allow, 11 paths in
  all (one more bump, dotenv `16` -> 17.0.0, names no exact start version
  and has no manifests). The tarballs were listed for all 9 and every path
  resolves in both versions, so the check found nothing and flagged nothing
  there. Before the folder-mapping fix, 1 of the 11 paths
  (`react-toastify/scss/main.scss`) did not resolve in the start version
  and so could never have been checked. No labelled fix in the dataset is a removed file, so it is
  credited with no recall gain; it is measured on new cases or not at all.
- Cost: the 9 bumps download 18 tarballs once (cached afterwards). A bump
  without deep imports downloads nothing.
- Not covered: `typesVersions` and `browser` field redirects (a path they
  redirect is resolved as written, so the start version may not "ship" it
  and nothing is reported), Sass partial resolution (`@import "pkg/x"` in
  `.scss` files is not indexed), and Python (a wheel would have to be
  downloaded; claims that name a module path still match Python imports).
