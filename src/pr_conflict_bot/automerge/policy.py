"""Merge eligibility: may the bot autonomously merge THIS repo's PRs?

This is the coarse, pre-flight gate (org / exclusions / opt-out / verify-gate / canary).
It is distinct from the per-PR merge bar in the orchestrator (no blocking finding,
verify green, GitHub says mergeable). A repo that fails here is still reviewed,
QA'd, conflict-resolved, and — on any real blocker — a human is notified; it just
never merges. Exclusions are re-checked here even though routing already
applies them."""

from __future__ import annotations

from dataclasses import dataclass

from ..config import Config, RepoOverride
from ..qa_policy import is_excluded
from ..verify import has_gate


@dataclass(frozen=True)
class Decision:
    can_merge: bool
    reason: str   # empty when can_merge; else a human-facing veto reason
    method: str   # resolved merge method (repo override > server default)


def resolve_automerge(override: RepoOverride, cfg: Config, owner: str, repo: str) -> Decision:
    method = override.merge_method or cfg.merge_method
    o = owner.lower()

    if o not in cfg.automerge_enabled_orgs:
        return Decision(False, "this organization is not enabled for autonomous merge", method)
    if is_excluded(cfg, owner, repo):
        return Decision(False, "this repo is excluded from automation (EXCLUDE_REPO_PATTERNS)", method)
    if not override.merge_enabled:
        return Decision(
            False, "autonomous merge is turned off for this repo ([merge] enabled = false)", method
        )
    eff_verify = cfg.verify if override.verify is None else override.verify
    if not has_gate(eff_verify):
        return Decision(
            False,
            "no verify gate is configured, so there is nothing to prove the change is safe to merge",
            method,
        )
    if cfg.automerge_canary_repos and f"{o}/{repo.lower()}" not in cfg.automerge_canary_repos:
        return Decision(
            False, "this repo is not in the autonomous-merge canary allowlist yet", method
        )
    return Decision(True, "", method)
