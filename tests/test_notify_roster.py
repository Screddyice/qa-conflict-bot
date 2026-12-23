"""Roster parsing, lookup, and Slack-id caching (in-memory + file persistence)."""

from __future__ import annotations

import json
from pathlib import Path

from pr_conflict_bot.notify.roster import Roster


def test_from_json_skips_rows_missing_login_or_email() -> None:
    raw = json.dumps([
        {"github_login": "alice", "email": "alice@x", "name": "Alice"},
        {"github_login": "noemail"},              # dropped
        {"email": "nologin@x"},                    # dropped
        {"github_login": "bob", "email": "bob@x"},
    ])
    r = Roster.from_json(raw)
    assert r.logins() == {"alice", "bob"}
    assert r.by_login("alice") is not None and r.by_login("alice").name == "Alice"


def test_malformed_or_empty_json_yields_empty_roster() -> None:
    assert len(Roster.from_json("")) == 0
    assert len(Roster.from_json("not json")) == 0
    assert len(Roster.from_json('{"not": "a list"}')) == 0


def test_load_missing_file_is_empty_not_error() -> None:
    r = Roster.load(Path("/nonexistent/roster.json"))
    assert len(r) == 0


def test_set_slack_id_updates_memory_and_persists(tmp_path: Path) -> None:
    p = tmp_path / "roster.json"
    p.write_text(json.dumps([{"github_login": "alice", "email": "alice@x", "name": "Alice"}]))
    r = Roster.load(p)
    assert r.by_login("alice").slack_user_id is None

    r.set_slack_id("alice", "U123")
    assert r.by_login("alice").slack_user_id == "U123"

    # Persisted so a fresh load skips the lookup next time.
    reloaded = Roster.load(p)
    assert reloaded.by_login("alice").slack_user_id == "U123"


def test_set_slack_id_unknown_login_is_noop() -> None:
    r = Roster.from_json(json.dumps([{"github_login": "alice", "email": "alice@x"}]))
    r.set_slack_id("ghost", "U999")  # no crash, no entry
    assert r.by_login("ghost") is None
