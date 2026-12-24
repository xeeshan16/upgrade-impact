# ADR 0014: One PR comment, edited in place, that notifies no one

Status: accepted (maintenance, 2026-12-24)

## Context

The Action wrote the report to the job summary and annotations. Reviewers of
Dependabot and Renovate PRs read the conversation tab, not the checks tab, so
the roadmap asked for an opt-in PR comment, updated on re-runs.

A comment is not a job summary. The report quotes release notes and code,
which the project does not control, and GitHub acts on comment text:

- `@name` notifies a user or team. Code lines quote package names such as
  `@octokit/plugin-rest-endpoint-methods` and decorators such as
  `@pytest.fixture`; release notes thank contributors by handle.
- `#123`, `owner/repo#123` and links to an issue, pull request or discussion
  add a "mentioned this" event to that issue. Release notes are full of
  them, so every downstream repository running the action on a bump of a
  popular package would add one more cross-reference to the upstream
  project's PRs.

A re-run must also find its own comment again, without editing a comment a
person wrote, and a failed write must not leave two comments.

## Decision

- `upgrade-impact comment <PR URL> --report report.json` posts the Markdown
  report, and the action's `comment` input (`false`, `true`, `on-impact`)
  runs it after the check. `on-impact` posts nothing for a clean bump but
  still updates a comment an earlier run left, so it never goes stale.
- Before posting, text outside code spans and fenced blocks is neutralised:
  a zero-width space after `@` and after `#` / `GH-` when a number follows,
  and links to GitHub issues, pull requests and discussions go through
  `redirect.github.com`, the host Dependabot uses in its own PR bodies for
  the same reason. Code spans are left alone because GitHub links nothing
  inside them; a backslash-escaped backtick opens no span, here or there.
- The body starts with a marker (`<!-- upgrade-impact:report -->`). A
  comment is ours only if it starts with the marker and its author is the
  token's own account (`GET /user`); the Actions token cannot read `/user`,
  so then the author has to be a bot. The oldest such comment is edited.
- PATCH is retried like a GET. POST is never retried blindly: after a
  server error or a lost reply the comments are listed again, and an
  existing marked comment is edited instead of posting a second one.
- Bodies are cut below GitHub's 65,536-character limit at a line boundary,
  closing any `<details>` the cut left open, with a note that the job
  summary has the full report.
- A refused write (read-only token: Dependabot without raised
  `permissions`, a fork's PR) is a warning in the action; the step keeps
  the check's exit code. The error names the missing `pull-requests: write`.

## Consequences

- The default stays off, so existing workflows keep a read-only token.
- Neutralised text copies with invisible characters in it (a handle pasted
  from the comment carries a zero-width space). Code spans are untouched,
  so paths and symbols copy cleanly.
- One comment per PR: two jobs that run the action on the same PR edit the
  same comment, and the last one wins.
- CI renders the comment for the real fastapi-pagination Dependabot PR on
  every push (dry run; nothing is posted to a repository this project does
  not own) and fails if anything in it would still notify or cross-reference.
