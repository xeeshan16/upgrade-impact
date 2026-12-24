from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from upgrade_impact import cli
from upgrade_impact.comment import (
    MARKER,
    MAX_BODY_CHARS,
    ZWSP,
    When,
    comment_body,
    find_comment,
    neutralise,
    run_url,
    truncate,
    upsert_comment,
)
from upgrade_impact.models import (
    Bump,
    BumpReport,
    Claim,
    ClaimKind,
    ClaimResult,
    ClaimStatus,
    Ecosystem,
    Evidence,
    Match,
    MatchStrength,
    NoteLine,
    Report,
    Usage,
    UsageKind,
)
from upgrade_impact.sources.github import GitHubClient, GitHubError, PullRef

REF = PullRef("acme", "app", 7)
API = "https://api.github.com"


def _report(status: ClaimStatus = ClaimStatus.AFFECTED, *, uncovered: int = 1) -> Report:
    claim = Claim(
        id="C1",
        kind=ClaimKind.REMOVED,
        summary="`AsyncClient(app=)` removed (thanks @tomchristie, #3000)",
        symbols=["httpx.AsyncClient"],
        evidence=[
            Evidence(
                line=2,
                quote="Removed `app=`, see https://github.com/encode/httpx/pull/3000",
                verified=True,
            )
        ],
        verified=True,
    )
    matches = [
        Match(
            usage=Usage(
                path="tests/conftest.py",
                line=271,
                column=4,
                symbol="httpx.AsyncClient",
                kind=UsageKind.CALL,
                keywords=["app"],
                snippet="AsyncClient(app=app)",
            ),
            strength=MatchStrength.DIRECT,
            reason="passes app= to @pytest.fixture-built client",
        )
    ]
    notes = [
        NoteLine(n=10 + i, version="0.28.0", text=f"Drop Python 3.8 (encode/httpx#{3100 + i}) @bob")
        for i in range(uncovered)
    ]
    return Report(
        source="https://github.com/acme/app/pull/7",
        repository_root="/r",
        bumps=[
            BumpReport(
                bump=Bump(
                    ecosystem=Ecosystem.PYPI,
                    package="httpx",
                    from_version="0.27.2",
                    to_version="0.28.0",
                    source="t",
                ),
                notes_lines=40,
                results=[
                    ClaimResult(
                        claim=claim,
                        status=status,
                        matches=matches if status is not ClaimStatus.NOT_FOUND else [],
                    )
                ],
                uncovered=notes,
            )
        ],
    )


# --- neutralising untrusted text -------------------------------------------------------


def test_mentions_and_references_are_neutralised_outside_code() -> None:
    text = (
        "thanks @tomchristie and @encode/maintainers, fixes #12, encode/httpx#3000, GH-9, "
        "see https://github.com/encode/httpx/pull/3000 and "
        "https://www.github.com/encode/httpx/issues/1#x"
    )
    out = neutralise(text)
    assert f"@{ZWSP}tomchristie" in out
    assert f"@{ZWSP}encode/maintainers" in out
    assert f"#{ZWSP}12" in out
    assert f"encode/httpx#{ZWSP}3000" in out
    assert f"GH-{ZWSP}9" in out
    assert "https://redirect.github.com/encode/httpx/pull/3000" in out
    assert "https://redirect.github.com/encode/httpx/issues/1#x" in out
    assert "github.com/encode/httpx/pull" not in out.replace("redirect.github.com", "")


def test_code_spans_emails_entities_and_other_links_are_left_alone() -> None:
    text = (
        "`@pytest.fixture` and ```\n@app.get('/x')  # 5\n``` mail a@b.io &#39; "
        "https://github.com/encode/httpx/blob/master/CHANGELOG.md ### heading"
    )
    assert neutralise(text) == text


def test_an_escaped_backtick_does_not_shield_a_mention() -> None:
    assert f"@{ZWSP}bob" in neutralise(r"\`@bob\`")


def test_a_marker_inside_the_report_is_dropped() -> None:
    assert MARKER not in neutralise(f"note {MARKER} text")


# --- the body --------------------------------------------------------------------------


def test_body_starts_with_the_marker_and_links_the_run() -> None:
    body = comment_body(_report(), link="https://github.com/acme/app/actions/runs/5")
    assert body.startswith(MARKER + "\n")
    assert body.count(MARKER) == 1
    assert "[workflow run](https://github.com/acme/app/actions/runs/5)" in body
    assert "`tests/conftest.py:271`" in body
    # The code span survives untouched; the note and the reason are neutralised.
    assert f"@{ZWSP}tomchristie" in body
    assert f"@{ZWSP}bob" in body
    assert f"@{ZWSP}pytest.fixture-built" in body
    assert "https://redirect.github.com/encode/httpx/pull/3000" in body
    assert f"encode/httpx#{ZWSP}3100" in body


