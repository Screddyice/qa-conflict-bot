"""Resolve the *PR participants* for the merged-email (who was actually on the PR).

Author + requested reviewers + anyone who submitted a review, deduped, with the
bot itself removed. Logins with no roster entry are dropped and logged — we never
guess an address. First-seen order is preserved (author, then requested, then
reviewers) so the recipient list is stable and readable.
"""

from __future__ import annotations

import structlog

from .roster import Member, Roster

log = structlog.get_logger()


def resolve_recipients(
    author_login: str,
    requested_reviewer_logins: list[str],
    review_author_logins: list[str],
    roster: Roster,
    bot_login: str,
) -> list[Member]:
    ordered: list[str] = [author_login, *requested_reviewer_logins, *review_author_logins]
    seen: set[str] = set()
    out: list[Member] = []
    for login in ordered:
        if not login or login in seen or login == bot_login:
            continue
        seen.add(login)
        member = roster.by_login(login)
        if member is None:
            log.info("notify: dropping non-roster participant", login=login)
            continue
        out.append(member)
    return out
