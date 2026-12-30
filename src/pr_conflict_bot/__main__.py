"""Entry point: load config, start webhook server + N workers."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys

import structlog

from .automerge.orchestrator import automerge_worker
from .automerge.orchestrator import default_deps as automerge_default_deps
from .config import Config, ConfigError, load_from_env
from .notify import email as email_mod
from .notify.reminders import ReminderStore, reminder_worker
from .notify.roster import Member
from .orchestrator import worker
from .qa.orchestrator import default_deps, qa_worker
from .server import GitHubClient, PRJob, make_app, serve, with_session


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stderr,
        level=getattr(logging, level.upper(), logging.INFO),
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.format_exc_info,  # expand exc_info=True into a real traceback
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
    )


async def _run(cfg: Config, num_workers: int = 2) -> None:
    queue: asyncio.Queue[PRJob] = asyncio.Queue(maxsize=128)
    qa_queue: asyncio.Queue[PRJob] = asyncio.Queue(maxsize=128)
    automerge_queue: asyncio.Queue[PRJob] = asyncio.Queue(maxsize=128)
    app = make_app(cfg, queue, qa_queue=qa_queue, automerge_queue=automerge_queue)
    session = await with_session()
    gh = GitHubClient(cfg.github, session)

    browse_binary = os.environ.get("QA_BROWSE_BIN", "browse")
    qa_deps = default_deps(cfg, browse_binary, session)
    reminder_store = ReminderStore(cfg.work_dir / "review-reminders.json")
    automerge_deps = automerge_default_deps(cfg, session, reminder_store)

    workers = [
        asyncio.create_task(worker(queue, cfg, gh), name=f"worker-{i}")
        for i in range(num_workers)
    ]
    workers += [
        asyncio.create_task(qa_worker(qa_queue, cfg, gh, qa_deps), name=f"qa-worker-{i}")
        for i in range(num_workers)
    ]
    # The automerge pipeline is a strict ordered gate → a SINGLE worker (one PR
    # through the review→merge sequence at a time), not the parallel pool.
    workers.append(
        asyncio.create_task(
            automerge_worker(automerge_queue, cfg, gh, automerge_deps), name="automerge-worker"
        )
    )
    async def reminder_email(member: Member, subject: str, body: str) -> bool:
        if not (cfg.composio_api_key and cfg.composio_user_id):
            return False
        return await email_mod.send_email(
            session,
            api_key=cfg.composio_api_key,
            user_id=cfg.composio_user_id,
            recipient=member.email,
            subject=subject,
            body=body,
        )

    workers.append(asyncio.create_task(
        reminder_worker(reminder_store, gh, reminder_email), name="review-reminder-worker"
    ))
    await serve(cfg, app)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)

    try:
        await stop_event.wait()
    finally:
        for w in workers:
            w.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        await session.close()


def main() -> int:
    argparse.ArgumentParser(
        prog="pr-conflict-bot",
        description="Start the GitHub webhook server and workers using environment configuration.",
    ).parse_args()
    try:
        cfg = load_from_env()
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2

    _configure_logging(cfg.log_level)
    cfg.work_dir.mkdir(parents=True, exist_ok=True)
    asyncio.run(_run(cfg))
    return 0


if __name__ == "__main__":
    sys.exit(main())
