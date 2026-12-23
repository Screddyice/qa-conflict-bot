"""Slack DM: id resolution + caching + best-effort delivery."""

from __future__ import annotations

import json
from typing import Any

from pr_conflict_bot.notify import slack as slack_mod
from pr_conflict_bot.notify.roster import Member, Roster


class _Resp:
    def __init__(self, data: dict[str, Any], status: int = 200) -> None:
        self.status = status
        self._data = data

    async def __aenter__(self) -> _Resp:
        return self

    async def __aexit__(self, *a: object) -> bool:
        return False

    async def json(self) -> dict[str, Any]:
        return self._data

    def raise_for_status(self) -> None:
        return None


class _Session:
    def __init__(self, *, lookup: dict[str, Any] | None = None, post: dict[str, Any] | None = None):
        self._lookup = lookup if lookup is not None else {"ok": True, "user": {"id": "U_looked"}}
        self._post = post if post is not None else {"ok": True}
        self.gets: list[str] = []
        self.posts: list[dict[str, Any]] = []

    def get(self, url: str, *, headers: dict[str, str], params: dict[str, str]) -> _Resp:
        self.gets.append(url)
        return _Resp(self._lookup)

    def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> _Resp:
        self.posts.append({"url": url, "json": json})
        return _Resp(self._post)


async def test_dm_uses_cached_id_and_skips_lookup() -> None:
    member = Member("alice", "Alice", "alice@x", slack_user_id="Ucached")
    sess = _Session()
    ok = await slack_mod.dm_member(sess, "xoxb", member, "hi")  # type: ignore[arg-type]
    assert ok is True
    assert sess.gets == []  # no email lookup when id already known
    assert sess.posts[0]["json"]["channel"] == "Ucached"


async def test_dm_resolves_by_email_and_caches_to_roster() -> None:
    roster = Roster.from_json(json.dumps([{"github_login": "alice", "email": "alice@x"}]))
    member = roster.by_login("alice")
    assert member is not None
    sess = _Session()
    ok = await slack_mod.dm_member(sess, "xoxb", member, "hi", roster=roster)  # type: ignore[arg-type]
    assert ok is True
    assert sess.gets  # a lookup happened
    assert roster.by_login("alice").slack_user_id == "U_looked"  # cached for next time


async def test_resolve_member_slack_id_supports_channel_mentions() -> None:
    roster = Roster.from_json(json.dumps([{"github_login": "alice", "email": "alice@x"}]))
    member = roster.by_login("alice")
    assert member is not None
    sess = _Session()
    user_id = await slack_mod.resolve_member_slack_id(
        sess, "xoxb", member, roster=roster  # type: ignore[arg-type]
    )
    assert user_id == "U_looked"
    assert roster.by_login("alice").slack_user_id == "U_looked"


async def test_dm_returns_false_when_lookup_fails() -> None:
    member = Member("alice", "Alice", "alice@x", slack_user_id=None)
    sess = _Session(lookup={"ok": False, "error": "users_not_found"})
    ok = await slack_mod.dm_member(sess, "xoxb", member, "hi")  # type: ignore[arg-type]
    assert ok is False
    assert sess.posts == []  # never attempts to post without an id


async def test_dm_returns_false_on_post_ok_false() -> None:
    member = Member("alice", "Alice", "alice@x", slack_user_id="U1")
    sess = _Session(post={"ok": False, "error": "channel_not_found"})
    ok = await slack_mod.dm_member(sess, "xoxb", member, "hi")  # type: ignore[arg-type]
    assert ok is False
