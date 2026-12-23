"""Configuration loaded from environment variables and per-repo TOML overrides."""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class GitHubAppConfig:
    app_id: int
    private_key_pem: str
    webhook_secret: str
    bot_login: str  # e.g. "pr-conflict-bot[bot]" — used to filter self-triggered events


@dataclass(frozen=True)
class LLMConfig:
    """LLM backend used to resolve a single conflicted file.

    Two backends supported. Both are billed-as-subscription, not per-token API.
    - "claude": Claude Code CLI in headless mode (`claude -p`). Auth via
      CLAUDE_CODE_OAUTH_TOKEN (generated on a desktop with `claude setup-token`).
      Charges against your Claude Pro/Max subscription.
    - "codex": OpenAI Codex CLI (`codex exec`). Auth via `codex login` on
      the host. Charges against your ChatGPT Plus/Pro subscription.
    """
    backend: str = "claude"
    fallback_backends: tuple[str, ...] = ()
    """Ordered backups tried when the primary fails *transiently* (timeout/auth),
    e.g. ("codex",). Env `LLM_FALLBACK_BACKENDS` (comma list). Must be authed on the
    host to engage. A genuine content error is NOT retried on a fallback."""
    binary: str = ""  # empty → default ("claude" or "codex")
    extra_args: tuple[str, ...] = ()
    # claude backend only
    oauth_token: str = ""
    # codex backend only
    sandbox: str = "workspace-write"
    # hermes backend only (review-only, no file edits)
    hermes_ssh_target: str = ""
    hermes_ssh_key: str = ""
    """SSH shim to the Hermes box for the review-only `hermes` backend (env
    `HERMES_SSH_TARGET` / `HERMES_SSH_KEY`). The key is forced-command-locked on the
    Hermes host to a single codex one-shot; the bot pipes the prompt on stdin and
    reads the model's text. The bot never refreshes the codex token — Hermes's
    codex-keepalive does — so there is no refresh-token-reuse collision. Used for
    read-only QA review only; never for conflict-resolution / auto-fix."""

    def resolved_binary(self, backend: str | None = None) -> str:
        b = backend or self.backend
        # An explicit LLM_BIN override applies only to the configured primary;
        # fallback backends resolve to their own default binary name.
        if self.binary and b == self.backend:
            return self.binary
        return "claude" if b == "claude" else "codex"


@dataclass(frozen=True)
class VerifyConfig:
    """Commands to run as the verify gate. Empty string disables that step."""
    lint: str = ""
    typecheck: str = ""
    test: str = ""
    timeout_seconds: int = 600


@dataclass(frozen=True)
class QAConfig:
    """Per-repo QA-mode settings from the `[qa]` table of .pr-conflict-bot.toml.

    QA is opt-in: `enabled` defaults to False so no repo runs QA until it asks.
    `mode = "fix"` is reserved for M4 and hard-blocked on excluded repos.
    """
    enabled: bool = False
    mode: str = "report"            # "report" | "fix"
    tier: str = "standard"          # "quick" | "standard" | "exhaustive"
    lens: tuple[str, ...] = ("functional",)
    url: str = ""                   # start-command fallback target
    start: str = ""                 # command to serve the app
    build: str = ""                 # optional pre-start build command


@dataclass(frozen=True)
class BotIdentity:
    git_name: str = "PR Conflict Bot"
    git_email: str = "pr-conflict-bot@users.noreply.github.com"


