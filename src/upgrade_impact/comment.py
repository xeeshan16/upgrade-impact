"""The report as one pull request comment, edited in place on every re-run.

The comment carries text the project does not control: release-note lines and
code lines. In a job summary that text is inert; in a comment GitHub acts on
it. ``@name`` notifies that user or team (a code line such as
``import { Api } from "@octokit/..."`` would ping the octokit organisation),
and ``#123``, ``owner/repo#123`` or a link to another repository's issue
adds a "mentioned this" event to that issue, which on a popular upstream
project means one more cross-reference for every downstream repository that
runs this. So before posting, outside code spans, mentions and issue
references get a zero-width space after ``@`` / ``#`` and links to GitHub
issues, pull requests and discussions go through ``redirect.github.com``,
which is what Dependabot does in its own PR bodies.

The comment is found again by a marker on its first line, and only among
comments the token's own account wrote (or, when GitHub will not say who the
token is, comments by a bot), so a person who pastes the marker into their
own comment does not get it overwritten.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from upgrade_impact import __version__
from upgrade_impact.models import Report
from upgrade_impact.render import render_markdown
from upgrade_impact.sources.github import RETRYABLE, GitHubClient, GitHubError, PullRef

MARKER = "<!-- upgrade-impact:report -->"
# GitHub rejects comment bodies over 65,536 characters.
MAX_BODY_CHARS = 65_000
ZWSP = "\u200b"
IMPACT_VERDICTS = frozenset({"affected", "review", "unknown"})

# A backslash-escaped backtick opens no code span on GitHub, so it opens none here.
_CODE = re.compile(r"((?<!\\)```.*?```|(?<!\\)`[^`\n]+`)", re.DOTALL)
_MENTION = re.compile(r"(?<![\w@])@(?=[A-Za-z0-9])")
_REFERENCE = re.compile(r"(?<!&)#(?=\d)")
_GH_REFERENCE = re.compile(r"\bGH-(?=\d)", re.IGNORECASE)
_ISSUE_URL = re.compile(
    r"https?://(?:www\.)?github\.com/(?=[\w.-]+/[\w.-]+/(?:issues|pull|discussions)/\d)"
)


class When(StrEnum):
    ALWAYS = "always"
    IMPACT = "impact"  # post only for affected, review or unknown; keep an existing one current


@dataclass(frozen=True, slots=True)
class CommentResult:
    action: str  # created, updated, unchanged or skipped
    url: str | None = None


def neutralise(markdown: str) -> str:
    """Stop untrusted text from notifying people or cross-referencing issues.

    Code spans and fenced blocks are left alone: GitHub links nothing inside them.
    """
    parts = _CODE.split(markdown)
    for i in range(0, len(parts), 2):
        text = parts[i].replace(MARKER, "")
        text = _MENTION.sub("@" + ZWSP, text)
        text = _REFERENCE.sub("#" + ZWSP, text)
        text = _GH_REFERENCE.sub(lambda m: m.group(0) + ZWSP, text)
        parts[i] = _ISSUE_URL.sub("https://redirect.github.com/", text)
    return "".join(parts)


def run_url(env: Mapping[str, str]) -> str | None:
    """The Actions run this comment came from, when running in one."""
    server, repo, run = (
        env.get("GITHUB_SERVER_URL"),
        env.get("GITHUB_REPOSITORY"),
        env.get("GITHUB_RUN_ID"),
    )
    if not (server and repo and run):
        return None
    return f"{server.rstrip('/')}/{repo}/actions/runs/{run}"


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit)
    kept = text[: cut if cut > 0 else limit]
    # A cut inside a collapsed section would swallow the rest of the comment.
    unclosed = kept.count("<details>") - kept.count("</details>")
    closing = "\n</details>" * max(0, unclosed)
    return (
        f"{kept}{closing}\n\n_The report was cut to fit GitHub's comment limit; the job "
        "summary and the JSON report have all of it._\n"
    )


def comment_body(report: Report, *, link: str | None = None) -> str:
    footer = f"<sub>upgrade-impact {__version__}"
    if link:
        footer += f" · [workflow run]({link})"
    footer += " · this comment is updated on every run</sub>"
    budget = MAX_BODY_CHARS - len(MARKER) - len(footer) - 400
    text = truncate(neutralise(render_markdown(report)), budget)
    return f"{MARKER}\n{text.rstrip()}\n\n{footer}\n"


def _ours(comment: Mapping[str, Any], login: str | None) -> bool:
    body = comment.get("body")
    if not isinstance(body, str) or not body.startswith(MARKER):
        return False
    user = comment.get("user")
    if not isinstance(user, dict):
        return False
    if login is not None:
        return user.get("login") == login
    return user.get("type") == "Bot"


def find_comment(comments: list[dict[str, Any]], login: str | None) -> dict[str, Any] | None:
    """The oldest comment this tool left, so re-runs keep editing the same one."""
    return next((c for c in comments if _ours(c, login)), None)


def upsert_comment(
    github: GitHubClient, ref: PullRef, body: str, *, verdict: str, when: When = When.ALWAYS
) -> CommentResult:
    login = github.authenticated_login()
    existing = find_comment(github.issue_comments(ref), login)
    if existing is None and when is When.IMPACT and verdict not in IMPACT_VERDICTS:
        return CommentResult("skipped")
    if existing is not None:
        return _update(github, ref, existing, body)
    try:
        created = github.create_issue_comment(ref, body)
    except GitHubError as exc:
        if exc.status is not None and exc.status not in RETRYABLE:
            raise
        # The reply was lost or GitHub failed: the comment may exist anyway.
        # Look before posting again, so a retry never leaves two.
        existing = find_comment(github.issue_comments(ref), login)
        if existing is not None:
            return _update(github, ref, existing, body)
        created = github.create_issue_comment(ref, body)
    return CommentResult("created", _url(created))


def _update(
    github: GitHubClient, ref: PullRef, existing: dict[str, Any], body: str
) -> CommentResult:
    if existing.get("body") == body:
        return CommentResult("unchanged", _url(existing))
    comment_id = existing.get("id")
    if not isinstance(comment_id, int):
        raise GitHubError("existing comment has no id")
    return CommentResult("updated", _url(github.update_issue_comment(ref, comment_id, body)))


def _url(comment: Mapping[str, Any]) -> str | None:
    url = comment.get("html_url")
    return url if isinstance(url, str) else None
