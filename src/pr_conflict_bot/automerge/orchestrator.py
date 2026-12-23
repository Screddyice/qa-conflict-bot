"""The autonomous review → QA → test → conflict-resolve → merge → notify pipeline.

A single ordered flow where any step can veto, and every veto is a safe no-merge
that hands the PR to a human in Slack with the reason and findings. Merge is
guarded by the head SHA (a human push while we worked → 409 → abort, never merge
stale). Dependencies are injected via AutomergeDeps so the whole flow is testable
without real git, LLM, GitHub, or Slack; real wiring lives in
`default_deps`.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import aiohttp
import structlog

from .. import alerts, git_ops, llm, verify
from ..config import Config, RepoOverride, VerifyConfig, load_repo_override
from ..github_api import MergeResult
from ..linear import LinearClient
from ..notify import slack as slack_mod
from ..notify.reminders import ReminderStore, ReviewReminder
from ..notify.resolve import resolve_reviewers
from ..notify.roster import Member, Roster
from ..orchestrator import _path_skipped, _resolve_one_file
from ..qa import methodology
from ..qa.report import Finding
from ..server import PRJob
from ..verify import has_gate
from .confidence import (
    Confidence,
    ConfidenceThresholds,
    FileConflictStats,
    assess,
    stats_from_conflicted_text,
)
from .policy import resolve_automerge
from .render import AutomergePR, review_request

# A resolution is confident until a structural signal says otherwise; the default
# keeps existing ConflictResult callers (and the clean-merge path) confident.
_CONFIDENT = Confidence(ok=True, reason="")

log = structlog.get_logger()

# Severities that block a merge. Only "low"/cosmetic may remain after auto-fix.
BLOCKING: frozenset[str] = frozenset({"critical", "high", "medium"})

# Shared with the QA/conflict flows: every terminal branch stamps the reviewed
# head SHA so a redelivered webhook for the same commit is a no-op. A repo routes
# to EITHER the automerge pipeline OR the legacy workers, never both, so sharing
# the marker prefix is safe.
_REVIEW_MARKER_PREFIX = "qa-conflict-bot:reviewed="


def _review_marker(sha: str) -> str:
    return f"\n\n<!-- {_REVIEW_MARKER_PREFIX}{sha} -->"


def _already_reviewed(comment_bodies: list[str], sha: str) -> bool:
    needle = f"{_REVIEW_MARKER_PREFIX}{sha}"
    return any(needle in body for body in comment_bodies)


def _blocking(findings: Sequence[Finding]) -> list[Finding]:
    return [f for f in findings if f.severity.lower() in BLOCKING]


def _is_stale_push(err: str) -> bool:
    """A force-with-lease rejection because the remote head moved (a human pushed
    while we worked). Transient — the human's push re-triggers the pipeline. As
    opposed to a permission/fork denial, which needs a human and should veto."""
    e = err.lower()
    return "stale info" in e or "[rejected]" in e or "fetch first" in e or "non-fast-forward" in e


# --- injected dependency contracts ------------------------------------------


class _GH(Protocol):
    async def clone_url(self, installation_id: int, owner: str, repo: str) -> str: ...
    async def get_pr(
        self, installation_id: int, owner: str, repo: str, pr_number: int
    ) -> dict[str, Any]: ...
    async def list_self_comment_bodies(
        self, installation_id: int, owner: str, repo: str, pr_number: int
    ) -> list[str]: ...
    async def post_issue_comment(
        self, installation_id: int, owner: str, repo: str, pr_number: int, body: str
    ) -> None: ...
    async def list_push_collaborators(
        self, installation_id: int, owner: str, repo: str
    ) -> list[str]: ...
    async def approve_pr(
        self, installation_id: int, owner: str, repo: str, pr_number: int, body: str
    ) -> None: ...
    async def merge_pr(
        self, installation_id: int, owner: str, repo: str, pr_number: int,
        *, method: str, sha: str, commit_title: str = ..., commit_message: str = ...,
    ) -> MergeResult: ...


@dataclass(frozen=True)
class ConflictResult:
    """Outcome of the conflict-resolution step. `head_sha` is the working tree's
    HEAD after any resolution commit (equals the original head when there were no
    conflicts). `confidence` is a structural read of how hard the conflict was —
    a low-confidence resolution with no verify gate is handed to a human."""
    had_conflicts: bool
    resolved: bool
    verify_passed: bool
    head_sha: str
    detail: str
    confidence: Confidence = _CONFIDENT


@dataclass(frozen=True)
class QAResult:
    findings: list[Finding]
    verify_passed: bool
    detail: str


@dataclass(frozen=True)
class FixResult:
    changed: bool
    verify_passed: bool
    remaining_findings: list[Finding]
    head_sha: str
    detail: str


CloneFn = Callable[[PRJob, Config, _GH], Awaitable[Path]]
LoadOverrideFn = Callable[[Path], RepoOverride]
ResolveConflictsFn = Callable[[PRJob, Config, RepoOverride, Path], Awaitable[ConflictResult]]
QAReviewFn = Callable[[PRJob, Config, RepoOverride, Path], Awaitable[QAResult]]
RunAutofixFn = Callable[[PRJob, Config, RepoOverride, Path, list[Finding]], Awaitable[FixResult]]
LocalHeadFn = Callable[[Path], Awaitable[str]]
# (repo_dir, branch, expected_remote_sha) -> pushed head sha; raises git_ops.GitError
PushHeadFn = Callable[[Path, str, str], Awaitable[str]]
CleanupFn = Callable[[Path], Awaitable[None]]
DmFn = Callable[[Member, str], Awaitable[bool]]
SlackIdFn = Callable[[Member], Awaitable[str | None]]
ScheduleReminderFn = Callable[[ReviewReminder], Awaitable[None]]
CancelReminderFn = Callable[[str, str, int], Awaitable[None]]
SleepFn = Callable[[float], Awaitable[None]]


def _noop_alerter() -> alerts.Alerter:
    return alerts.Alerter(Path("/dev/null"), None)  # send=None → all calls are no-ops


@dataclass
class AutomergeDeps:
    clone: CloneFn
    load_override: LoadOverrideFn
    resolve_conflicts: ResolveConflictsFn
    qa_review: QAReviewFn
    run_autofix: RunAutofixFn
    local_head: LocalHeadFn
    push_head: PushHeadFn
    cleanup: CleanupFn
    roster: Roster
    dm: DmFn
    slack_id: SlackIdFn
    schedule_reminder: ScheduleReminderFn
    cancel_reminder: CancelReminderFn
    alerter: alerts.Alerter = field(default_factory=_noop_alerter)
    ops_notify: alerts.SendFn | None = None
    sleep: SleepFn = asyncio.sleep
    merge_attempts: int = 3
    merge_backoff: float = 2.0


# --- rendering helpers ------------------------------------------------------


def _pr_ref(job: PRJob, pr: dict[str, Any], roster: Roster) -> AutomergePR:
    author_login = (pr.get("user") or {}).get("login", "")
    member = roster.by_login(author_login)
    author_name = member.name if member else (author_login or "the author")
    url = pr.get("html_url") or f"https://github.com/{job.owner}/{job.repo}/pull/{job.pr_number}"
    return AutomergePR(
        repo_full_name=f"{job.owner}/{job.repo}",
        number=job.pr_number,
        title=str(pr.get("title", "")),
        author_name=author_name,
        url=url,
    )


def _approval_body(findings: Sequence[Finding]) -> str:
    n = len(findings)
    tail = "no blocking findings remain" if n == 0 else f"{n} non-blocking note(s) remain"
    return (
        "PR Conflict Bot reviewed this PR, ran the QA protocol and the verify gate "
        f"(all green), and {tail}. Approving and merging autonomously."
    )


def _veto_comment(reason: str, findings: Sequence[Finding]) -> str:
    lines = [
        "**PR Conflict Bot**: this PR needs a human; the agent did not merge it.",
        "",
        f"Reason: {reason}",
    ]
    blocking = _blocking(findings)
    if blocking:
        lines += ["", f"**Blocking findings ({len(blocking)}):**"]
        lines += [f"- **[{f.severity}]** {f.title} — {f.detail}" for f in blocking]
    lines += ["", "A reviewer has been notified. Please review, then merge or push a fix."]
    return "\n".join(lines)


async def _post_terminal_comment(gh: _GH, job: PRJob, body: str) -> None:
    """Post a PR comment stamped with the reviewed head SHA (idempotency marker)."""
    await gh.post_issue_comment(
        job.installation_id, job.owner, job.repo, job.pr_number,
        body + _review_marker(job.pr_head_sha),
    )


async def _notify_ops(deps: AutomergeDeps, text: str, L: Any) -> None:
    """Best-effort concise activity notification; never changes PR outcomes."""
    if deps.ops_notify is None:
        return
    try:
        await deps.ops_notify(text)
    except Exception:
        L.warning("ops activity notification failed", exc_info=True)


# --- notification delivery --------------------------------------------------


async def _notify_reviewers_veto(
    job: PRJob, deps: AutomergeDeps, reviewers: Sequence[Member],
    pr_ref: AutomergePR, reason: str, findings: Sequence[Finding], L: Any,
) -> None:
    """DM the eligible reviewer pool for a veto, best-effort per person."""
    slack_text = review_request(pr_ref, reason, findings)
    any_delivery_failed = False
    for reviewer in reviewers:
        # Slack-id resolution for the channel mention updates the roster. Use
        # that refreshed member for the DM so we do not repeat the Slack lookup.
        refreshed = deps.roster.by_login(reviewer.github_login) or reviewer
        dm_ok = await deps.dm(refreshed, slack_text)
        if not dm_ok:
            any_delivery_failed = True
            L.warning("veto notify: Slack DM failed", reviewer=reviewer.github_login)
    if any_delivery_failed:
        await deps.alerter.record_failure(
            "notify_transport",
            "PR Conflict Bot could not reach a reviewer in Slack "
            f"({job.owner}/{job.repo}#{job.pr_number}). Alerting once until recovery.",
        )
    else:
        await deps.alerter.record_success("notify_transport")
    L.info("veto notified", reviewers=len(reviewers))


async def _veto(
    job: PRJob, gh: _GH, deps: AutomergeDeps, pr: dict[str, Any], pr_ref: AutomergePR,
    reason: str, findings: Sequence[Finding], L: Any,
) -> None:
    """Terminal no-merge: comment, tag stakeholders in ops, and DM reviewers."""
    await _post_terminal_comment(gh, job, _veto_comment(reason, findings))
    reviewers: list[Member] = []
    if len(deps.roster):
        author_login = (pr.get("user") or {}).get("login", "")
        try:
            collaborators = await gh.list_push_collaborators(
                job.installation_id, job.owner, job.repo
            )
            reviewers = resolve_reviewers(collaborators, deps.roster, author_login)
        except Exception:
            L.warning("veto notify: could not list collaborators", exc_info=True)
    mentions: list[str] = []
    for reviewer in reviewers:
        try:
            user_id = await deps.slack_id(reviewer)
        except Exception:
            L.warning("veto notify: Slack id resolution failed", reviewer=reviewer.github_login)
            continue
        if user_id:
            mentions.append(f"<@{user_id}>")
    concise_reason = " ".join(reason.split())[:160].rstrip(".")
    reviewer_text = f" Reviewers: {' '.join(mentions)}" if mentions else ""
    await _notify_ops(
        deps,
        f":warning: PR Conflict Bot needs human review for {pr_ref.repo_full_name}#{pr_ref.number}: "
        f"{concise_reason}.{reviewer_text} {pr_ref.url}",
        L,
    )
    if reviewers:
        try:
            await deps.schedule_reminder(ReviewReminder(
                installation_id=job.installation_id,
                owner=job.owner,
                repo=job.repo,
                pr_number=job.pr_number,
                title=pr_ref.title,
                url=pr_ref.url,
                reason=reason,
                due_at=0,
                recipients=list(reviewers),
            ))
        except Exception:
            L.warning("veto notify: could not schedule 48-hour reminder", exc_info=True)
        await _notify_reviewers_veto(job, deps, reviewers, pr_ref, reason, findings, L)
    else:
        L.info("veto notify: no eligible reviewers in roster")


# --- the pipeline -----------------------------------------------------------


async def process_automerge_job(job: PRJob, cfg: Config, gh: _GH, deps: AutomergeDeps) -> None:
    L = log.bind(
        delivery=job.delivery_id, owner=job.owner, repo=job.repo, pr=job.pr_number, flow="automerge"
    )
    repo_dir: Path | None = None
    pr: dict[str, Any] | None = None
    pr_ref: AutomergePR | None = None
    internal_error = False
    try:
        # 0 IDEMPOTENCY -----------------------------------------------------
        try:
            prior = await gh.list_self_comment_bodies(
                job.installation_id, job.owner, job.repo, job.pr_number
            )
            if _already_reviewed(prior, job.pr_head_sha):
                L.info("head sha already handled; skipping", sha=job.pr_head_sha[:8])
                return
        except Exception:
            L.warning("could not check prior comments; proceeding", exc_info=True)

        pr = await gh.get_pr(job.installation_id, job.owner, job.repo, job.pr_number)
        if pr.get("state") != "open" or pr.get("merged"):
            L.info("PR not open; skipping", state=pr.get("state"), merged=pr.get("merged"))
            return

        # 1 CLONE + 2 ELIGIBILITY ------------------------------------------
        repo_dir = await deps.clone(job, cfg, gh)
        override = deps.load_override(repo_dir)
        decision = resolve_automerge(override, cfg, job.owner, job.repo)
        pr_ref = _pr_ref(job, pr, deps.roster)

        # 3 CONFLICTS -------------------------------------------------------
        conflict = await deps.resolve_conflicts(job, cfg, override, repo_dir)
        if conflict.had_conflicts and not (conflict.resolved and conflict.verify_passed):
            reason = (
                f"the branch conflicts with {job.base_branch} and the bot could not safely "
                f"resolve it ({conflict.detail})"
                if not conflict.resolved
                else "the conflict was resolved but the verify gate then failed"
            )
            await _veto(job, gh, deps, pr, pr_ref, reason, [], L)
            return
        head_sha = conflict.head_sha

        # 3b LOW-CONFIDENCE HAND-OFF ---------------------------------------
        # The bot resolved the conflict, but if the conflict was structurally hard
        # AND there's no verify gate to catch a bad merge, don't silently push it —
        # hand it to a human. With a gate the gate is the safety net (C), so this
        # only fires on gateless repos.
        if conflict.had_conflicts and not conflict.confidence.ok and not has_gate(
            _effective_verify(cfg, override)
        ):
            await _veto(
                job, gh, deps, pr, pr_ref,
                "the bot resolved the conflict but isn't confident it's correct, and "
                f"this repo has no verify gate to catch a bad merge ({conflict.confidence.reason})",
                [], L,
            )
            return

        # 4 QA REVIEW -------------------------------------------------------
        qa = await deps.qa_review(job, cfg, override, repo_dir)
        findings = list(qa.findings)
        verify_passed = qa.verify_passed

        # 5 AUTO-FIX (only when pursuing a merge and a blocking finding exists) --
        if decision.can_merge and _blocking(findings):
            fix = await deps.run_autofix(job, cfg, override, repo_dir, findings)
            if fix.changed:
                findings = list(fix.remaining_findings)
                verify_passed = fix.verify_passed
                head_sha = fix.head_sha
                if not fix.verify_passed:
                    await _veto(
                        job, gh, deps, pr, pr_ref,
                        "the bot auto-fixed the findings but the verify gate then failed; "
                        "a human needs to take it", findings, L,
                    )
                    return

        # PUSH bot commits ONCE if HEAD moved -------------------------------
        merge_sha = job.pr_head_sha
        did_push = False
        if head_sha != job.pr_head_sha:
            try:
                merge_sha = await deps.push_head(repo_dir, job.pr_branch, job.pr_head_sha)
                did_push = True
                L.info("pushed bot commits", sha=merge_sha[:8])
            except git_ops.GitError as e:
                if _is_stale_push(str(e)):
                    L.info("push rejected: head moved; will retry on next event")
                    return  # transient — no marker, no ping
                await _veto(
                    job, gh, deps, pr, pr_ref,
                    "the bot could not update the PR branch (branch protection or a fork PR); "
                    "a human needs to take it", findings, L,
                )
                return

        # 6 MERGE BAR -------------------------------------------------------
        # A structurally ineligible repo stays silent when there is nothing to do.
        # If the agent pushed a resolution or found an issue, that is actionable:
        # explicitly hand it to a human instead of emitting an ambiguous status.
        if not decision.can_merge:
            if did_push:
                await _veto(
                    job, gh, deps, pr, pr_ref,
                    "PR Conflict Bot updated the branch, but this repo is not eligible for "
                    "autonomous merge; a human must review and merge it",
                    findings, L,
                )
            elif findings:
                await _veto(
                    job, gh, deps, pr, pr_ref,
                    f"the QA pass found {len(findings)} finding(s), and this repo is not "
                    "eligible for autonomous merge",
                    findings, L,
                )
            else:
                L.info("not auto-merge eligible and nothing actionable; staying silent")
            return
        if not verify_passed:
            await _veto(job, gh, deps, pr, pr_ref, "the verify gate is not passing", findings, L)
            return
        blocking = _blocking(findings)
        if blocking:
            await _veto(
                job, gh, deps, pr, pr_ref,
                f"{len(blocking)} blocking finding(s) remain after the auto-fix pass", blocking, L,
            )
            return

        # 7a PASS: approve + merge (bounded retry while GitHub computes mergeability) --
        await gh.approve_pr(
            job.installation_id, job.owner, job.repo, job.pr_number, _approval_body(findings)
        )
        result: MergeResult | None = None
        for attempt in range(deps.merge_attempts):
            result = await gh.merge_pr(
                job.installation_id, job.owner, job.repo, job.pr_number,
                method=decision.method, sha=merge_sha,
                commit_title=f"{pr.get('title', '')} (#{job.pr_number})",
            )
            if result.merged or result.stale:
                break
            # blocked: GitHub may still be computing mergeability → recheck + retry.
            if attempt + 1 < deps.merge_attempts:
                fresh = await gh.get_pr(job.installation_id, job.owner, job.repo, job.pr_number)
                if fresh.get("mergeable") is None:
                    await deps.sleep(deps.merge_backoff)
                    continue
            break
        assert result is not None

        if result.merged:
            try:
                await deps.cancel_reminder(job.owner, job.repo, job.pr_number)
            except Exception:
                L.warning("merged: could not cancel review reminder", exc_info=True)
            await deps.alerter.record_success("automerge")
            merged_sha = result.sha or merge_sha
            await _post_terminal_comment(
                gh, job,
                f"**PR Conflict Bot**: reviewed, QA'd, tested, and merged as "
                f"`{merged_sha[:12]}`. No action needed.",
            )
            concise_title = " ".join(pr_ref.title.split())[:80]
            await _notify_ops(
                deps,
                f":white_check_mark: PR Conflict Bot merged {pr_ref.repo_full_name}"
                f"#{pr_ref.number}: {concise_title} {pr_ref.url}",
                L,
            )
            L.info("merged", sha=merged_sha[:8])
            return
        if result.stale:
            L.info("merge stale: head moved; will retry on next event")
            return  # transient — no marker
        # blocked → hand to a human
        await deps.alerter.record_failure(
            "automerge",
            f"PR Conflict Bot: autonomous merge blocked on {job.owner}/{job.repo}"
            f"#{job.pr_number} — {result.reason}. Alerting once until recovery.",
        )
        await _veto(
            job, gh, deps, pr, pr_ref, f"GitHub would not merge it ({result.reason})", findings, L
        )

    except git_ops.BranchNotFound:
        L.info("skip: PR branch gone")
    except git_ops.StaleCloneHead:
        # Rapid successive pushes: the branch moved before our clone finished, so
        # the newer push's own job handles the current head. Silent transient — no
        # alert, no comment. (This is the clone-time twin of the stale-push race.)
        L.info("skip: PR head moved during clone; newer push re-triggers")
    except Exception as e:
        internal_error = True
        L.exception("automerge job failed")
        category = alerts.categorize(e)
        # A genuine crash mid-flow hands the PR to a human — a comment + best-effort
        # reviewer page, not just a silent ops line. Transient infra failures
        # (timeout/auth) stay retryable: no terminal marker, so a redelivery re-runs
        # (and once the backend chain lands they fall back before reaching here).
        transient = category in ("timeout", "auth failure")
        if not transient and pr is not None and pr_ref is not None:
            with contextlib.suppress(Exception):
                await _veto(
                    job, gh, deps, pr, pr_ref,
                    f"the bot hit an unexpected error and stopped ({category}); "
                    "a human needs to take it",
                    [], L,
                )
        with contextlib.suppress(Exception):
            await deps.alerter.record_failure(
                "automerge_internal",
                f"PR Conflict Bot: automerge pipeline errored ({category}) on "
                f"{job.owner}/{job.repo}#{job.pr_number}; details in journald.",
            )
    finally:
        # Re-arm the edge-triggered internal-error alert on any clean run (the alert
        # only ever sent on the first failure and never recovered — this is the fix).
        if not internal_error:
            with contextlib.suppress(Exception):
                await deps.alerter.record_success("automerge_internal")
        if repo_dir is not None:
            with contextlib.suppress(Exception):
                await deps.cleanup(repo_dir)


# --- default (real) wiring --------------------------------------------------


def _effective_verify(cfg: Config, override: RepoOverride) -> VerifyConfig:
    return override.verify or cfg.verify


async def _default_clone(job: PRJob, cfg: Config, gh: _GH) -> Path:
    clone_url = await gh.clone_url(job.installation_id, job.owner, job.repo)
    spec = git_ops.CloneSpec(
        clone_url=clone_url,
        pr_branch=job.pr_branch,
        base_branch=job.base_branch,
        pr_head_sha=job.pr_head_sha,
        work_dir=cfg.work_dir,
    )
    return await git_ops.clone_pr(
        spec, git_name=cfg.identity.git_name, git_email=cfg.identity.git_email
    )


async def _default_resolve_conflicts(
    job: PRJob, cfg: Config, override: RepoOverride, repo_dir: Path,
    *, on_event: llm.BackendEvent | None = None,
) -> ConflictResult:
    """Merge origin/base into the head; resolve each conflict with the LLM; commit
    the resolution and run the verify gate. No conflicts → clean pass. Reuses the
    conflict worker's per-file resolver."""
    current_head = await git_ops.head_sha(repo_dir)
    outcome = await git_ops.merge_base_into_head(repo_dir, job.base_branch)
    if outcome.clean:
        return ConflictResult(
            had_conflicts=False, resolved=True, verify_passed=True,
            head_sha=current_head, detail="branch already merges cleanly",
        )
    conflicted = list(outcome.conflicted_files)
    # Read each file's conflict markers BEFORE resolving (resolution strips them)
    # so confidence is a structural read of how hard the merge actually was.
    file_stats: list[FileConflictStats] = []
    for f in conflicted:
        if _path_skipped(f, override):
            return ConflictResult(
                had_conflicts=True, resolved=False, verify_passed=False, head_sha=current_head,
                detail=f"conflict in {f} is on a skip_paths file; a human must resolve it",
            )
        try:
            text = await git_ops.read_conflicted_file(repo_dir, f)
            file_stats.append(stats_from_conflicted_text(f, text))
            await _resolve_one_file(
                repo_dir, f"origin/{job.base_branch}", f, cfg.llm,
                timeout=cfg.llm_timeout, on_event=on_event,
            )
        except Exception as e:
            return ConflictResult(
                had_conflicts=True, resolved=False, verify_passed=False, head_sha=current_head,
                detail=alerts.public_reason(f, e),
            )
    commit_sha = await git_ops.stage_and_commit_resolution(
        repo_dir, f"merge {job.base_branch} into {job.pr_branch} — resolved by PR Conflict Bot"
    )
    eff = _effective_verify(cfg, override)
    vr = await verify.run(eff, repo_dir) if has_gate(eff) else None
    confidence = assess(
        file_stats,
        ConfidenceThresholds(
            max_hunks_per_file=cfg.confidence_max_hunks,
            max_hunk_lines=cfg.confidence_max_hunk_lines,
            max_conflicted_files=cfg.confidence_max_files,
        ),
    )
    return ConflictResult(
        had_conflicts=True, resolved=True,
        verify_passed=vr.passed if vr else True, head_sha=commit_sha,
        detail="" if (vr is None or vr.passed) else vr.summary(),
        confidence=confidence,
    )


