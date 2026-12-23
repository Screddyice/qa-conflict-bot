"""Eligible reviewer pool = push-collaborators ∩ roster - author, stable order."""

from __future__ import annotations

import json

from pr_conflict_bot.notify.resolve import resolve_reviewers
from pr_conflict_bot.notify.roster import Roster

_ROSTER = Roster.from_json(json.dumps([
    {"github_login": "alice", "email": "alice@x"},
    {"github_login": "bob", "email": "bob@x"},
    {"github_login": "carol", "email": "carol@x"},
]))


def test_intersects_collaborators_and_roster_excludes_author() -> None:
    # alice authored; bob+carol are roster collaborators; "outsider" is not roster.
    result = resolve_reviewers(["alice", "bob", "carol", "outsider"], _ROSTER, author_login="alice")
    assert [m.github_login for m in result] == ["bob", "carol"]  # sorted, no author


def test_non_collaborator_roster_members_excluded() -> None:
    result = resolve_reviewers(["bob"], _ROSTER, author_login="alice")
    assert [m.github_login for m in result] == ["bob"]  # carol not a collaborator here


def test_empty_when_only_author_is_eligible() -> None:
    assert resolve_reviewers(["alice"], _ROSTER, author_login="alice") == []
