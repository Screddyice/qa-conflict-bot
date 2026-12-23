"""GitHub App authentication and a minimal REST client for the operations we need.

Auth flow:
    JWT (signed with the App's private key) → GET /repos/{owner}/{repo}/installation
    → POST /app/installations/{id}/access_tokens → installation token used as Bearer.
Tokens are short-lived; we cache by installation_id with a small safety margin.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC
from typing import Any, cast

import aiohttp
import jwt

from .config import GitHubAppConfig

GITHUB_API = "https://api.github.com"
_TOKEN_REFRESH_SAFETY_SECONDS = 60


class GitHubError(RuntimeError):
    pass


@dataclass
class _CachedToken:
    token: str
    expires_at: float


@dataclass(frozen=True)
class MergeResult:
    """Outcome of a PUT /pulls/{n}/merge, classifying the response so the
    orchestrator can distinguish a real merge from a protection block (veto to a
    human) from a stale head (transient — just re-run on the next webhook).

    - merged:  the PR was merged (`sha` is the merge commit).
    - blocked: GitHub refused because the PR is not mergeable — required review /
      required status checks not green / branch protection. This is a VETO: hand
      it to a human. (HTTP 405.)
    - stale:   the head moved out from under us (our `sha` guard no longer matches)
      or a merge conflict appeared. Transient: abort WITHOUT merging; the next
      webhook re-runs the pipeline against the new head. (HTTP 409.)
    """
    merged: bool
    status: int
    reason: str
    blocked: bool = False
    stale: bool = False
    sha: str | None = None


class GitHubClient:
    def __init__(self, app_cfg: GitHubAppConfig, session: aiohttp.ClientSession):
        self._cfg = app_cfg
        self._session = session
        self._tokens: dict[int, _CachedToken] = {}

    @property
    def session(self) -> aiohttp.ClientSession:
        """Shared HTTP session, reusable by non-GitHub callers (e.g. Slack alerts)."""
        return self._session

    def _app_jwt(self) -> str:
        now = int(time.time())
        # PyJWT >= 2.8 requires `iss` to be a string.
        payload = {"iat": now - 30, "exp": now + 540, "iss": str(self._cfg.app_id)}
        return jwt.encode(payload, self._cfg.private_key_pem, algorithm="RS256")

    async def _installation_token(self, installation_id: int) -> str:
        cached = self._tokens.get(installation_id)
        if cached and cached.expires_at - _TOKEN_REFRESH_SAFETY_SECONDS > time.time():
            return cached.token

        url = f"{GITHUB_API}/app/installations/{installation_id}/access_tokens"
        headers = {
            "Authorization": f"Bearer {self._app_jwt()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        async with self._session.post(url, headers=headers) as r:
            if r.status not in (200, 201):
                body = await r.text()
                raise GitHubError(f"installation token request failed ({r.status}): {body}")
            data = await r.json()

        # Format: 2024-01-01T00:00:00Z
        from datetime import datetime
        expires_at = datetime.strptime(data["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=UTC
        ).timestamp()
        token = cast(str, data["token"])
        self._tokens[installation_id] = _CachedToken(token=token, expires_at=expires_at)
        return token

    async def clone_url(self, installation_id: int, owner: str, repo: str) -> str:
        token = await self._installation_token(installation_id)
        return f"https://x-access-token:{token}@github.com/{owner}/{repo}.git"

    async def get_pr(
        self, installation_id: int, owner: str, repo: str, pr_number: int
    ) -> dict[str, Any]:
        token = await self._installation_token(installation_id)
        url = f"{GITHUB_API}/repos/{owner}/{repo}/pulls/{pr_number}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        async with self._session.get(url, headers=headers) as r:
            if r.status != 200:
                raise GitHubError(f"get_pr failed ({r.status}): {await r.text()}")
            return cast(dict[str, Any], await r.json())


    async def post_issue_comment(
        self, installation_id: int, owner: str, repo: str, pr_number: int, body: str
    ) -> None:
        token = await self._installation_token(installation_id)
        url = f"{GITHUB_API}/repos/{owner}/{repo}/issues/{pr_number}/comments"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        async with self._session.post(url, headers=headers, json={"body": body}) as r:
            if r.status not in (200, 201):
                raise GitHubError(f"comment failed ({r.status}): {await r.text()}")

    async def list_self_comment_bodies(
        self, installation_id: int, owner: str, repo: str, pr_number: int
    ) -> list[str]:
        """Bodies of THIS bot's issue comments on the PR, for idempotency checks.

        Filters to our own login so another author can't accidentally trip the
        reviewed-SHA marker. Reads the first 100 comments; a PR with more than
        that degrades gracefully to possibly re-reviewing, which is safe."""
        token = await self._installation_token(installation_id)
        url = f"{GITHUB_API}/repos/{owner}/{repo}/issues/{pr_number}/comments"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        async with self._session.get(url, headers=headers, params={"per_page": "100"}) as r:
            if r.status != 200:
                raise GitHubError(f"list comments failed ({r.status}): {await r.text()}")
            data = await r.json()
        return [
            str(c.get("body", ""))
            for c in data
            if (c.get("user") or {}).get("login") == self._cfg.bot_login
        ]

    async def dismiss_self_reviews(
        self, installation_id: int, owner: str, repo: str, pr_number: int
    ) -> None:
        """Dismiss the bot's prior reviews on this PR (if any)."""
        token = await self._installation_token(installation_id)
        list_url = f"{GITHUB_API}/repos/{owner}/{repo}/pulls/{pr_number}/reviews"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        async with self._session.get(list_url, headers=headers) as r:
            if r.status != 200:
                raise GitHubError(f"list reviews failed ({r.status}): {await r.text()}")
            reviews = await r.json()

        for rev in reviews:
            if rev.get("user", {}).get("login") != self._cfg.bot_login:
                continue
            if rev.get("state") in ("DISMISSED", "PENDING"):
                continue
            rev_id = rev["id"]
            dismiss_url = (
                f"{GITHUB_API}/repos/{owner}/{repo}/pulls/{pr_number}"
                f"/reviews/{rev_id}/dismissals"
            )
            async with self._session.put(
                dismiss_url, headers=headers, json={"message": "Superseded by new commit."}
            ) as r:
                if r.status not in (200, 201):
                    raise GitHubError(
                        f"dismiss review {rev_id} failed ({r.status}): {await r.text()}"
                    )

    def _headers(self, token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def list_pr_reviews(
        self, installation_id: int, owner: str, repo: str, pr_number: int
    ) -> list[dict[str, Any]]:
        """Every review submitted on the PR, as `{"login", "state"}` rows.

        Used to resolve the merged-email recipients — anyone who actually
        submitted a review (APPROVED / CHANGES_REQUESTED / COMMENTED), on top of
        the author and requested reviewers. Reads the first 100 reviews; a PR with
        more degrades gracefully to a possibly-incomplete recipient set, never an
        error."""
        token = await self._installation_token(installation_id)
        url = f"{GITHUB_API}/repos/{owner}/{repo}/pulls/{pr_number}/reviews"
        async with self._session.get(
            url, headers=self._headers(token), params={"per_page": "100"}
        ) as r:
            if r.status != 200:
                raise GitHubError(f"list_pr_reviews failed ({r.status}): {await r.text()}")
            data = await r.json()
        out: list[dict[str, Any]] = []
        for rev in data if isinstance(data, list) else []:
            login = (rev.get("user") or {}).get("login")
            if login:
                out.append({"login": str(login), "state": str(rev.get("state", ""))})
        return out

    async def list_push_collaborators(
        self, installation_id: int, owner: str, repo: str
    ) -> list[str]:
        """Logins of User collaborators with push access (paginated).

        Scopes reviewer notifications to people who can actually review and
        merge. Non-user collaborators (bots, GitHub Apps) are excluded."""
        token = await self._installation_token(installation_id)
        headers = self._headers(token)
        out: list[str] = []
        page = 1
        while True:
            url = f"{GITHUB_API}/repos/{owner}/{repo}/collaborators"
            params = {"permission": "push", "per_page": "100", "page": str(page)}
            async with self._session.get(url, headers=headers, params=params) as r:
                if r.status != 200:
                    raise GitHubError(
                        f"list_push_collaborators failed ({r.status}): {await r.text()}"
                    )
                data = await r.json()
            if not isinstance(data, list) or not data:
                break
            for c in data:
                if c.get("type") == "User" and (c.get("permissions") or {}).get("push"):
                    out.append(str(c["login"]))
            if len(data) < 100:
                break
            page += 1
        return out

    async def approve_pr(
        self, installation_id: int, owner: str, repo: str, pr_number: int, body: str
    ) -> None:
        """Submit an APPROVE review on the PR. Raises on a non-2xx response.

        The App acts through its installation token — a distinct actor from the
        PR's human author — so approving a user's PR is allowed. It approves only
        after its own gate is green; the approval is what lets a
        require-one-approval branch protection merge."""
        token = await self._installation_token(installation_id)
        url = f"{GITHUB_API}/repos/{owner}/{repo}/pulls/{pr_number}/reviews"
        async with self._session.post(
            url, headers=self._headers(token), json={"event": "APPROVE", "body": body}
        ) as r:
            if r.status not in (200, 201):
                raise GitHubError(f"approve_pr failed ({r.status}): {await r.text()}")

    async def merge_pr(
        self,
        installation_id: int,
        owner: str,
        repo: str,
        pr_number: int,
        *,
        method: str,
        sha: str,
        commit_title: str = "",
        commit_message: str = "",
    ) -> MergeResult:
        """PUT /pulls/{n}/merge, guarded by `sha` (the head must still be at it).

        Classifies the response rather than raising on the expected non-merges:
        - 200 → merged (returns the merge commit sha).
        - 405 → not mergeable / branch protection → `blocked` (veto to a human).
        - 409 → head moved or merge conflict → `stale` (transient, re-run later).
        Any other status raises — those are genuine surprises worth an alert."""
        token = await self._installation_token(installation_id)
        url = f"{GITHUB_API}/repos/{owner}/{repo}/pulls/{pr_number}/merge"
        payload: dict[str, Any] = {"merge_method": method, "sha": sha}
        if commit_title:
            payload["commit_title"] = commit_title
        if commit_message:
            payload["commit_message"] = commit_message
        async with self._session.put(url, headers=self._headers(token), json=payload) as r:
            status = r.status
            data = await r.json() if r.content_type == "application/json" else {}
            message = str(data.get("message", "")) if isinstance(data, dict) else ""
        if status == 200:
            merged_sha = str(data["sha"]) if isinstance(data, dict) and data.get("sha") else None
            return MergeResult(merged=True, status=200, reason="merged", sha=merged_sha)
        if status == 405:
            return MergeResult(
                merged=False, status=405, blocked=True,
                reason=message or "pull request is not mergeable (branch protection)",
            )
        if status == 409:
            return MergeResult(
                merged=False, status=409, stale=True,
                reason=message or "head branch was modified; will retry on the next event",
            )
        raise GitHubError(f"merge_pr failed ({status}): {message or 'unknown error'}")