async def _default_qa_review(
    job: PRJob, cfg: Config, override: RepoOverride, repo_dir: Path,
    *, on_event: llm.BackendEvent | None = None,
) -> QAResult:
    """Code-level review of the PR diff + the verify gate. A failing gate becomes
    a blocking finding so the merge bar catches it. (Browser QA for servable web
    apps is a documented follow-up — code review + the test gate still gate merge.)"""
    findings: list[Finding] = []
    diff = await git_ops.pr_diff(repo_dir, job.base_branch)
    if diff.strip():
        raw = await llm.complete(
            methodology.build_diff_review_prompt(diff), cfg.llm,
            timeout=cfg.llm_timeout, on_event=on_event,
        )
        findings = methodology.parse_findings(raw)
    eff = _effective_verify(cfg, override)
    verify_passed = True
    if has_gate(eff):
        vr = await verify.run(eff, repo_dir)
        verify_passed = vr.passed
        if not vr.passed:
            findings.append(Finding("high", "verify gate failing", vr.summary()[:600]))
    return QAResult(findings=findings, verify_passed=verify_passed, detail="")


async def _default_autofix(
    job: PRJob, cfg: Config, override: RepoOverride, repo_dir: Path, findings: list[Finding],
    *, on_event: llm.BackendEvent | None = None,
) -> FixResult:
    """LLM edits the clone to address findings; verify; commit locally (the caller
    pushes once). On a verify failure the edits stay uncommitted and are dropped —
    the pipeline vetoes rather than pushing an unverified fix."""
    current_head = await git_ops.head_sha(repo_dir)
    eff = _effective_verify(cfg, override)
    if not has_gate(eff):
        return FixResult(False, True, findings, current_head, "no verify gate")
    diff = await git_ops.pr_diff(repo_dir, job.base_branch)
    before = set(await git_ops.changed_paths(repo_dir))
    await llm.apply_edit(
        methodology.build_code_fix_prompt(diff, findings), cfg.llm, cwd=repo_dir, on_event=on_event
    )
    edited = [p for p in await git_ops.changed_paths(repo_dir) if p not in before]
    if not edited:
        return FixResult(False, True, findings, current_head, "model made no edits")
    vr = await verify.run(eff, repo_dir)
    if not vr.passed:
        return FixResult(True, False, findings, current_head, vr.summary())
    new_head = await git_ops.commit_paths(
        repo_dir, edited, f"fix(qa): address {len(findings)} finding(s) on #{job.pr_number}"
    )
    # Re-review the improved diff to learn what (if anything) still remains.
    new_diff = await git_ops.pr_diff(repo_dir, job.base_branch)
    remaining: list[Finding] = []
    if new_diff.strip():
        raw = await llm.complete(methodology.build_diff_review_prompt(new_diff), cfg.llm)
        remaining = methodology.parse_findings(raw)
    return FixResult(True, True, remaining, new_head, "")


