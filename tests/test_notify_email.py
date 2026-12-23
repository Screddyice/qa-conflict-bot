"""Composio Gmail send: success vs. failure semantics (never raises)."""

from __future__ import annotations

from typing import Any

from pr_conflict_bot.notify.email import send_email


class _Resp:
    def __init__(self, data: Any, status: int = 200) -> None:
        self.status = status
        self._data = data

    async def __aenter__(self) -> _Resp:
        return self

    async def __aexit__(self, *a: object) -> bool:
        return False

    async def json(self) -> Any:
        return self._data


class _Session:
    def __init__(self, resp: _Resp) -> None:
        self._resp = resp
        self.posts: list[dict[str, Any]] = []

    def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> _Resp:
        self.posts.append({"url": url, "headers": headers, "json": json})
        return self._resp


async def test_send_ok() -> None:
    sess = _Session(_Resp({"successful": True, "data": {}}))
    ok = await send_email(
        sess, api_key="ak", user_id="u", recipient="alice@x", subject="s", body="b"  # type: ignore[arg-type]
    )
    assert ok is True
    call = sess.posts[0]
    assert call["headers"]["x-api-key"] == "ak"
    assert call["json"]["arguments"]["recipient_email"] == "alice@x"


async def test_send_false_on_error_field() -> None:
    sess = _Session(_Resp({"error": "bad recipient"}))
    ok = await send_email(
        sess, api_key="ak", user_id="u", recipient="x", subject="s", body="b"  # type: ignore[arg-type]
    )
    assert ok is False


async def test_send_false_on_non_200() -> None:
    sess = _Session(_Resp({}, status=500))
    ok = await send_email(
        sess, api_key="ak", user_id="u", recipient="x", subject="s", body="b"  # type: ignore[arg-type]
    )
    assert ok is False
