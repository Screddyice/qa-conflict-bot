"""Durable 48-hour human-review email reminders."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pr_conflict_bot.notify.reminders import (
    REMINDER_DELAY_SECONDS,
    ReminderStore,
    ReviewReminder,
    process_due_reminders,
)
from pr_conflict_bot.notify.roster import Member


class _GH:
    def __init__(self, *, state: str = "open", merged: bool = False) -> None:
        self.state = state
        self.merged = merged

    async def get_pr(self, *args: Any) -> dict[str, Any]:
        return {"state": self.state, "merged": self.merged}


def _reminder() -> ReviewReminder:
    return ReviewReminder(
        installation_id=1,
        owner="acme",
        repo="app",
        pr_number=7,
        title="Fix it",
        url="https://github.com/acme/app/pull/7",
        reason="tests need a human",
        due_at=0,
        recipients=[Member("alice", "Alice", "alice@example.com")],
    )


async def test_reminder_waits_48_hours_then_emails_once(tmp_path: Path) -> None:
    store = ReminderStore(tmp_path / "reminders.json")
    await store.schedule(_reminder(), now=100)
    sent: list[tuple[str, str, str]] = []

    async def email(member: Member, subject: str, body: str) -> bool:
        sent.append((member.email, subject, body))
        return True

    await process_due_reminders(store, _GH(), email, now=100 + REMINDER_DELAY_SECONDS - 1)
    assert sent == []
    await process_due_reminders(store, _GH(), email, now=100 + REMINDER_DELAY_SECONDS)
    assert len(sent) == 1
    assert "waiting for human review for 48 hours" in sent[0][2]
    await process_due_reminders(store, _GH(), email, now=100 + REMINDER_DELAY_SECONDS + 1)
    assert len(sent) == 1


async def test_closed_pr_cancels_reminder_without_email(tmp_path: Path) -> None:
    store = ReminderStore(tmp_path / "reminders.json")
    await store.schedule(_reminder(), now=100)
    sent: list[str] = []

    async def email(member: Member, subject: str, body: str) -> bool:
        sent.append(member.email)
        return True

    await process_due_reminders(store, _GH(state="closed"), email, now=100 + REMINDER_DELAY_SECONDS)
    assert sent == []
    assert await store.due(now=10**10) == []


async def test_failed_recipient_is_retained_for_retry(tmp_path: Path) -> None:
    store = ReminderStore(tmp_path / "reminders.json")
    await store.schedule(_reminder(), now=100)

    async def fail(member: Member, subject: str, body: str) -> bool:
        return False

    await process_due_reminders(store, _GH(), fail, now=100 + REMINDER_DELAY_SECONDS)
    due = await store.due(now=100 + REMINDER_DELAY_SECONDS)
    assert [m.github_login for m in due[0].recipients] == ["alice"]


async def test_reschedule_same_pr_resets_clock(tmp_path: Path) -> None:
    store = ReminderStore(tmp_path / "reminders.json")
    await store.schedule(_reminder(), now=100)
    replacement = _reminder()
    replacement.reason = "new push still needs review"
    await store.schedule(replacement, now=200)
    assert await store.due(now=100 + REMINDER_DELAY_SECONDS) == []
    due = await store.due(now=200 + REMINDER_DELAY_SECONDS)
    assert due[0].reason == "new push still needs review"
