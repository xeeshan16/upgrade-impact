# ADR 0006: Following migration guides linked from the notes

Status: accepted (maintenance, 2026-12-03)

## Context

ADR 0004's quiet-major check holds a major bump at "review" when its notes list
no breaking change and gave no verified claim. The first model run after that
check landed (qwen2.5:7b, 6 impact + 6 clean dev cases,
[run 46890484334](https://github.com/xeeshan16/upgrade-impact/actions/runs/46890484334))
still called one impact case "no impact": mdn/yari's webpack-dev-server
4.15.1 -> 5.0.2 bump. Its 5.0.0 notes are one line:

> [Migration Guide and Changes](https://github.com/webpack/webpack-dev-server/blob/main/migration-v5.md).

The model cited that line for a claim that named no API ("Version 5.0.0 was
released with potential breaking changes"). The review step read the one call
into the package against it and, with nothing concrete to check, cleared it.
A verified claim lifts the quiet-major check (ADR 0004), so the answer was
"no impact". The guide the line links to lists, among others, `https` ->
`server` and `cacert` -> `ca`: yari's fix changed `getHttpsConfig.js` and
`webpackDevServer.config.js`.

The notes were not silent. They pointed somewhere the tool did not look.

## Decision

Follow the link (`src/upgrade_impact/guides.py`), within limits:

1. **What counts as a guide.** A link on a note line whose text says
   migration, migrating, upgrade guide, upgrading or porting guide, or whose
   file or directory name does (`MIGRATION.md`, `migration-v5.md`,
   `UPGRADING.md`, `docs/migration/v5.md`). Issue, pull, commit, compare and
   release links are never guides, nor are source files or archives.
   `migrations` (database migrations) is not a guide name.
2. **Major bumps only.** Minor and patch notes rarely link a guide, and a
   guide that covers every version would add lines that do not apply.
3. **Only the package's own repository is fetched**, through
   `raw.githubusercontent.com`: `blob` links into that repository, or links
   relative to its root. Docs sites and other repositories are recorded, not
   fetched. The tool does not send requests to hosts that untrusted notes
   name.
4. **One hop, two guides, 300 lines each.** Links inside a guide are not
   followed. Fenced code examples are left out: the prose around them names
   the options, and code costs tokens on a CPU model. A guide with version
   headings is cut to the bump's range like a changelog.
5. **A guide becomes notes.** It is a `migration-guide` section placed after
   the section that linked it, carrying that section's version. Its lines
   are numbered, fenced as untrusted, checked for injection, and citable by
   claims exactly like release notes. Nothing downstream changes.
6. **An unread guide holds "review".** A guide that was linked but not read
   (another host, a fetch error, an empty file, the limit) is listed in the
   report (`unread_guides`, text, Markdown and MCP) and is a review cause
   (`guide`). Like the other checks in ADR 0004 it is one-sided: it can turn
   "no impact" into "review", never the reverse, and never touches
   "affected". Unlike the quiet-major check, a verified claim does not lift
   it: the list of breaking changes exists and the tool has not seen it.

The eval's notes cache is versioned (`NOTES_CACHE_VERSION`), and the CI and
baselines caches are keyed by it, so notes collected before this change are
not reused.

## Consequences

- On webpack-dev-server 4 -> 5, with the notes taken from its CHANGELOG, they
  go from 6 lines to 48, and 9 of the new lines read like breaking changes (`listen` and `close` removed,
  `https`/`http2` -> `server`, `cacert` -> `ca`, `magicHtml` removed). Those
  lines are either claimed and matched, or they hold "review" as unclaimed.
- More note lines mean more extraction calls on majors that link a guide.
- Rejected: following any link the notes contain. Notes are untrusted input,
  and fetching arbitrary hosts turns them into a request generator.
- Rejected: following docs-site guides through a fetcher. Many guides live on
  docs sites (webpack.js.org, docs.pydantic.dev). Reading those needs an
  HTML-to-text step and an allowlist of the package's own documentation host
  from its registry metadata; until then they are listed and hold "review".
- Not addressed: a no-API claim cleared by review can still lift the
  quiet-major check when the notes link no guide. The guide is the evidence
  in this case; a vaguer claim is a separate problem (ROADMAP).
