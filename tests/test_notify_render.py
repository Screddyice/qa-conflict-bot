"""Notify message templates."""

from __future__ import annotations

from pr_conflict_bot.notify.render import PRRef, email_ready, slack_ready

_PR = PRRef(
    repo_full_name="acme/widgets",
    number=182,
    title="Add lead scoring",
    author_login="bob1",
    author_name="Bob",
    url="https://github.com/acme/widgets/pull/182",
)


def test_slack_ready_has_repo_author_and_link() -> None:
    s = slack_ready(_PR)
    assert "widgets #182" in s
    assert "Bob" in s and "@bob1" in s
    assert _PR.url in s


def test_email_ready_subject_and_plaintext_body() -> None:
    subject, body = email_ready(_PR)
    assert subject == "[PR review] widgets #182: Add lead scoring — by Bob"
    assert _PR.url in body
    assert "—" not in body  # no em dash in the body (house style)
    assert "*" not in body  # no markdown
    assert "Bob opened a pull request" in body
