"""Slack notification templates for human-review handoffs."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ..qa.report import Finding


@dataclass(frozen=True)
class AutomergePR:
    repo_full_name: str
    number: int
    title: str
    author_name: str
    url: str


def _findings_block(findings: Sequence[Finding], *, heading: str) -> str:
    if not findings:
        return ""
    lines = [heading]
    lines += [f"[{f.severity}] {f.title}: {f.detail}" for f in findings]
    return "\n".join(lines)


def review_request(
    pr: AutomergePR, reason: str, findings: Sequence[Finding]
) -> str:
    """Slack DM text for a veto handoff to a human."""
    slack_lines = [
        "PR Conflict Bot needs a human review for a pull request.",
        f'{pr.repo_full_name} #{pr.number}: "{pr.title}"',
        f"PR Conflict Bot could not merge it automatically: {reason}",
    ]
    slack_findings = _findings_block(findings, heading="Findings:")
    if slack_findings:
        slack_lines.append(slack_findings)
    slack_lines += [pr.url, "Please review, then merge or request changes."]
    return "\n".join(slack_lines)