def test_a_huge_report_is_cut_to_fit() -> None:
    report = _report()
    first = report.bumps[0].results[0]
    report.bumps[0].results = [
        first.model_copy(
            update={"claim": first.claim.model_copy(update={"id": f"C{i}", "summary": "y" * 500})}
        )
        for i in range(300)
    ]
    body = comment_body(report)
    assert len(body) <= MAX_BODY_CHARS
    assert "cut to fit GitHub's comment limit" in body
    assert body.rstrip().endswith("this comment is updated on every run</sub>")


def test_a_cut_inside_a_collapsed_section_closes_it() -> None:
    text = "intro\n<details><summary>s</summary>\n\n" + "- line\n" * 100
    cut = truncate(text, 200)
    assert cut.count("<details>") == cut.count("</details>") == 1
    assert "cut to fit" in cut


def test_run_url() -> None:
    env = {
        "GITHUB_SERVER_URL": "https://github.com/",
        "GITHUB_REPOSITORY": "acme/app",
        "GITHUB_RUN_ID": "42",
    }
    assert run_url(env) == "https://github.com/acme/app/actions/runs/42"
    assert run_url({"GITHUB_RUN_ID": "42"}) is None


# --- finding and updating the comment --------------------------------------------------


def _comment(cid: int, body: str, login: str, kind: str = "Bot") -> dict[str, Any]:
    return {
        "id": cid,
        "body": body,
        "user": {"login": login, "type": kind},
        "html_url": f"https://github.com/acme/app/pull/7#issuecomment-{cid}",
    }


def test_only_our_own_marked_comment_is_found() -> None:
    planted = _comment(1, f"{MARKER}\nplanted", "mallory", "User")
    quoted = _comment(2, f"> {MARKER}", "github-actions[bot]")
    ours = _comment(3, f"{MARKER}\nreport", "github-actions[bot]")
    later = _comment(4, f"{MARKER}\nreport", "github-actions[bot]")
    comments = [planted, quoted, ours, later]
    assert find_comment(comments, None) is ours
    assert find_comment(comments, "mallory") is planted
    assert find_comment(comments, "someone-else") is None


class FakeGitHub:
    """Issue comments of one PR, served over httpx.MockTransport."""

    def __init__(
        self,
        comments: list[dict[str, Any]] | None = None,
        *,
        login: str | None = None,
        write_status: int | None = None,
        lose_first_post: bool = False,
    ) -> None:
        self.comments = list(comments or [])
        self.login = login
        self.write_status = write_status
        self.lose_first_post = lose_first_post
        self.posts = 0
        self.patches = 0
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/user":
            if self.login is None:
                return httpx.Response(403, json={"message": "Resource not accessible"})
            return httpx.Response(200, json={"login": self.login})
        if request.method == "GET" and path == "/repos/acme/app/issues/7/comments":
            page = int(request.url.params["page"])
            return httpx.Response(200, json=self.comments[(page - 1) * 100 : page * 100])
        if self.write_status is not None:
            return httpx.Response(self.write_status, json={"message": "nope"})
        if request.method == "POST" and path == "/repos/acme/app/issues/7/comments":
            self.posts += 1
            body = json.loads(request.content)["body"]
            created = _comment(100 + self.posts, body, self.login or "github-actions[bot]")
            self.comments.append(created)
            if self.lose_first_post and self.posts == 1:
                return httpx.Response(502, text="bad gateway")
            return httpx.Response(201, json=created)
        if request.method == "PATCH" and path.startswith("/repos/acme/app/issues/comments/"):
            self.patches += 1
            cid = int(path.rsplit("/", 1)[1])
            for c in self.comments:
                if c["id"] == cid:
                    c["body"] = json.loads(request.content)["body"]
                    return httpx.Response(200, json=c)
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(404, json={"message": f"unexpected {request.method} {path}"})


def _client(fake: FakeGitHub) -> GitHubClient:
    return GitHubClient(transport=httpx.MockTransport(fake), token="t", sleep=lambda _: None)


def test_first_run_creates_and_a_rerun_edits_the_same_comment() -> None:
    fake = FakeGitHub([_comment(1, "LGTM", "maintainer", "User")])
    github = _client(fake)
    first = upsert_comment(github, REF, f"{MARKER}\nv1", verdict="affected")
    assert first.action == "created"
    assert first.url == "https://github.com/acme/app/pull/7#issuecomment-101"
    second = upsert_comment(github, REF, f"{MARKER}\nv2", verdict="affected")
    assert second.action == "updated"
    third = upsert_comment(github, REF, f"{MARKER}\nv2", verdict="affected")
    assert third.action == "unchanged"
    assert (fake.posts, fake.patches) == (1, 1)
    assert [c["body"] for c in fake.comments] == ["LGTM", f"{MARKER}\nv2"]
    assert all(r.headers["Authorization"] == "Bearer t" for r in fake.requests)


