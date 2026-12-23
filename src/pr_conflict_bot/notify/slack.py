"""DM a roster member via the Assist bot token.

Reuses ``alerts.slack_bot_send`` (chat.postMessage) as the send primitive and
resolves the member's Slack user id from their email when it isn't already cached
on the roster, caching the result back so the lookup happens at most once.
Best-effort: any failure returns False rather than raising."""

from __future__ import annotations

import aiohttp

from ..alerts import slack_bot_send
from .roster import Member, Roster


async def _lookup_slack_id(
    session: aiohttp.ClientSession, bot_token: str, email: str
) -> str | None:
    try:
        async with session.get(
            "https://slack.com/api/users.lookupByEmail",
            headers={"Authorization": f"Bearer {bot_token}"},
            params={"email": email},
        ) as r:
            if r.status != 200:
                return None
            data = await r.json()
    except aiohttp.ClientError:
        return None
    if data.get("ok"):
        return str(data["user"]["id"])
    return None


async def resolve_member_slack_id(
    session: aiohttp.ClientSession,
    bot_token: str,
    member: Member,
    *,
    roster: Roster | None = None,
) -> str | None:
    """Return a member's Slack id, resolving it by email when necessary.

    Resolved ids are cached on the roster so channel mentions and DMs share the
    same lookup and subsequent notifications do not need another API call.
    """
    user_id = member.slack_user_id
    if not user_id:
        user_id = await _lookup_slack_id(session, bot_token, member.email)
        if user_id and roster is not None:
            roster.set_slack_id(member.github_login, user_id)
    return user_id


async def dm_member(
    session: aiohttp.ClientSession,
    bot_token: str,
    member: Member,
    text: str,
    *,
    roster: Roster | None = None,
) -> bool:
    """DM a roster member. Uses ``member.slack_user_id`` when set, else resolves
    it by email (and caches it on ``roster``). Returns True only on a delivered
    message."""
    user_id = await resolve_member_slack_id(
        session, bot_token, member, roster=roster
    )
    if not user_id:
        return False
    try:
        await slack_bot_send(bot_token, user_id, session)(text)
    except (aiohttp.ClientError, RuntimeError):
        return False
    return True