@dataclass(frozen=True)
class Config:
    github: GitHubAppConfig
    llm: LLMConfig
    verify: VerifyConfig
    identity: BotIdentity
    listen_host: str
    listen_port: int
    webhook_path: str  # e.g. "/hooks/github" or "/prbot/hooks/github" for path-based routing
    work_dir: Path
    log_level: str
    require_repo_config: bool = False
    """If True, abort with a comment when the effective verify gate has no non-empty
    step (no lint, no typecheck, no test). This forces every repo to either ship a
    `.pr-conflict-bot.toml` with verify commands or opt out via `enabled = false`,
    so the bot can never push an unverified resolution."""
    default_skip_paths: tuple[str, ...] = ()
    """Glob patterns applied as the default `skip_paths` when a repo has no
    `.pr-conflict-bot.toml`. Lets you ship org-wide lockfile/migration skips
    without dropping a TOML in every repo."""
    default_max_files_per_pr: int = 50
    """Default `max_files_per_pr` when a repo has no `.pr-conflict-bot.toml`."""
    allow_orgs: frozenset[str] = field(default_factory=frozenset)
    deny_orgs: frozenset[str] = field(default_factory=frozenset)
    """Owners (lower-cased) the bot must never act on (env `DENY_ORGS`). Checked
    before `allow_orgs`, so a deny entry always wins."""
    exclude_repo_patterns: tuple[str, ...] = ()
    """Substrings (lower-cased, env `EXCLUDE_REPO_PATTERNS`) matched against the
    owner and repo name. A match force-disables QA, fix mode and auto-merge for
    that repo whatever its TOML says (see qa_policy.is_excluded)."""
    allow_users: frozenset[str] = field(default_factory=frozenset)
    """If non-empty, only PRs whose author's GitHub login is in this set
    will be handled. Comparison is case-insensitive (logins normalized to
    lower-case at load time). Empty set means "no user filter" — all PRs
    pass this gate. Useful when the App is installed org-wide but should
    only act on a specific operator's PRs."""
    linear_tokens: dict[str, str] = field(default_factory=dict)
    """Map of GitHub owner (lower-cased) -> Linear API token, parsed from the
    `LINEAR_TOKENS` env var (JSON object). When QA finds issues on a PR whose
    owner has a token here, it also posts the findings to that PR's Linear issue.
    Owners absent from the map (e.g. repos with no Linear) are silently skipped.
    Kept out of the repo TOML on purpose — these are secrets, server-side only."""
    qa_default_enabled_orgs: frozenset[str] = field(default_factory=frozenset)
    """Owners (lower-cased) where QA is ON by default — a repo with no `[qa]
    enabled` key inherits enabled=true. Env `QA_DEFAULT_ENABLED_ORGS`. A repo can
    still opt out with `[qa] enabled = false`. Repos matching
    `EXCLUDE_REPO_PATTERNS` stay off regardless (see qa_policy.is_excluded)."""
    qa_default_mode: str = "report"
    """Default QA mode for org-default-enabled repos when the repo TOML doesn't
    set `[qa] mode`. Env `QA_DEFAULT_MODE`. Code-default is the safe "report";
    set to "fix" server-side to turn on org-wide auto-fix PRs."""
    alert_slack_webhook_url: str | None = None
    """Slack incoming-webhook URL for ops alerts (env `ALERT_SLACK_WEBHOOK_URL`).
    Alerts fire only on the ok->fail transition of a subsystem (e.g. the LLM
    resolve step) and once on recovery — never per failing job. Unset = no
    alerting, behavior otherwise unchanged."""
    alert_slack_bot_token: str | None = None
    alert_slack_channel: str | None = None
    """Bot-token alternative to the webhook (env `ALERT_SLACK_BOT_TOKEN` +
    `ALERT_SLACK_CHANNEL`): posts via chat.postMessage; channel may be a channel
    ID or a user ID (DM). Webhook wins if both transports are set. Both vars are
    required together — half a pair disables alerting with a warning."""
    ops_activity_slack_channel: str | None = None
    """Channel for concise per-PR terminal outcome notifications (env
    `OPS_ACTIVITY_SLACK_CHANNEL`). Uses `ALERT_SLACK_BOT_TOKEN` for delivery.
    Unset disables activity notifications without affecting failure alerts."""
    automerge_enabled_orgs: frozenset[str] = field(default_factory=frozenset)
    """Owners (lower-cased) where the autonomous review→merge→notify pipeline is
    active (env `AUTOMERGE_ENABLED_ORGS`, comma list). DEFAULT EMPTY = OFF: this is
    autonomous-merge authority, so it stays disabled until an operator explicitly
    arms it (e.g. `AUTOMERGE_ENABLED_ORGS=your-org`). PRs in these
    orgs route to the automerge pipeline instead of the legacy conflict+QA workers;
    repos matching `EXCLUDE_REPO_PATTERNS` are force-excluded (see qa_policy)."""
    automerge_canary_repos: frozenset[str] = field(default_factory=frozenset)
    """`owner/repo` allowlist (lower-cased) for the staged rollout (env
    `AUTOMERGE_CANARY_REPOS`). While non-empty it is a TRUE canary: ONLY these
    repos route to the automerge pipeline at all — every other repo in an enabled
    org keeps the proven legacy conflict+QA path untouched. Empty = the whole
    enabled org routes to automerge (clear it only once the canary is proven)."""
    merge_method: str = "squash"
    """Default merge method (env `MERGE_METHOD`): merge | squash | rebase. A repo
    can override via `[merge] method` in .pr-conflict-bot.toml."""
    notify_roster_json: str = ""
    """The team roster as a JSON array (env `NOTIFY_ROSTER`): rows of
    {github_login, name, email, slack_user_id?}. Empty disables people-notifications."""
    composio_api_key: str | None = None
    composio_user_id: str | None = None
    """Composio credentials for the Gmail send tool (env `COMPOSIO_API_KEY` /
    `COMPOSIO_USER_ID`). Used only for the one-shot reminder after a
    human-review handoff has remained open for 48 hours. Absent = reminders disabled."""
    llm_timeout: int = 300
    """Seconds an LLM subprocess (resolve/complete) may run before it's killed and
    treated as a transient failure (env `LLM_TIMEOUT`). Raise it for slow repos, or rely on the backend fallback."""
    confidence_max_hunks: int = 5
    confidence_max_hunk_lines: int = 40
    confidence_max_files: int = 3
    """Structural confidence bounds for a conflict resolution (env
    `CONFIDENCE_MAX_HUNKS` / `CONFIDENCE_MAX_HUNK_LINES` / `CONFIDENCE_MAX_FILES`).
    Exceeding any one marks the resolution low-confidence; on the automerge path a
    low-confidence resolution with no verify gate is handed to a human instead of
    pushed. 0 disables a check. See automerge/confidence.py."""
    linear_ops_team_id: str = ""
    linear_ops_assignees: tuple[str, ...] = ()
    """Linear team id + candidate assignee user ids (env `LINEAR_OPS_TEAM_ID` /
    `LINEAR_OPS_ASSIGNEES` comma list) for the backend-down escalation task. When
    set, a Codex-backend outage opens one Linear issue on that team assigned to the
    first assignee. Empty = Slack-only escalation."""
    linear_ops_owner: str = ""
    """Owner whose `LINEAR_TOKENS` entry opens that issue (env `LINEAR_OPS_OWNER`).
    Unset falls back to the only configured token; with several, no issue opens."""

    def linear_ops_token(self) -> str | None:
        if self.linear_ops_owner:
            return self.linear_tokens.get(self.linear_ops_owner)
        if len(self.linear_tokens) == 1:
            return next(iter(self.linear_tokens.values()))
        return None


