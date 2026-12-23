"""Persistent record of which PRs have been notified.

A tiny sqlite file under the bot work_dir. It makes the notify step fire at most
once per PR (webhooks redeliver, and opened-then-ready can both arrive), and it
remembers who was notified so a later increment can follow up when the PR merges.
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from pathlib import Path


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


class NotifyLedger:
    def __init__(self, path: Path) -> None:
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS notified ("
            "repo TEXT NOT NULL, number INTEGER NOT NULL, "
            "reviewers_json TEXT NOT NULL, notified_at TEXT NOT NULL, "
            "PRIMARY KEY (repo, number))"
        )
        self._db.commit()

    def already_notified(self, repo: str, number: int) -> bool:
        cur = self._db.execute(
            "SELECT 1 FROM notified WHERE repo=? AND number=?", (repo, number)
        )
        return cur.fetchone() is not None

    def record(self, repo: str, number: int, reviewer_logins: list[str]) -> None:
        """Record that a PR was notified. No-op if a row already exists."""
        self._db.execute(
            "INSERT OR IGNORE INTO notified (repo, number, reviewers_json, notified_at) "
            "VALUES (?,?,?,?)",
            (repo, number, json.dumps(reviewer_logins), _now()),
        )
        self._db.commit()

    def reviewers(self, repo: str, number: int) -> list[str] | None:
        """The reviewer logins recorded for a PR, or None if never notified."""
        cur = self._db.execute(
            "SELECT reviewers_json FROM notified WHERE repo=? AND number=?",
            (repo, number),
        )
        row = cur.fetchone()
        if row is None:
            return None
        parsed: list[str] = json.loads(row[0])
        return parsed
