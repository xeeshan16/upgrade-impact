# ADR 0010: Read the deprecation notice behind a removal

Status: accepted (maintenance, 2026-12-10)

## Context

Release notes often remove something by referring back to its deprecation
and naming nothing else. httpx 0.28.0 says "The deprecated `app` argument has
now been removed." Many httpx APIs take an `app` argument: `Client(app=...)`
lost it, `ASGITransport(app=...)` is the replacement and keeps it. The notes
of the bump cannot tell them apart, so every call passing `app=` was a
"possible" match. The README's second demo, cereja-project/govbr_auth#53
(httpx 0.27 to 0.28.1, merged with manifest changes only), had 36 of them,
all `ASGITransport(app=...)`. Since day 2 a parameter-only "affected" verdict
needs the notes to name the API the line calls (ADR 0002), which stopped the
model from promoting them, but nothing could clear them: the model had no
line to cite for "this is the replacement".

That line exists. httpx 0.27.0, a version the bump does not cover, says:
"The `app=...` shortcut has been deprecated. Use the explicit style of
`transport=httpx.WSGITransport()` or `transport=httpx.ASGITransport()`
instead." The same pattern runs through httpx's history (0.15.0 removes
`max_keepalive`, which 0.14.0 deprecated as `httpx.Limits(max_keepalive=...)`)
and through most libraries that deprecate before they remove.

## Decision

1. **Trigger.** Only a note line in the bump's range that says what it
   removes was deprecated ("deprecated" and "removed", "dropped", "no longer
   available" on one line) starts a lookup, and only names written as code
   (in backticks) are looked for: the keyword of `app=...`, the last
   component of `Headers.getlist()`. Names on the replacement side of the
   line and the package itself are left out. Bumps without such a line make
   no extra request.
2. **Where.** The notes of the 30 releases up to and including the bump's
   starting version, from the same sources as the bump's own notes (GitHub
   releases, then the CHANGELOG). Kept: lines that say "deprecat…" and name
   one of the removed names in a code span, newest first, at most 3 per name
   and 12 in all. Lines the injection guard flags are never kept.
3. **Separate from the notes.** The lines go into `ReleaseNotes.history`,
   numbered after the bump's own lines. They are never shown to extraction,
   never become claims, never count as unclaimed breaking lines, and the
   extraction's quote check cannot land on them. The code already runs on
   those versions; they are context, not changes.
4. **Deterministic use, for parameter-only claims.** A notice is split into
   what is deprecated (before "use", "in favour of", "replaced by"; after
   "instead of") and what replaces it. APIs are names in code spans that are
   calls, dotted paths or capitalised; keywords (`transport=`) are not.
   - A call to an API the notice names as the **replacement**, and not also
     as the deprecated subject, is cleared, with the notice as the reason.
     `Limits(max_keepalive=)` deprecated "in favour of
     `Limits(max_keepalive_connections=)`" names `Limits` on both sides, so
     it is never a replacement.
   - A call to an API the notice names as the **deprecated subject** that
     visibly passes the removed parameter becomes a direct match. One that
     only forwards `**kwargs` stays "possible".
   - Claims that name a symbol are left as matched; the notice is attached
     to them as context only.
5. **Model use.** The review step shows the linked notice after the claim's
   note lines, marked "earlier release", with one sentence saying a call to
   the replacement it names is not affected. Its verdicts may cite those
   lines, and the "API named in the notes" check reads them. Prompts for
   claims without history are byte-for-byte unchanged, so cached replies stay
   valid.
6. **Output.** Each claim result carries `history` (JSON); text and Markdown
   show the notice under the claim and the reason for a deterministic clear;
   the MCP `get_release_notes` tool lists them as `earlier_deprecations`.
   The eval's notes cache moves to `v4`.

## Consequences

- On govbr_auth's code at `8891135` (fake provider for extraction, so the claim is the
  keyword heuristic's, not a model's), the `app` claim's 41 `ASGITransport`
  candidates are all cleared without a model call; the true positive in the
  other demo, `AsyncClient(app=app)` in fastapi-pagination, stays "possible".
- It reads one more set of release notes (an API call for the releases, a
  raw CHANGELOG fetch) for bumps whose notes refer back to a deprecation.
- The subject/replacement split is lexical. A notice that names the
  replacement without "use", "in favour of", "replaced by" or "instead"
  clears nothing (the model still sees it). A notice that puts an unrelated
  API on the replacement side of the sentence could clear a call to it; the
  clear is shown with its reason and the notice line, and only "possible"
  matches of parameter-only claims are ever cleared this way.
- A notice older than 30 releases, or kept only in a docs site, is not found.
