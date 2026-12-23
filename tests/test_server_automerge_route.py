"""Webhook routing: non-excluded automerge-org PRs go to the automerge queue only;
everything else (excluded, other orgs, no automerge queue wired) stays legacy."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

from aiohttp.test_utils import TestClient, TestServer

from pr_conflict_bot.config import (
    BotIdentity,
    Config,
    GitHubAppConfig,
    LLMConfig,
    VerifyConfig,
)
from pr_conflict_bot.server import PRJob, make_app


def _cfg(*, canary: frozenset[str] = frozenset()) -> Config:
    return Config(
        github=GitHubAppConfig(app_id=1, private_key_pem="x", webhook_secret="secret", bot_login="b[bot]"),
        llm=LLMConfig(), verify=VerifyConfig(), identity=BotIdentity(),
        listen_host="127.0.0.1", listen_port=8081, webhook_path="/hooks/github",
        work_dir=Path("/tmp"), log_level="INFO",
        # Automerge is OFF by default (empty enabled-orgs); arm it explicitly here.
        automerge_enabled_orgs=frozenset({"acme"}), automerge_canary_repos=canary,
        exclude_repo_patterns=("client-x",),
    )


def _sign(body: bytes) -> str:
    return "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()


def _payload(*, full_name: str, owner: str, action: str = "opened") -> dict[str, Any]:
    return {
        "action": action,
        "pull_request": {
            "number": 5, "draft": False, "state": "open",
            "head": {"ref": "feat", "sha": "deadbeef"}, "base": {"ref": "main"},
            "user": {"login": "alice"},
        },
        "repository": {"full_name": full_name, "owner": {"login": owner}},
        "installation": {"id": 99},
        "sender": {"login": "alice", "type": "User"},
    }


async def _post(app: Any, payload: dict[str, Any]) -> int:
    async with TestClient(TestServer(app)) as client:
        body = json.dumps(payload).encode()
        resp = await client.post(
            "/hooks/github", data=body,
            headers={
                "X-GitHub-Event": "pull_request", "X-GitHub-Delivery": "d1",
                "X-Hub-Signature-256": _sign(body),
            },
        )
        return resp.status


def _queues() -> tuple[asyncio.Queue[PRJob], asyncio.Queue[PRJob], asyncio.Queue[PRJob]]:
    return asyncio.Queue(), asyncio.Queue(), asyncio.Queue()


async def test_acme_repo_routes_to_automerge_only() -> None:
    conflict_q, qa_q, am_q = _queues()
    app = make_app(_cfg(), conflict_q, qa_queue=qa_q, automerge_queue=am_q)
    status = await _post(app, _payload(full_name="acme/widgets", owner="acme"))
    assert status == 202
    assert am_q.qsize() == 1
    assert conflict_q.qsize() == 0 and qa_q.qsize() == 0  # legacy NOT used


async def test_ready_for_review_is_handled_by_automerge() -> None:
    conflict_q, qa_q, am_q = _queues()
    app = make_app(_cfg(), conflict_q, qa_queue=qa_q, automerge_queue=am_q)
    status = await _post(
        app, _payload(full_name="acme/widgets", owner="acme",
                      action="ready_for_review")
    )
    assert status == 202 and am_q.qsize() == 1


async def test_excluded_acme_repo_stays_legacy() -> None:
    conflict_q, qa_q, am_q = _queues()
    app = make_app(_cfg(), conflict_q, qa_queue=qa_q, automerge_queue=am_q)
    status = await _post(
        app, _payload(full_name="acme/client-x-mirror", owner="acme")
    )
    assert status == 202
    assert am_q.qsize() == 0
    assert conflict_q.qsize() == 1 and qa_q.qsize() == 1  # legacy handles excluded


async def test_other_org_stays_legacy() -> None:
    conflict_q, qa_q, am_q = _queues()
    app = make_app(_cfg(), conflict_q, qa_queue=qa_q, automerge_queue=am_q)
    status = await _post(app, _payload(full_name="octocat/gadgets", owner="octocat"))
    assert status == 202
    assert am_q.qsize() == 0 and conflict_q.qsize() == 1


async def test_automerge_org_falls_back_to_legacy_when_no_am_queue() -> None:
    conflict_q, qa_q, _ = _queues()
    app = make_app(_cfg(), conflict_q, qa_queue=qa_q)  # no automerge_queue wired
    status = await _post(app, _payload(full_name="acme/widgets", owner="acme"))
    assert status == 202
    assert conflict_q.qsize() == 1 and qa_q.qsize() == 1


async def test_off_by_default_routes_legacy() -> None:
    # A Config with no armed org (the production default) → everything legacy.
    cfg = Config(
        github=GitHubAppConfig(app_id=1, private_key_pem="x", webhook_secret="secret", bot_login="b[bot]"),
        llm=LLMConfig(), verify=VerifyConfig(), identity=BotIdentity(),
        listen_host="127.0.0.1", listen_port=8081, webhook_path="/hooks/github",
        work_dir=Path("/tmp"), log_level="INFO",
    )
    conflict_q, qa_q, am_q = _queues()
    app = make_app(cfg, conflict_q, qa_queue=qa_q, automerge_queue=am_q)
    status = await _post(app, _payload(full_name="acme/widgets", owner="acme"))
    assert status == 202
    assert am_q.qsize() == 0 and conflict_q.qsize() == 1


async def test_canary_bounds_routing_to_listed_repo_only() -> None:
    conflict_q, qa_q, am_q = _queues()
    cfg = _cfg(canary=frozenset({"acme/canary-repo"}))
    app = make_app(cfg, conflict_q, qa_queue=qa_q, automerge_queue=am_q)

    # The canary repo routes to automerge...
    assert await _post(app, _payload(full_name="acme/canary-repo", owner="acme")) == 202
    assert am_q.qsize() == 1 and conflict_q.qsize() == 0

    # ...but every other repo in the same enabled org stays legacy (zero blast radius).
    assert await _post(app, _payload(full_name="acme/widgets", owner="acme")) == 202
    assert am_q.qsize() == 1  # unchanged
    assert conflict_q.qsize() == 1 and qa_q.qsize() == 1