async def _default_push_head(repo_dir: Path, branch: str, expected_remote_sha: str) -> str:
    await git_ops.push_with_lease(repo_dir, branch, expected_remote_sha)
    return await git_ops.head_sha(repo_dir)


def default_deps(
    cfg: Config, session: aiohttp.ClientSession, reminder_store: ReminderStore | None = None
) -> AutomergeDeps:
    roster = Roster.from_json(cfg.notify_roster_json)

    async def _dm(member: Member, text: str) -> bool:
        if not cfg.alert_slack_bot_token:
            return False
        return await slack_mod.dm_member(
            session, cfg.alert_slack_bot_token, member, text, roster=roster
        )

    async def _slack_id(member: Member) -> str | None:
        if not cfg.alert_slack_bot_token:
            return member.slack_user_id
        return await slack_mod.resolve_member_slack_id(
            session, cfg.alert_slack_bot_token, member, roster=roster
        )

    async def _schedule_reminder(reminder: ReviewReminder) -> None:
        if reminder_store is not None:
            await reminder_store.schedule(reminder)

    async def _cancel_reminder(owner: str, repo: str, pr_number: int) -> None:
        if reminder_store is not None:
            await reminder_store.cancel(owner, repo, pr_number)

    alerter = alerts.Alerter(
        state_path=cfg.work_dir / "automerge-alert-state.json",
        send=alerts.build_send(
            cfg.alert_slack_webhook_url, cfg.alert_slack_bot_token, cfg.alert_slack_channel, session
        ),
    )
    ops_notify = None
    if cfg.alert_slack_bot_token and cfg.ops_activity_slack_channel:
        ops_notify = alerts.slack_bot_send(
            cfg.alert_slack_bot_token, cfg.ops_activity_slack_channel, session
        )

    async def _escalate(backend: str, err: str | None) -> None:
        """Primary-backend health edge. Recover on success; on the ok->fail edge
        alert ops AND open ONE Linear ops ticket (edge-gated
        via `sent`, so a backend outage is one ticket, not one per PR)."""
        if err is None:
            await alerter.record_success("llm_backend_down")
            return
        sent = await alerter.record_failure(
            "llm_backend_down",
            f"PR Conflict Bot: primary LLM backend `{backend}` is failing "
            f"({err[:140]}); falling back to the backup. Needs re-auth / attention.",
        )
        token = cfg.linear_ops_token()
        if sent and cfg.linear_ops_team_id and token:
            with contextlib.suppress(Exception):
                assignee = cfg.linear_ops_assignees[0] if cfg.linear_ops_assignees else None
                await LinearClient(token, session).create_issue(
                    team_id=cfg.linear_ops_team_id,
                    title=f"PR Conflict Bot: primary LLM backend ({backend}) is down",
                    description=(
                        f"PR Conflict Bot's primary LLM backend `{backend}` is failing:\n\n{err}\n\n"
                        "It has fallen back to the backup. Re-auth / investigate the backend host."
                    ),
                    assignee_id=assignee,
                )

    return AutomergeDeps(
        clone=_default_clone,
        load_override=lambda root: load_repo_override(
            root, default_skip_paths=cfg.default_skip_paths,
            default_max_files_per_pr=cfg.default_max_files_per_pr,
        ),
        resolve_conflicts=lambda job, c, ov, rd: _default_resolve_conflicts(
            job, c, ov, rd, on_event=_escalate
        ),
        qa_review=lambda job, c, ov, rd: _default_qa_review(job, c, ov, rd, on_event=_escalate),
        run_autofix=lambda job, c, ov, rd, f: _default_autofix(
            job, c, ov, rd, f, on_event=_escalate
        ),
        local_head=git_ops.head_sha,
        push_head=_default_push_head,
        cleanup=git_ops.cleanup,
        roster=roster,
        dm=_dm,
        slack_id=_slack_id,
        schedule_reminder=_schedule_reminder,
        cancel_reminder=_cancel_reminder,
        alerter=alerter,
        ops_notify=ops_notify,
    )


async def automerge_worker(
    queue: asyncio.Queue[PRJob], cfg: Config, gh: _GH, deps: AutomergeDeps
) -> None:
    """Single automerge worker. The pipeline is a strict ordered gate, so it does
    NOT share the parallel conflict/QA worker pool — one PR through it at a time."""
    while True:
        job = await queue.get()
        try:
            await process_automerge_job(job, cfg, gh, deps)
        except Exception:
            log.exception("automerge worker top-level exception", delivery=job.delivery_id)
        finally:
            queue.task_done()
