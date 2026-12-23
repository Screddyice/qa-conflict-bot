"""Operator exclusions and the ops-ticket token come from the environment."""

from __future__ import annotations

import dataclasses

import pytest

from pr_conflict_bot.config import Config, load_from_env
from pr_conflict_bot.qa_policy import is_excluded


@pytest.fixture
def base_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setenv("GITHUB_APP_ID", "1")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", "-----BEGIN-----")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "s")
    monkeypatch.setenv("GITHUB_BOT_LOGIN", "b[bot]")
    for key in ("DENY_ORGS", "EXCLUDE_REPO_PATTERNS", "LINEAR_TOKENS", "LINEAR_OPS_OWNER"):
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def test_exclusions_default_empty(base_env: pytest.MonkeyPatch) -> None:
    cfg = load_from_env()
    assert cfg.deny_orgs == frozenset() and cfg.exclude_repo_patterns == ()
    assert not is_excluded(cfg, "acme", "widgets")


def test_exclusions_parsed_and_lowercased(base_env: pytest.MonkeyPatch) -> None:
    base_env.setenv("DENY_ORGS", "Blocked-Org, other ,")
    base_env.setenv("EXCLUDE_REPO_PATTERNS", " Client-X ,,")
    cfg = load_from_env()
    assert cfg.deny_orgs == frozenset({"blocked-org", "other"})
    assert cfg.exclude_repo_patterns == ("client-x",)  # blanks must not match everything
    assert is_excluded(cfg, "CLIENT-X", "app") and is_excluded(cfg, "acme", "client-x-app")
    assert not is_excluded(cfg, "acme", "widgets")


def _with_tokens(cfg: Config, tokens: dict[str, str], owner: str = "") -> str | None:
    return dataclasses.replace(cfg, linear_tokens=tokens, linear_ops_owner=owner).linear_ops_token()


def test_linear_ops_token_selection(base_env: pytest.MonkeyPatch) -> None:
    cfg = load_from_env()
    assert _with_tokens(cfg, {}) is None
    assert _with_tokens(cfg, {"acme": "a"}) == "a"
    assert _with_tokens(cfg, {"acme": "a", "other": "b"}) is None  # ambiguous
    assert _with_tokens(cfg, {"acme": "a", "other": "b"}, "other") == "b"