def _required(key: str) -> str:
    val = os.environ.get(key)
    if not val:
        raise ConfigError(f"Required environment variable {key} is not set")
    return val


def _parse_linear_tokens(raw: str) -> dict[str, str]:
    """Parse the LINEAR_TOKENS env (JSON owner->token). Returns {} on empty or
    malformed input — a bad value disables Linear posting, never crashes boot."""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k).lower(): str(v) for k, v in data.items() if v}


def _read_private_key(path_or_inline: str) -> str:
    if path_or_inline.lstrip().startswith("-----BEGIN"):
        return path_or_inline
    p = Path(path_or_inline).expanduser()
    if not p.is_file():
        raise ConfigError(f"GITHUB_APP_PRIVATE_KEY does not point to a file: {p}")
    return p.read_text()


def load_from_env() -> Config:
    return Config(
        github=GitHubAppConfig(
            app_id=int(_required("GITHUB_APP_ID")),
            private_key_pem=_read_private_key(_required("GITHUB_APP_PRIVATE_KEY")),
            webhook_secret=_required("GITHUB_WEBHOOK_SECRET"),
            bot_login=_required("GITHUB_BOT_LOGIN"),
        ),
        llm=LLMConfig(
            backend=os.environ.get("LLM_BACKEND", "claude").lower(),
            fallback_backends=tuple(
                b.strip().lower()
                for b in os.environ.get("LLM_FALLBACK_BACKENDS", "").split(",")
                if b.strip()
            ),
            binary=os.environ.get("LLM_BIN", ""),
            extra_args=tuple(
                a for a in os.environ.get("LLM_EXTRA_ARGS", "").split() if a
            ),
            oauth_token=os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", ""),
            sandbox=os.environ.get("CODEX_SANDBOX", "workspace-write"),
            hermes_ssh_target=os.environ.get("HERMES_SSH_TARGET", ""),
            hermes_ssh_key=os.environ.get("HERMES_SSH_KEY", ""),
        ),
        verify=VerifyConfig(
            lint=os.environ.get("VERIFY_LINT", ""),
            typecheck=os.environ.get("VERIFY_TYPECHECK", ""),
            test=os.environ.get("VERIFY_TEST", ""),
            timeout_seconds=int(os.environ.get("VERIFY_TIMEOUT", "600")),
        ),
        identity=BotIdentity(
            git_name=os.environ.get("BOT_GIT_NAME", "PR Conflict Bot"),
            git_email=os.environ.get(
                "BOT_GIT_EMAIL", "pr-conflict-bot@users.noreply.github.com"
            ),
        ),
        listen_host=os.environ.get("LISTEN_HOST", "127.0.0.1"),
        listen_port=int(os.environ.get("LISTEN_PORT", "8081")),
        webhook_path=os.environ.get("WEBHOOK_PATH", "/hooks/github"),
        work_dir=Path(os.environ.get("WORK_DIR", "/var/lib/pr-conflict-bot/work")).expanduser(),
        log_level=os.environ.get("LOG_LEVEL", "INFO"),
        require_repo_config=os.environ.get("REQUIRE_REPO_CONFIG", "false").lower()
        in ("1", "true", "yes"),
        default_skip_paths=tuple(
            p.strip() for p in os.environ.get("DEFAULT_SKIP_PATHS", "").split(",") if p.strip()
        ),
        default_max_files_per_pr=int(os.environ.get("DEFAULT_MAX_FILES_PER_PR", "50")),
        allow_orgs=frozenset(
            o.strip().lower()
            for o in os.environ.get("ALLOW_ORGS", "").split(",")
            if o.strip()
        ),
        deny_orgs=frozenset(
            o.strip().lower()
            for o in os.environ.get("DENY_ORGS", "").split(",")
            if o.strip()
        ),
        exclude_repo_patterns=tuple(
            p.strip().lower()
            for p in os.environ.get("EXCLUDE_REPO_PATTERNS", "").split(",")
            if p.strip()
        ),
        allow_users=frozenset(
            u.strip().lower()
            for u in os.environ.get("ALLOW_USERS", "").split(",")
            if u.strip()
        ),
        linear_tokens=_parse_linear_tokens(os.environ.get("LINEAR_TOKENS", "")),
        qa_default_enabled_orgs=frozenset(
            o.strip().lower()
            for o in os.environ.get("QA_DEFAULT_ENABLED_ORGS", "").split(",")
            if o.strip()
        ),
        qa_default_mode=os.environ.get("QA_DEFAULT_MODE", "report"),
        alert_slack_webhook_url=os.environ.get("ALERT_SLACK_WEBHOOK_URL") or None,
        alert_slack_bot_token=os.environ.get("ALERT_SLACK_BOT_TOKEN") or None,
        alert_slack_channel=os.environ.get("ALERT_SLACK_CHANNEL") or None,
        ops_activity_slack_channel=os.environ.get("OPS_ACTIVITY_SLACK_CHANNEL") or None,
        automerge_enabled_orgs=frozenset(
            o.strip().lower()
            for o in os.environ.get("AUTOMERGE_ENABLED_ORGS", "").split(",")
            if o.strip()
        ),
        automerge_canary_repos=frozenset(
            r.strip().lower()
            for r in os.environ.get("AUTOMERGE_CANARY_REPOS", "").split(",")
            if r.strip()
        ),
        merge_method=os.environ.get("MERGE_METHOD", "squash"),
        notify_roster_json=os.environ.get("NOTIFY_ROSTER", ""),
        composio_api_key=os.environ.get("COMPOSIO_API_KEY") or None,
        composio_user_id=os.environ.get("COMPOSIO_USER_ID") or None,
        llm_timeout=int(os.environ.get("LLM_TIMEOUT", "300")),
        confidence_max_hunks=int(os.environ.get("CONFIDENCE_MAX_HUNKS", "5")),
        confidence_max_hunk_lines=int(os.environ.get("CONFIDENCE_MAX_HUNK_LINES", "40")),
        confidence_max_files=int(os.environ.get("CONFIDENCE_MAX_FILES", "3")),
        linear_ops_team_id=os.environ.get("LINEAR_OPS_TEAM_ID", ""),
        linear_ops_owner=os.environ.get("LINEAR_OPS_OWNER", "").strip().lower(),
        linear_ops_assignees=tuple(
            a.strip() for a in os.environ.get("LINEAR_OPS_ASSIGNEES", "").split(",") if a.strip()
        ),
    )


