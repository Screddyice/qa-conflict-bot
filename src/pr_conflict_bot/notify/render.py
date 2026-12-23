"""Plain-text message templates for reviewer notifications.

Email bodies follow the house style: plain text, no markdown, no em dashes in
the body (the subject may carry one, matching GitHub's own subject style).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PRRef:
    repo_full_name: str
    number: int
    title: str
    author_login: str
    author_name: str
    url: str


def _short_repo(pr: PRRef) -> str:
    return pr.repo_full_name.split("/")[-1]


def slack_ready(pr: PRRef) -> str:
    return (
        "New PR to review\n"
        f'{pr.repo_full_name} #{pr.number} — "{pr.title}"\n'
        f"opened by {pr.author_name} (@{pr.author_login})\n"
        f"{pr.url}\n"
        "Review, then merge or approve."
    )


def email_ready(pr: PRRef) -> tuple[str, str]:
    subject = (
        f"[PR review] {_short_repo(pr)} #{pr.number}: {pr.title} — by {pr.author_name}"
    )
    body = (
        f"{pr.author_name} opened a pull request that is ready for your review.\n\n"
        f"Repo: {pr.repo_full_name}\n"
        f"PR #{pr.number}: {pr.title}\n\n"
        f"Open it here: {pr.url}\n\n"
        "Review it, then merge or approve."
    )
    return subject, body
