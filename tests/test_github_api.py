"""GitHub REST client: approve / merge / list reviews / list collaborators.

merge_pr must classify GitHub's responses so the orchestrator never merges a
stale head and never mistakes a branch-protection block for a transient error.
The token endpoint is bypassed by pre-seeding the client's token cache, so these
tests exercise only the new methods.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from pr_conflict_bot.config import GitHubAppConfig
from pr_conflict_bot.github_api import GitHubClient, GitHubError, _CachedToken

Handler = Callable[[str, str, "dict[str, str] | None", "dict[str, Any] | None"], "_Resp"]


class _Resp:
    def __init__(
        self, status: int, data: Any = None, *, content_type: str = "application/json"
    ) -> None:
        self.status = status
        self._data = {} if data is None else data
        self.content_type = content_type

    async def __aenter__(self) -> _Resp:
        return self

    async def __aexit__(self, *a: object) -> bool:
        return False

    async def json(self) -> Any:
        return self._data

    async def text(self) -> str:
        return str(self._data)


class _FakeSession:
    def __init__(self, handler: Handler) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def get(
        self, url: str, *, headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
    ) -> _Resp:
        self.calls.append({"method": "GET", "url": url, "params": params})
        return self._handler("GET", url, params, None)

    def post(
        self, url: str, *, headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> _Resp:
        self.calls.append({"method": "POST", "url": url, "json": json})
        return self._handler("POST", url, None, json)

    def put(
        self, url: str, *, headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> _Resp:
        self.calls.append({"method": "PUT", "url": url, "json": json})
        return self._handler("PUT", url, None, json)


def _client(handler: Handler) -> GitHubClient:
    cfg = GitHubAppConfig(app_id=1, private_key_pem="x", webhook_secret="s", bot_login="bot[bot]")
    session = _FakeSession(handler)
    client = GitHubClient(cfg, session)  # type: ignore[arg-type]
    # Pre-seed the token so no /access_tokens round-trip is needed.
    client._tokens[42] = _CachedToken(token="tok", expires_at=time.time() + 3600)
    return client


# --- merge_pr classification ------------------------------------------------


async def test_merge_pr_merged_returns_sha() -> None:
    def h(method: str, url: str, params: Any, body: Any) -> _Resp:
        assert method == "PUT" and body == {"merge_method": "squash", "sha": "headsha"}
        return _Resp(200, {"merged": True, "sha": "mergesha"})

    res = await _client(h).merge_pr(42, "o", "r", 7, method="squash", sha="headsha")
    assert res.merged and res.sha == "mergesha" and not res.blocked and not res.stale


async def test_merge_pr_405_is_blocked_not_stale() -> None:
    def h(method: str, url: str, params: Any, body: Any) -> _Resp:
        return _Resp(405, {"message": "Required status check is expected."})

    res = await _client(h).merge_pr(42, "o", "r", 7, method="squash", sha="s")
    assert not res.merged and res.blocked and not res.stale
    assert "status check" in res.reason


async def test_merge_pr_409_is_stale_not_blocked() -> None:
    def h(method: str, url: str, params: Any, body: Any) -> _Resp:
        return _Resp(409, {"message": "Head branch was modified. Review and try the merge again."})

    res = await _client(h).merge_pr(42, "o", "r", 7, method="squash", sha="s")
    assert not res.merged and res.stale and not res.blocked


async def test_merge_pr_unexpected_status_raises() -> None:
    def h(method: str, url: str, params: Any, body: Any) -> _Resp:
        return _Resp(500, {"message": "boom"})

    try:
        await _client(h).merge_pr(42, "o", "r", 7, method="squash", sha="s")
    except GitHubError as e:
        assert "500" in str(e)
    else:  # pragma: no cover
        raise AssertionError("expected GitHubError")


async def test_merge_pr_passes_commit_title_when_set() -> None:
    seen: dict[str, Any] = {}

    def h(method: str, url: str, params: Any, body: Any) -> _Resp:
        seen.update(body or {})
        return _Resp(200, {"merged": True, "sha": "m"})

    await _client(h).merge_pr(
        42, "o", "r", 7, method="rebase", sha="s", commit_title="t", commit_message="m"
    )
    assert seen["commit_title"] == "t" and seen["commit_message"] == "m"


# --- approve_pr -------------------------------------------------------------


async def test_approve_pr_posts_approve_event() -> None:
    seen: dict[str, Any] = {}

    def h(method: str, url: str, params: Any, body: Any) -> _Resp:
        seen.update({"url": url, **(body or {})})
        return _Resp(200, {"id": 1})

    await _client(h).approve_pr(42, "o", "r", 7, "looks good")
    assert seen["event"] == "APPROVE" and seen["body"] == "looks good"
    assert seen["url"].endswith("/pulls/7/reviews")


async def test_approve_pr_raises_on_error() -> None:
    def h(method: str, url: str, params: Any, body: Any) -> _Resp:
        return _Resp(422, {"message": "nope"})

    try:
        await _client(h).approve_pr(42, "o", "r", 7, "b")
    except GitHubError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected GitHubError")


# --- list_pr_reviews --------------------------------------------------------


async def test_list_pr_reviews_extracts_login_and_state() -> None:
    def h(method: str, url: str, params: Any, body: Any) -> _Resp:
        return _Resp(200, [
            {"user": {"login": "alice"}, "state": "APPROVED"},
            {"user": None, "state": "COMMENTED"},   # dropped: no login
            {"user": {"login": "bob"}, "state": "CHANGES_REQUESTED"},
        ])

    rows = await _client(h).list_pr_reviews(42, "o", "r", 7)
    assert rows == [
        {"login": "alice", "state": "APPROVED"},
        {"login": "bob", "state": "CHANGES_REQUESTED"},
    ]


# --- list_push_collaborators ------------------------------------------------


async def test_list_push_collaborators_filters_and_paginates() -> None:
    page1 = [{"login": f"u{i}", "type": "User", "permissions": {"push": True}} for i in range(100)]
    page2 = [
        {"login": "alice", "type": "User", "permissions": {"push": True}},
        {"login": "abot[bot]", "type": "Bot", "permissions": {"push": True}},
        {"login": "readonly", "type": "User", "permissions": {"push": False}},
    ]

    def h(method: str, url: str, params: Any, body: Any) -> _Resp:
        page = (params or {}).get("page")
        if page == "1":
            return _Resp(200, page1)   # full page → the client asks for page 2
        if page == "2":
            return _Resp(200, page2)
        return _Resp(200, [])

    logins = await _client(h).list_push_collaborators(42, "o", "r")
    assert "alice" in logins
    assert "abot[bot]" not in logins   # bots excluded
    assert "readonly" not in logins    # non-push excluded
    assert len([x for x in logins if x.startswith("u")]) == 100  # page 1 kept
