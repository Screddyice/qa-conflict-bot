"""Resolve the effective QA config for a repo, applying org defaults + repo exclusions.

QA enablement is tri-state: a repo's `.pr-conflict-bot.toml` can explicitly set
`[qa] enabled`/`mode` (wins), or stay silent and inherit the org default
(`QA_DEFAULT_ENABLED_ORGS` / `QA_DEFAULT_MODE`). Repos matching
`EXCLUDE_REPO_PATTERNS` are force-disabled regardless.
"""

from __future__ import annotations

from dataclasses import replace

from .config import Config, QAConfig, RepoOverride


def is_excluded(cfg: Config, owner: str, repo: str) -> bool:
    """True if an operator exclusion pattern appears in the owner or repo name.

    Case-insensitive. Excluded repos get no code-landing automation.
    """
    names = (owner.lower(), repo.lower())
    return any(p in name for p in cfg.exclude_repo_patterns for name in names)


def resolve_qa(override: RepoOverride, cfg: Config, owner: str, repo: str) -> QAConfig:
    """Effective QAConfig after precedence: exclusion force-off > repo TOML > org default.

    - excluded: always disabled, mode forced to "report" (belt-and-suspenders; nothing
      should run, but if a caller ignores `enabled` it still won't fix-mode).
    - enabled: repo's explicit value if it set one, else owner ∈ org default set.
    - mode: repo's explicit value if it set one, else the org default mode.
    """
    if is_excluded(cfg, owner, repo):
        return replace(override.qa, enabled=False, mode="report")

    enabled = override.qa.enabled if override.qa_enabled_set else (
        owner.lower() in cfg.qa_default_enabled_orgs
    )
    mode = override.qa.mode if override.qa_mode_set else cfg.qa_default_mode
    return replace(override.qa, enabled=enabled, mode=mode)
