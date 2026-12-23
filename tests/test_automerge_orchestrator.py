"""The automerge pipeline end-to-end with injected fakes.

Covers the happy path (resolve → QA → approve → merge → Slack update) and every veto
branch, plus the load-bearing safety properties: the merge is guarded by the head
SHA (and uses the pushed SHA when the bot moved the head), a stale head is a
silent transient (no marker, no ping), and a redelivered webhook is a no-op.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pr_conflict_bot.automerge.orchestrator import (
    AutomergeDeps,
    ConflictResult,
    FixResult,
    QAResult,
    process_automerge_job,
)
from pr_conflict_bot.config import (
    BotIdentity,
    Config,
    GitHubAppConfig,
    LLMConfig,
    RepoOverride,
    VerifyConfig,
)
from pr_conflict_bot.git_ops import GitError
from pr_conflict_bot.github_api import MergeResult
from pr_conflict_bot.notify.roster import Roster
from pr_conflict_bot.qa.report import Finding
from pr_conflict_bot.server import PRJob

_HEAD = "HEAD0"


def _job() -> PRJob:
    return PRJob(
        delivery_id="d1", installation_id=42, owner="acme", repo="widgets",
        pr_number=7, pr_branch="feat/x", base_branch="main", pr_head_sha=_HEAD,
        sender_login="author", sender_type="User",
    )


def _cfg(*, gate: bool = True, canary: frozenset[str] = frozenset()) -> Config:
    return Config(
        github=GitHubAppConfig(app_id=1, private_key_pem="x", webhook_secret="s", bot_login="b[bot]"),
        llm=LLMConfig(),
        verify=VerifyConfig(test="pytest") if gate else VerifyConfig(),
        identity=BotIdentity(),
        listen_host="127.0.0.1", listen_port=8081, webhook_path="/hooks/github",
        work_dir=Path("/tmp"), log_level="INFO",
        automerge_enabled_orgs=frozenset({"acme"}), automerge_canary_repos=canary,
    )


class FakeGH:
    def __init__(
        self, *, pr: dict[str, Any] | None = None, prior: list[str] | None = None,
        merge_results: list[MergeResult] | None = None,
        collaborators: list[str] | None = None, reviews: list[dict[str, Any]] | None = None,
    ) -> None:
        self.pr = pr or {
            "state": "open", "title": "Add scoring", "user": {"login": "author"},
            "requested_reviewers": [], "html_url": "https://github.com/acme/widgets/pull/7",
        }
        self.prior = prior or []
        self.merge_results = list(
            merge_results or [MergeResult(merged=True, status=200, reason="merged", sha="MERGED")]
        )
        self.collaborators = collaborators if collaborators is not None else ["author", "rev1"]
        self.reviews = reviews or []
        self.comments: list[str] = []
        self.approved: list[str] = []
        self.merges: list[dict[str, Any]] = []

    async def clone_url(self, *a: Any) -> str:
        return "url"

    async def get_pr(self, *a: Any) -> dict[str, Any]:
        return self.pr

    async def list_self_comment_bodies(self, *a: Any) -> list[str]:
        return self.prior

    async def post_issue_comment(self, i: int, o: str, r: str, n: int, body: str) -> None:
        self.comments.append(body)

    async def list_pr_reviews(self, *a: Any) -> list[dict[str, Any]]:
        return self.reviews

    async def list_push_collaborators(self, *a: Any) -> list[str]:
        return self.collaborators

    async def approve_pr(self, i: int, o: str, r: str, n: int, body: str) -> None:
        self.approved.append(body)

    async def merge_pr(
        self, i: int, o: str, r: str, n: int, *, method: str, sha: str,
        commit_title: str = "", commit_message: str = "",
    ) -> MergeResult:
        self.merges.append({"sha": sha, "method": method})
        return self.merge_results.pop(0)


def _deps(
    *,
    conflict: ConflictResult | None = None,
    qa: QAResult | None = None,
    fix: FixResult | None = None,
    roster: Roster | None = None,
    push_sha: str = "PUSHEDSHA",
) -> tuple[AutomergeDeps, dict[str, list[Any]]]:
    rec: dict[str, list[Any]] = {
        "dm": [], "slack_id": [], "reminders": [], "cancel": [],
        "push": [], "cleanup": [], "ops": [],
    }
    roster = roster if roster is not None else Roster.from_json(json.dumps([
        {"github_login": "author", "email": "author@x", "name": "Author"},
        {"github_login": "rev1", "email": "rev1@x", "name": "Rev One", "slack_user_id": "U1"},
    ]))

    async def clone(job: PRJob, cfg: Config, gh: Any) -> Path:
        return Path("/tmp/clone")

    def load_override(_root: Path) -> RepoOverride:
        return RepoOverride()

    async def resolve_conflicts(*a: Any) -> ConflictResult:
        return conflict or ConflictResult(False, True, True, _HEAD, "")

    async def qa_review(*a: Any) -> QAResult:
        return qa or QAResult([], True, "")

    async def run_autofix(*a: Any) -> FixResult:
        return fix or FixResult(False, True, [], _HEAD, "")

    async def local_head(_p: Path) -> str:
        return _HEAD

    async def push_head(repo: Path, branch: str, expected: str) -> str:
        rec["push"].append({"branch": branch, "expected": expected})
        return push_sha

    async def cleanup(p: Path) -> None:
        rec["cleanup"].append(p)

    async def dm(member: Any, text: str) -> bool:
        rec["dm"].append((member.github_login, text))
        return True

    async def slack_id(member: Any) -> str | None:
        rec["slack_id"].append(member.github_login)
        return member.slack_user_id

    async def schedule_reminder(reminder: Any) -> None:
        rec["reminders"].append(reminder)

    async def cancel_reminder(owner: str, repo: str, pr_number: int) -> None:
        rec["cancel"].append((owner, repo, pr_number))

    async def sleep(_s: float) -> None:
        return None

    async def ops_notify(text: str) -> None:
        rec["ops"].append(text)

    deps = AutomergeDeps(
        clone=clone, load_override=load_override, resolve_conflicts=resolve_conflicts,
        qa_review=qa_review, run_autofix=run_autofix, local_head=local_head, push_head=push_head,
        cleanup=cleanup, roster=roster, dm=dm, slack_id=slack_id, ops_notify=ops_notify,
        schedule_reminder=schedule_reminder, cancel_reminder=cancel_reminder,
        sleep=sleep, merge_backoff=0.0,
    )
    return deps, rec


def _marked(comments: list[str]) -> bool:
    return any("qa-conflict-bot:reviewed=" in c for c in comments)


# --- happy path -------------------------------------------------------------


async def test_happy_path_approves_merges_and_posts_ops_update() -> None:
    gh = FakeGH()
    deps, rec = _deps()
    await process_automerge_job(_job(), _cfg(), gh, deps)

    assert gh.approved, "should have approved the PR"
    assert gh.merges[0]["sha"] == _HEAD  # no bot push → merge guards the original head
    assert gh.merges[0]["method"] == "squash"
    assert any("merged as" in c for c in gh.comments)
    assert _marked(gh.comments)
    assert rec["dm"] == [] and rec["slack_id"] == []
    assert rec["cancel"] == [("acme", "widgets", 7)]
    assert len(rec["ops"]) == 1
    assert "PR Conflict Bot merged acme/widgets#7" in rec["ops"][0]
    assert rec["cleanup"], "clone must be cleaned up"


async def test_bot_push_makes_merge_guard_the_pushed_sha() -> None:
    gh = FakeGH()
    # Conflict resolution advanced the local head → the pipeline pushes, then must
    # merge the SHA it pushed (not the now-stale original head).
    deps, rec = _deps(conflict=ConflictResult(True, True, True, "NEWLOCALHEAD", ""))
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert rec["push"] and rec["push"][0]["expected"] == _HEAD  # force-with-lease vs original
    assert gh.merges[0]["sha"] == "PUSHEDSHA"


# --- idempotency / skip -----------------------------------------------------


async def test_already_reviewed_head_is_a_noop() -> None:
    gh = FakeGH(prior=[f"prior <!-- qa-conflict-bot:reviewed={_HEAD} -->"])
    deps, rec = _deps()
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.merges == [] and gh.comments == [] and rec["cleanup"] == []


async def test_closed_pr_is_skipped() -> None:
    gh = FakeGH(pr={"state": "closed", "title": "t", "user": {"login": "author"}})
    deps, _ = _deps()
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.merges == [] and gh.comments == []


# --- veto branches ----------------------------------------------------------


async def test_unresolved_conflict_vetoes_and_notifies() -> None:
    gh = FakeGH()
    deps, rec = _deps(conflict=ConflictResult(True, False, False, _HEAD, "binary clash"))
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.merges == []  # never merged
    assert any("needs a human" in c for c in gh.comments) and _marked(gh.comments)
    assert [d[0] for d in rec["dm"]] == ["rev1"]  # eligible reviewer pinged (not the author)
    assert len(rec["ops"]) == 1 and "needs human review" in rec["ops"][0]
    assert "<@U1>" in rec["ops"][0]
    assert len(rec["reminders"]) == 1


async def test_blocking_finding_after_fix_vetoes() -> None:
    gh = FakeGH()
    findings = [Finding("high", "SQL injection", "unsanitized input")]
    # QA finds a blocking issue; the fix pass leaves it unresolved.
    deps, rec = _deps(
        qa=QAResult(findings, True, ""),
        fix=FixResult(True, True, findings, "FIXHEAD", ""),
    )
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.merges == []
    assert any("blocking finding" in c for c in gh.comments)
    assert [d[0] for d in rec["dm"]] == ["rev1"]


async def test_fix_breaks_verify_vetoes() -> None:
    gh = FakeGH()
    findings = [Finding("high", "bug", "detail")]
    deps, _ = _deps(
        qa=QAResult(findings, True, ""),
        fix=FixResult(True, False, findings, _HEAD, "tests failed"),
    )
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.merges == []
    assert any("verify gate then failed" in c for c in gh.comments)


async def test_failing_verify_vetoes() -> None:
    gh = FakeGH()
    # A failing gate surfaces as a high finding AND verify_passed False.
    deps, rec = _deps(qa=QAResult(
        [Finding("high", "verify gate failing", "test: FAIL")], False, ""
    ))
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.merges == []
    assert [d[0] for d in rec["dm"]] == ["rev1"]


async def test_no_gate_clean_pr_is_silent_no_ping() -> None:
    # A repo with no verify gate isn't set up for auto-merge. On a clean PR the
    # bot must behave like legacy: no merge, NO veto nag, NO reviewer ping, no
    # comment at all. This is what keeps an org-wide arm from spamming every PR.
    gh = FakeGH()
    deps, rec = _deps()
    await process_automerge_job(_job(), _cfg(gate=False), gh, deps)
    assert gh.merges == []
    assert gh.comments == []            # silent — nothing actionable
    assert rec["dm"] == [] and rec["slack_id"] == []
    assert rec["ops"] == []


async def test_no_gate_with_findings_requests_human_review_and_tags_reviewer() -> None:
    gh = FakeGH()
    deps, rec = _deps(qa=QAResult([Finding("high", "bug", "detail")], True, ""))
    await process_automerge_job(_job(), _cfg(gate=False), gh, deps)
    assert gh.merges == []
    assert any("bug" in c and "needs a human" in c for c in gh.comments)
    assert [d[0] for d in rec["dm"]] == ["rev1"]
    assert len(rec["ops"]) == 1 and "needs human review" in rec["ops"][0]
    assert "<@U1>" in rec["ops"][0] and "flagged" not in rec["ops"][0]


async def test_low_confidence_no_gate_hands_off_to_human() -> None:
    # Resolved, but the conflict was structurally hard and there's no gate to
    # catch a bad merge → don't push it silently; hand it to a reviewer.
    from pr_conflict_bot.automerge.confidence import Confidence
    gh = FakeGH()
    deps, rec = _deps(conflict=ConflictResult(
        True, True, True, "NEWLOCALHEAD", "", Confidence(False, "5 conflicted files exceeds the confident limit of 3"),
    ))
    await process_automerge_job(_job(), _cfg(gate=False), gh, deps)
    assert gh.merges == [] and rec["push"] == []   # not merged, not pushed
    assert any("isn't confident" in c for c in gh.comments) and _marked(gh.comments)
    assert [d[0] for d in rec["dm"]] == ["rev1"]   # reviewer paged


async def test_low_confidence_with_gate_still_proceeds() -> None:
    # A passing verify gate is the safety net (decision C): low confidence does
    # NOT hand off when a gate exists — the pipeline proceeds to merge.
    from pr_conflict_bot.automerge.confidence import Confidence
    gh = FakeGH()
    deps, _ = _deps(conflict=ConflictResult(
        True, True, True, "NEWLOCALHEAD", "", Confidence(False, "hard"),
    ))
    await process_automerge_job(_job(), _cfg(gate=True), gh, deps)
    assert gh.merges                                    # merged normally
    assert not any("isn't confident" in c for c in gh.comments)


async def test_no_gate_resolved_conflict_is_pushed_and_commented() -> None:
    gh = FakeGH()
    # Conflict resolved (head moved) on a gateless repo → push, then explicitly
    # hand it to a reviewer because this path cannot autonomously merge.
    deps, rec = _deps(conflict=ConflictResult(True, True, True, "NEWLOCALHEAD", ""))
    await process_automerge_job(_job(), _cfg(gate=False), gh, deps)
    assert rec["push"] and gh.merges == []
    assert any("updated the branch" in c and "needs a human" in c for c in gh.comments)
    assert [d[0] for d in rec["dm"]] == ["rev1"]
    assert len(rec["ops"]) == 1 and "needs human review" in rec["ops"][0]
    assert "<@U1>" in rec["ops"][0]


async def test_ops_notification_failure_never_changes_merge_outcome() -> None:
    gh = FakeGH()
    deps, _ = _deps()

    async def fail_notification(_text: str) -> None:
        raise RuntimeError("slack unavailable")

    deps.ops_notify = fail_notification
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.merges and gh.comments


# --- internal-error handling ------------------------------------------------


async def test_internal_crash_hands_off_to_human() -> None:
    # A genuine unexpected crash mid-flow → PR comment + reviewer page, not a
    # silent ops line and an abandoned PR.
    gh = FakeGH()
    deps, rec = _deps()

    async def boom(*a: Any) -> Any:
        raise RuntimeError("kaboom")

    deps.qa_review = boom
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.merges == []
    assert any("unexpected error" in c for c in gh.comments)
    assert [d[0] for d in rec["dm"]] == ["rev1"]


async def test_transient_llm_timeout_stays_retryable() -> None:
    # A transient LLM timeout is infra, not a code problem: no terminal comment
    # (so a redelivery retries) and no reviewer page.
    from pr_conflict_bot.llm import LLMError
    gh = FakeGH()
    deps, rec = _deps()

    async def timed_out(*a: Any) -> Any:
        raise LLMError("claude timed out after 300.0s")

    deps.qa_review = timed_out
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.merges == []
    assert gh.comments == []
    assert rec["dm"] == [] and rec["slack_id"] == []


async def test_stale_clone_head_is_silent_transient() -> None:
    # Rapid pushes: the clone landed on a newer head than this job expected. The
    # newer push's own job handles the current head → abort silently, no alert,
    # no comment, no page. (Regression: this used to fire a scary internal-error
    # alert on claude-mem-codex#1.)
    from pr_conflict_bot.git_ops import StaleCloneHead
    gh = FakeGH()
    deps, rec = _deps()

    async def clone_moved(job: PRJob, cfg: Config, gh: Any) -> Path:
        raise StaleCloneHead("clone is at db6f, expected 6e0c — PR moved, abort and retry")

    deps.clone = clone_moved
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.merges == [] and gh.comments == []
    assert rec["dm"] == [] and rec["slack_id"] == []


# --- merge classification ---------------------------------------------------


async def test_merge_blocked_by_protection_vetoes_to_human() -> None:
    gh = FakeGH(
        pr={
            "state": "open", "title": "t", "user": {"login": "author"},
            "requested_reviewers": [], "mergeable": False,  # False → no null-retry
            "html_url": "http://x",
        },
        merge_results=[MergeResult(merged=False, status=405, blocked=True, reason="review required")],
    )
    deps, rec = _deps()
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.approved  # it approved before attempting
    assert any("GitHub would not merge" in c for c in gh.comments)
    assert [d[0] for d in rec["dm"]] == ["rev1"]


async def test_merge_stale_head_is_silent_transient() -> None:
    gh = FakeGH(merge_results=[MergeResult(merged=False, status=409, stale=True, reason="moved")])
    deps, rec = _deps()
    await process_automerge_job(_job(), _cfg(), gh, deps)
    # Transient: no terminal marker comment, no human ping — the next webhook retries.
    assert gh.comments == []
    assert rec["dm"] == [] and rec["slack_id"] == []


async def test_merge_retries_while_github_computes_mergeability() -> None:
    gh = FakeGH(
        pr={
            "state": "open", "title": "t", "user": {"login": "author"},
            "requested_reviewers": [], "mergeable": None,  # still computing → retry
            "html_url": "http://x",
        },
        merge_results=[
            MergeResult(merged=False, status=405, blocked=True, reason="not mergeable yet"),
            MergeResult(merged=True, status=200, reason="merged", sha="MERGED2"),
        ],
    )
    deps, _ = _deps()
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert len(gh.merges) == 2  # retried once after the null-mergeable recheck
    assert any("merged as" in c for c in gh.comments)


async def test_push_permission_denied_vetoes_not_transient() -> None:
    gh = FakeGH()

    async def push_denied(repo: Path, branch: str, expected: str) -> str:
        raise GitError("remote: Permission to repo denied to bot. fatal: unable to access")

    deps, rec = _deps(conflict=ConflictResult(True, True, True, "NEWLOCALHEAD", ""))
    deps.push_head = push_denied
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.merges == []
    assert any("could not update the PR branch" in c for c in gh.comments)
    assert [d[0] for d in rec["dm"]] == ["rev1"]


async def test_push_stale_lease_is_silent_transient() -> None:
    gh = FakeGH()

    async def push_stale(repo: Path, branch: str, expected: str) -> str:
        raise GitError("! [rejected] (stale info)\nfailed to push some refs")

    deps, rec = _deps(conflict=ConflictResult(True, True, True, "NEWLOCALHEAD", ""))
    deps.push_head = push_stale
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert gh.merges == [] and gh.comments == [] and rec["dm"] == []


# --- notify disabled --------------------------------------------------------


async def test_empty_roster_still_comments_but_sends_nothing() -> None:
    gh = FakeGH()
    deps, rec = _deps(
        roster=Roster.from_json("[]"),
        conflict=ConflictResult(True, False, False, _HEAD, "clash"),
    )
    await process_automerge_job(_job(), _cfg(), gh, deps)
    assert any("needs a human" in c for c in gh.comments)  # PR comment still posts
    assert rec["dm"] == [] and rec["slack_id"] == []
    assert len(rec["ops"]) == 1 and "needs human review" in rec["ops"][0]
