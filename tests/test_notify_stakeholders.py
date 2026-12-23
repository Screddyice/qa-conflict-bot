"""Merged-email recipients = author + requested + submitted reviewers, deduped."""

from __future__ import annotations

import json

from pr_conflict_bot.notify.roster import Roster
from pr_conflict_bot.notify.stakeholders import resolve_recipients

_ROSTER = Roster.from_json(json.dumps([
    {"github_login": "alice", "email": "alice@x"},
    {"github_login": "bob", "email": "bob@x"},
    {"github_login": "carol", "email": "carol@x"},
]))


def test_union_dedup_preserves_first_seen_order() -> None:
    out = resolve_recipients(
        author_login="alice",
        requested_reviewer_logins=["bob"],
        review_author_logins=["bob", "carol"],  # bob duplicated across lists
        roster=_ROSTER,
        bot_login="bot[bot]",
    )
    assert [m.github_login for m in out] == ["alice", "bob", "carol"]


def test_bot_is_excluded() -> None:
    out = resolve_recipients(
        author_login="alice",
        requested_reviewer_logins=[],
        review_author_logins=["bot[bot]"],
        roster=_ROSTER,
        bot_login="bot[bot]",
    )
    assert [m.github_login for m in out] == ["alice"]


def test_non_roster_participants_dropped_never_guessed() -> None:
    out = resolve_recipients(
        author_login="outsider",              # not in roster → dropped
        requested_reviewer_logins=["alice"],
        review_author_logins=["also-outside"],  # dropped
        roster=_ROSTER,
        bot_login="bot[bot]",
    )
    assert [m.github_login for m in out] == ["alice"]