def test_a_known_login_edits_only_its_own_comment() -> None:
    other_bot = _comment(1, f"{MARKER}\nfrom another app", "renovate[bot]")
    fake = FakeGitHub([other_bot], login="ci-user")
    result = upsert_comment(_client(fake), REF, f"{MARKER}\nmine", verdict="review")
    assert result.action == "created"
    assert other_bot["body"] == f"{MARKER}\nfrom another app"


def test_impact_mode_skips_a_clean_bump_but_keeps_an_old_comment_current() -> None:
    fake = FakeGitHub()
    skipped = upsert_comment(
        _client(fake), REF, f"{MARKER}\nclean", verdict="no-impact", when=When.IMPACT
    )
    assert skipped.action == "skipped"
    assert fake.posts == 0
    fake.comments.append(_comment(9, f"{MARKER}\naffected before", "github-actions[bot]"))
    kept = upsert_comment(
        _client(fake), REF, f"{MARKER}\nclean now", verdict="no-impact", when=When.IMPACT
    )
    assert kept.action == "updated"
    assert fake.comments[0]["body"] == f"{MARKER}\nclean now"


def test_a_lost_reply_to_the_post_does_not_leave_two_comments() -> None:
    fake = FakeGitHub(lose_first_post=True)
    result = upsert_comment(_client(fake), REF, f"{MARKER}\nbody", verdict="affected")
    assert result.action == "unchanged"
    assert fake.posts == 1
    assert len(fake.comments) == 1


def test_a_read_only_token_explains_which_permission_is_missing() -> None:
    fake = FakeGitHub(write_status=403)
    with pytest.raises(GitHubError) as caught:
        upsert_comment(_client(fake), REF, f"{MARKER}\nbody", verdict="affected")
    assert caught.value.status == 403
    assert "pull-requests: write" in str(caught.value)
    assert fake.posts == 0


# --- the CLI ---------------------------------------------------------------------------


def _write_report(tmp_path: Path, report: Report) -> Path:
    path = tmp_path / "report.json"
    path.write_text(report.model_dump_json(), encoding="utf-8")
    return path


def test_cli_dry_run_prints_the_body_without_a_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    path = _write_report(tmp_path, _report())
    code = cli.main(
        ["comment", "https://github.com/acme/app/pull/7", "--report", str(path), "--dry-run"]
    )
    assert code == cli.EXIT_OK
    out = capsys.readouterr().out
    assert out.startswith(MARKER)
    assert "AFFECTED" in out


def test_cli_posts_and_prints_the_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeGitHub()
    real = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(fake)
        return real(**kwargs)

    monkeypatch.setattr("upgrade_impact.sources.github.httpx.Client", client)
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    path = _write_report(tmp_path, _report())
    url = "https://github.com/acme/app/pull/7"
    assert cli.main(["comment", url, "--report", str(path)]) == cli.EXIT_OK
    captured = capsys.readouterr()
    assert captured.out.strip() == "https://github.com/acme/app/pull/7#issuecomment-101"
    assert "comment created" in captured.err
    assert cli.main(["comment", url, "--report", str(path)]) == cli.EXIT_OK
    assert "comment unchanged" in capsys.readouterr().err
    assert fake.posts == 1


def test_cli_usage_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    path = _write_report(tmp_path, _report())
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    pr = "https://github.com/acme/app/pull/7"
    assert cli.main(["comment", "https://github.com/acme/app", "--report", str(path)]) == 2
    assert cli.main(["comment", pr, "--report", str(tmp_path / "missing.json")]) == 2
    assert cli.main(["comment", pr, "--report", str(bad)]) == 2
    assert cli.main(["comment", pr, "--report", str(path)]) == 2
    err = capsys.readouterr().err
    assert "not a GitHub pull request URL" in err
    assert "does not exist" in err
    assert "not an upgrade-impact JSON report" in err
    assert "needs a token" in err


def test_an_edit_is_retried_after_a_server_error() -> None:
    fake = FakeGitHub([_comment(5, f"{MARKER}\nold", "github-actions[bot]")])
    failures = iter([502])

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH" and (status := next(failures, None)):
            return httpx.Response(status, text="bad gateway")
        return fake(request)

    github = GitHubClient(transport=httpx.MockTransport(flaky), token="t", sleep=lambda _: None)
    assert upsert_comment(github, REF, f"{MARKER}\nnew", verdict="affected").action == "updated"
    assert fake.comments[0]["body"] == f"{MARKER}\nnew"


def test_no_token_means_no_identity_lookup() -> None:
    fake = FakeGitHub(login="someone")
    github = GitHubClient(transport=httpx.MockTransport(fake), sleep=lambda _: None)
    assert github.authenticated_login() is None
    assert fake.requests == []
