"""Merge eligibility matrix: org / excluded / opt-out / verify-gate / canary."""

from __future__ import annotations

from pathlib import Path

from pr_conflict_bot.automerge.policy import resolve_automerge
from pr_conflict_bot.config import (
    BotIdentity,
    Config,
    GitHubAppConfig,
    LLMConfig,
    RepoOverride,
    VerifyConfig,
)


def _cfg(
    *,
    enabled_orgs: frozenset[str] = frozenset({"acme"}),
    canary: frozenset[str] = frozenset(),
    gate: bool = True,
    method: str = "squash",
) -> Config:
    return Config(
        github=GitHubAppConfig(app_id=1, private_key_pem="x", webhook_secret="s", bot_login="b[bot]"),
        llm=LLMConfig(),
        verify=VerifyConfig(test="pytest") if gate else VerifyConfig(),
        identity=BotIdentity(),
        listen_host="127.0.0.1", listen_port=8081, webhook_path="/hooks/github",
        work_dir=Path("/tmp"), log_level="INFO",
        automerge_enabled_orgs=enabled_orgs, automerge_canary_repos=canary, merge_method=method,
        exclude_repo_patterns=("client-x",),
    )


def test_eligible_repo_can_merge() -> None:
    d = resolve_automerge(RepoOverride(), _cfg(), "acme", "widgets")
    assert d.can_merge and d.reason == "" and d.method == "squash"


def test_org_not_enabled_vetoes() -> None:
    d = resolve_automerge(RepoOverride(), _cfg(), "octocat", "gadgets")
    assert not d.can_merge and "organization" in d.reason


def test_excluded_vetoes_even_in_enabled_org() -> None:
    d = resolve_automerge(RepoOverride(), _cfg(), "acme", "client-x-mirror")
    assert not d.can_merge and "excluded" in d.reason


def test_merge_opt_out_vetoes() -> None:
    d = resolve_automerge(RepoOverride(merge_enabled=False), _cfg(), "acme", "widgets")
    assert not d.can_merge and "turned off" in d.reason


def test_no_verify_gate_vetoes() -> None:
    d = resolve_automerge(RepoOverride(), _cfg(gate=False), "acme", "widgets")
    assert not d.can_merge and "verify gate" in d.reason


def test_repo_verify_override_provides_gate() -> None:
    # Server env has no gate, but the repo's own [verify] supplies one.
    ov = RepoOverride(verify=VerifyConfig(test="pytest"))
    d = resolve_automerge(ov, _cfg(gate=False), "acme", "widgets")
    assert d.can_merge


def test_canary_allowlist_restricts_then_permits() -> None:
    cfg = _cfg(canary=frozenset({"acme/canary-repo"}))
    assert not resolve_automerge(RepoOverride(), cfg, "acme", "widgets").can_merge
    assert resolve_automerge(RepoOverride(), cfg, "acme", "canary-repo").can_merge


def test_repo_method_override_wins() -> None:
    d = resolve_automerge(
        RepoOverride(merge_method="rebase"), _cfg(method="squash"), "acme", "widgets"
    )
    assert d.method == "rebase"
