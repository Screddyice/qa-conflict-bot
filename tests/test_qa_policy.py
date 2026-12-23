from __future__ import annotations

from pathlib import Path

from pr_conflict_bot.config import (
    BotIdentity,
    Config,
    GitHubAppConfig,
    LLMConfig,
    QAConfig,
    RepoOverride,
    VerifyConfig,
)
from pr_conflict_bot.qa_policy import is_excluded, resolve_qa


def _cfg(*, default_orgs: frozenset[str] = frozenset(), default_mode: str = "report") -> Config:
    return Config(
        github=GitHubAppConfig(app_id=1, private_key_pem="x", webhook_secret="s", bot_login="b[bot]"),
        llm=LLMConfig(), verify=VerifyConfig(), identity=BotIdentity(),
        listen_host="127.0.0.1", listen_port=8081, webhook_path="/hooks/github",
        work_dir=Path("/tmp"), log_level="INFO",
        qa_default_enabled_orgs=default_orgs, qa_default_mode=default_mode,
        exclude_repo_patterns=("client-x",),
    )


def test_is_excluded_matches_name_case_insensitive() -> None:
    assert is_excluded(_cfg(), "acme", "client-x-mirror")
    assert is_excluded(_cfg(), "acme", "Client-X-Thing")
    assert is_excluded(_cfg(), "someone", "my-client-x-portal")
    assert not is_excluded(_cfg(), "acme", "widgets")


def test_excluded_forced_off_even_when_enabled() -> None:
    # A repo TOML that explicitly enables QA is still blocked when excluded.
    ov = RepoOverride(qa=QAConfig(enabled=True, mode="fix"), qa_enabled_set=True, qa_mode_set=True)
    eff = resolve_qa(ov, _cfg(default_orgs=frozenset({"acme"})), "acme", "client-x-mirror")
    assert eff.enabled is False
    assert eff.mode == "report"


def test_org_default_enables_when_toml_silent() -> None:
    ov = RepoOverride()  # no [qa] block at all
    eff = resolve_qa(
        ov, _cfg(default_orgs=frozenset({"acme", "acme-labs"}), default_mode="fix"),
        "Acme", "widgets",
    )
    assert eff.enabled is True
    assert eff.mode == "fix"  # inherits the org default mode


def test_repo_optout_beats_org_default() -> None:
    ov = RepoOverride(qa=QAConfig(enabled=False), qa_enabled_set=True)
    eff = resolve_qa(ov, _cfg(default_orgs=frozenset({"acme"})), "acme", "widgets")
    assert eff.enabled is False


def test_explicit_mode_beats_org_default_mode() -> None:
    ov = RepoOverride(qa=QAConfig(enabled=True, mode="report"), qa_enabled_set=True, qa_mode_set=True)
    eff = resolve_qa(ov, _cfg(default_orgs=frozenset({"acme"}), default_mode="fix"), "acme", "x")
    assert eff.mode == "report"


def test_owner_not_in_default_orgs_stays_disabled() -> None:
    ov = RepoOverride()
    eff = resolve_qa(ov, _cfg(default_orgs=frozenset({"acme"})), "octocat", "some-repo")
    assert eff.enabled is False
