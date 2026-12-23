"""Slack handoff template: clear reason, findings, and next step."""

from __future__ import annotations

from pr_conflict_bot.automerge.render import AutomergePR, review_request
from pr_conflict_bot.qa.report import Finding

_PR = AutomergePR(
    repo_full_name="acme/widgets",
    number=42,
    title="Add lead scoring",
    author_name="Alice",
    url="https://github.com/acme/widgets/pull/42",
)

_MARKDOWN = ("**", "##", "- [", "* ", "`")


def _assert_house_style(text: str) -> None:
    assert "—" not in text  # em dash
    for tok in _MARKDOWN:
        assert tok not in text, f"markdown token {tok!r} leaked into notification"


def test_review_request_carries_reason_and_findings() -> None:
    findings = [Finding("high", "Null deref", "crashes when list is empty")]
    slack = review_request(_PR, "the verify gate is failing", findings)
    assert "the verify gate is failing" in slack
    assert "Null deref" in slack
    assert "PR Conflict Bot" in slack
    assert "Please review" in slack
    _assert_house_style(slack)


def test_review_request_without_findings_is_clean() -> None:
    slack = review_request(_PR, "branch protection needs a human", findings=[])
    assert "Findings:" not in slack
    _assert_house_style(slack)
