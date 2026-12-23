"""Resolve the *eligible reviewer pool* for a PR (the veto "please review" ping).

The intersection of repo push-collaborators and roster members, minus the
author. This is who gets pinged when the bot vetoes a merge, so a human is
notified even when no reviewer was ever formally requested on the PR.
"""

from __future__ import annotations

from .roster import Member, Roster


def resolve_reviewers(
    collaborator_logins: list[str], roster: Roster, author_login: str
) -> list[Member]:
    """Push-collaborators ∩ roster - author, in a stable order by GitHub login."""
    collabs = set(collaborator_logins)
    members = [
        member
        for login in roster.logins()
        if login in collabs and login != author_login
        for member in (roster.by_login(login),)
        if member is not None
    ]
    members.sort(key=lambda m: m.github_login)
    return members