@dataclass(frozen=True)
class RepoOverride:
    """Per-repo overrides loaded from .pr-conflict-bot.toml in the target repo."""
    verify: VerifyConfig | None = None
    skip_paths: tuple[str, ...] = ()
    max_files_per_pr: int = 50
    enabled: bool = True
    qa: QAConfig = field(default_factory=QAConfig)
    qa_enabled_set: bool = False
    """True if the repo's TOML explicitly set `[qa] enabled`. Lets the resolver
    distinguish "repo said false" (opt-out, wins) from "repo silent" (inherit the
    org default)."""
    qa_mode_set: bool = False
    """True if the repo's TOML explicitly set `[qa] mode` (else inherit org default)."""
    merge_enabled: bool = True
    """`[merge] enabled` — a per-repo opt-OUT of autonomous merge (default on for
    enabled orgs). A merge opt-out is independent of the QA opt-out: the pipeline
    still reviews, QA's, resolves conflicts, and notifies; it just won't merge."""
    merge_method: str | None = None
    """`[merge] method` (merge | squash | rebase) — overrides the server default
    for this repo. Must be a method the repo actually allows or GitHub rejects it."""


def load_repo_override(
    repo_root: Path,
    *,
    default_skip_paths: tuple[str, ...] = (),
    default_max_files_per_pr: int = 50,
) -> RepoOverride:
    """Load `.pr-conflict-bot.toml` if present, falling back to env-level defaults.

    The defaults let the operator ship org-wide skip_paths / max_files without
    needing a TOML in every repo.
    """
    cfg_path = repo_root / ".pr-conflict-bot.toml"
    if not cfg_path.is_file():
        return RepoOverride(
            skip_paths=default_skip_paths,
            max_files_per_pr=default_max_files_per_pr,
        )
    data = tomllib.loads(cfg_path.read_text())
    v = data.get("verify", {})
    verify = VerifyConfig(
        lint=v.get("lint", ""),
        typecheck=v.get("typecheck", ""),
        test=v.get("test", ""),
        timeout_seconds=int(v.get("timeout_seconds", 600)),
    ) if v else None
    behavior = data.get("behavior", {})
    q = data.get("qa", {})
    # Always construct QAConfig; `enabled=False` (not None) is the opt-out sentinel,
    # unlike `verify` which is None when its section is absent.
    qa = QAConfig(
        enabled=bool(q.get("enabled", False)),
        mode=str(q.get("mode", "report")),  # "report" | "fix" — validated at QA-run time, not here
        tier=str(q.get("tier", "standard")),
        lens=tuple(str(s) for s in q.get("lens", ["functional"])),
        url=str(q.get("url", "")),
        start=str(q.get("start", "")),
        build=str(q.get("build", "")),
    )
    # Repo TOML wins; env-defaults fill in only what's missing.
    skip_paths = behavior.get("skip_paths")
    max_files = behavior.get("max_files_per_pr")
    m = data.get("merge", {})
    return RepoOverride(
        verify=verify,
        skip_paths=tuple(skip_paths) if skip_paths is not None else default_skip_paths,
        max_files_per_pr=int(max_files) if max_files is not None else default_max_files_per_pr,
        enabled=bool(behavior.get("enabled", True)),
        qa=qa,
        qa_enabled_set="enabled" in q,
        qa_mode_set="mode" in q,
        merge_enabled=bool(m.get("enabled", True)),
        merge_method=str(m["method"]) if "method" in m else None,
    )
