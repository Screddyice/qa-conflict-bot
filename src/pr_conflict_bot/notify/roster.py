"""Team roster: GitHub login -> person (name, email, cached Slack id).

Loaded from the ``NOTIFY_ROSTER`` env var (a JSON array) so operator data stays
out of the repo. Intersecting repo collaborators / PR participants with the
roster means non-roster logins (bots, GitHub Apps, outside contributors) are
never notified and every notified person resolves to a real email address.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

import structlog

log = structlog.get_logger()


@dataclass(frozen=True)
class Member:
    github_login: str
    name: str
    email: str
    slack_user_id: str | None = None


def _parse(raw: str) -> list[Member]:
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    members: list[Member] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        login = row.get("github_login")
        email = row.get("email")
        if not login or not email:
            continue  # a row without both is unusable — skip, never guess
        slack_id = row.get("slack_user_id")
        members.append(
            Member(
                github_login=str(login),
                name=str(row.get("name", login)),
                email=str(email),
                slack_user_id=str(slack_id) if slack_id else None,
            )
        )
    return members


class Roster:
    """A set of team members keyed by GitHub login.

    A bad or empty source yields an empty roster (which disables notifications)
    rather than crashing boot. When constructed from a file, ``set_slack_id``
    persists a resolved Slack id back so the id lookup happens at most once."""

    def __init__(self, members: list[Member], *, path: Path | None = None) -> None:
        self._by_login: dict[str, Member] = {m.github_login: m for m in members}
        self._path = path

    @classmethod
    def from_json(cls, raw: str) -> Roster:
        return cls(_parse(raw))

    @classmethod
    def load(cls, path: Path) -> Roster:
        try:
            raw = path.read_text()
        except OSError:
            return cls([], path=path)
        return cls(_parse(raw), path=path)

    def by_login(self, login: str) -> Member | None:
        return self._by_login.get(login)

    def logins(self) -> set[str]:
        return set(self._by_login.keys())

    def set_slack_id(self, login: str, slack_id: str) -> None:
        """Cache a resolved Slack id in memory (and to the backing file if any).

        Best-effort persistence: a write failure is logged and swallowed — the
        in-memory cache still saves repeat lookups for the process's lifetime."""
        member = self._by_login.get(login)
        if member is None or member.slack_user_id == slack_id:
            return
        self._by_login[login] = replace(member, slack_user_id=slack_id)
        if self._path is None:
            return
        try:
            rows = [
                {
                    "github_login": m.github_login,
                    "name": m.name,
                    "email": m.email,
                    **({"slack_user_id": m.slack_user_id} if m.slack_user_id else {}),
                }
                for m in self._by_login.values()
            ]
            self._path.write_text(json.dumps(rows, indent=2))
        except OSError:
            log.warning("roster: could not persist slack id", login=login)

    def __len__(self) -> int:
        return len(self._by_login)
