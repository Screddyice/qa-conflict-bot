"""Durable, one-shot email reminders for PRs awaiting human review."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

import structlog

from .roster import Member

log = structlog.get_logger()

REMINDER_DELAY_SECONDS = 48 * 60 * 60


class _GH(Protocol):
    async def get_pr(
        self, installation_id: int, owner: str, repo: str, pr_number: int
    ) -> dict[str, Any]: ...


EmailFn = Callable[[Member, str, str], Awaitable[bool]]


@dataclass
class ReviewReminder:
    installation_id: int
    owner: str
    repo: str
    pr_number: int
    title: str
    url: str
    reason: str
    due_at: float
    recipients: list[Member]

    @property
    def key(self) -> str:
        return f"{self.owner.lower()}/{self.repo.lower()}#{self.pr_number}"


class ReminderStore:
    """JSON-backed reminder queue; updates are atomic and restart-safe."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()

    def _load(self) -> dict[str, ReviewReminder]:
        try:
            rows = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return {}
        out: dict[str, ReviewReminder] = {}
        for row in rows if isinstance(rows, list) else []:
            try:
                recipients = [Member(**member) for member in row.pop("recipients")]
                reminder = ReviewReminder(recipients=recipients, **row)
                out[reminder.key] = reminder
            except (AttributeError, KeyError, TypeError):
                continue
        return out

    def _save(self, reminders: dict[str, ReviewReminder]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps([asdict(r) for r in reminders.values()], indent=2))
        temp.chmod(0o600)
        temp.replace(self.path)

    async def schedule(
        self, reminder: ReviewReminder, *, now: float | None = None
    ) -> None:
        """Upsert by PR. A new handoff resets the 48-hour clock."""
        reminder.due_at = (time.time() if now is None else now) + REMINDER_DELAY_SECONDS
        async with self._lock:
            reminders = self._load()
            reminders[reminder.key] = reminder
            self._save(reminders)

    async def cancel(self, owner: str, repo: str, pr_number: int) -> None:
        key = f"{owner.lower()}/{repo.lower()}#{pr_number}"
        async with self._lock:
            reminders = self._load()
            if reminders.pop(key, None) is not None:
                self._save(reminders)

    async def due(self, *, now: float | None = None) -> list[ReviewReminder]:
        cutoff = time.time() if now is None else now
        async with self._lock:
            return [r for r in self._load().values() if r.due_at <= cutoff]

    async def replace_or_remove(self, reminder: ReviewReminder) -> None:
        async with self._lock:
            reminders = self._load()
            if reminder.recipients:
                reminders[reminder.key] = reminder
            else:
                reminders.pop(reminder.key, None)
            self._save(reminders)


def reminder_email(reminder: ReviewReminder) -> tuple[str, str]:
    subject = f"[PR Conflict Bot review overdue] {reminder.repo} #{reminder.pr_number}: {reminder.title}"
    body = "\n".join([
        "This pull request has been waiting for human review for 48 hours.",
        "",
        f"Repo: {reminder.owner}/{reminder.repo}",
        f"PR #{reminder.pr_number}: {reminder.title}",
        f"Reason: {reminder.reason}",
        "",
        reminder.url,
        "",
        "Please review it, then merge or request changes.",
    ])
    return subject, body


async def process_due_reminders(
    store: ReminderStore, gh: _GH, email: EmailFn, *, now: float | None = None
) -> None:
    """Send each due reminder only while its PR remains open."""
    for reminder in await store.due(now=now):
        try:
            pr = await gh.get_pr(
                reminder.installation_id, reminder.owner, reminder.repo, reminder.pr_number
            )
        except Exception:
            log.warning("review reminder: PR status lookup failed", key=reminder.key)
            continue
        if pr.get("state") != "open" or pr.get("merged"):
            await store.cancel(reminder.owner, reminder.repo, reminder.pr_number)
            continue
        subject, body = reminder_email(reminder)
        pending: list[Member] = []
        for member in reminder.recipients:
            if not await email(member, subject, body):
                pending.append(member)
        reminder.recipients = pending
        await store.replace_or_remove(reminder)


async def reminder_worker(
    store: ReminderStore, gh: _GH, email: EmailFn, *, poll_seconds: float = 900
) -> None:
    while True:
        try:
            await process_due_reminders(store, gh, email)
        except Exception:
            log.exception("review reminder sweep failed")
        await asyncio.sleep(poll_seconds)
