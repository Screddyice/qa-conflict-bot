"""Notify ledger: idempotency + recorded reviewers."""

from __future__ import annotations

from pathlib import Path

from pr_conflict_bot.notify.ledger import NotifyLedger


def test_record_and_already_notified(tmp_path: Path) -> None:
    led = NotifyLedger(tmp_path / "l.db")
    assert led.already_notified("o/r", 5) is False
    led.record("o/r", 5, ["alice1", "carol1"])
    assert led.already_notified("o/r", 5) is True
    assert led.reviewers("o/r", 5) == ["alice1", "carol1"]


def test_record_is_idempotent_on_repo_number(tmp_path: Path) -> None:
    led = NotifyLedger(tmp_path / "l.db")
    led.record("o/r", 5, ["a"])
    led.record("o/r", 5, ["b"])  # ignored: row already exists
    assert led.reviewers("o/r", 5) == ["a"]


def test_reviewers_none_when_absent(tmp_path: Path) -> None:
    led = NotifyLedger(tmp_path / "l.db")
    assert led.reviewers("o/r", 9) is None


def test_persists_across_reopen(tmp_path: Path) -> None:
    path = tmp_path / "l.db"
    NotifyLedger(path).record("o/r", 7, ["x"])
    assert NotifyLedger(path).already_notified("o/r", 7) is True
