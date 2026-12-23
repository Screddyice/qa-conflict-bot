"""Backend fallback chain: transient-only fallthrough, primary health events."""

from __future__ import annotations

import pytest

from pr_conflict_bot.config import LLMConfig
from pr_conflict_bot.llm import LLMError, _chain, _is_transient, _run_chain


def _cfg(backend: str = "claude", fallbacks: tuple[str, ...] = ()) -> LLMConfig:
    return LLMConfig(backend=backend, fallback_backends=fallbacks)


def test_chain_dedups_and_preserves_order() -> None:
    assert _chain(_cfg("claude", ("codex", "claude"))) == ["claude", "codex"]
    assert _chain(_cfg("claude")) == ["claude"]


def test_is_transient_matches_infra_not_content() -> None:
    assert _is_transient(LLMError("claude timed out after 300.0s"))
    assert _is_transient(LLMError("401 Unauthorized: invalid authentication"))
    assert _is_transient(LLMError("not logged in — run /login"))
    assert not _is_transient(LLMError("claude left conflict markers in x.py"))
    assert not _is_transient(LLMError("codex failed (rc=1)"))


async def test_transient_primary_falls_back_and_escalates() -> None:
    events: list[tuple[str, str | None]] = []

    async def on_event(backend: str, err: str | None) -> None:
        events.append((backend, err))

    calls: list[str] = []

    async def attempt(backend: str) -> str:
        calls.append(backend)
        if backend == "claude":
            raise LLMError("claude timed out after 300.0s")
        return f"ok:{backend}"

    out = await _run_chain(_cfg("claude", ("codex",)), on_event, attempt)
    assert out == "ok:codex"
    assert calls == ["claude", "codex"]              # fell through to backup
    assert events == [("claude", "claude timed out after 300.0s")]  # escalated once


async def test_primary_success_emits_recovery_event() -> None:
    events: list[tuple[str, str | None]] = []

    async def on_event(backend: str, err: str | None) -> None:
        events.append((backend, err))

    async def attempt(backend: str) -> str:
        return "ok"

    out = await _run_chain(_cfg("claude", ("codex",)), on_event, attempt)
    assert out == "ok"
    assert events == [("claude", None)]              # recovery signal, re-arms the edge


async def test_non_transient_error_does_not_fall_through() -> None:
    calls: list[str] = []

    async def attempt(backend: str) -> str:
        calls.append(backend)
        raise LLMError("claude left conflict markers in x.py")  # content error

    with pytest.raises(LLMError):
        await _run_chain(_cfg("claude", ("codex",)), None, attempt)
    assert calls == ["claude"]                        # never tried the backup


async def test_all_backends_transient_raises_last() -> None:
    async def attempt(backend: str) -> str:
        raise LLMError(f"{backend} timed out after 1s")

    with pytest.raises(LLMError, match="codex timed out"):
        await _run_chain(_cfg("claude", ("codex",)), None, attempt)


# --- review-only backends (hermes) are edit-op-excluded ---------------------


def test_chain_excludes_review_only_backend_for_edits() -> None:
    cfg = _cfg("claude", ("hermes",))
    assert _chain(cfg, edit=False) == ["claude", "hermes"]  # review: hermes allowed
    assert _chain(cfg, edit=True) == ["claude"]             # edits: hermes dropped


async def test_edit_op_never_falls_to_review_only_backend() -> None:
    # claude fails transiently on an EDIT op; hermes can't write files, so it must
    # NOT be tried — the chain raises instead of silently doing nothing.
    calls: list[str] = []

    async def attempt(backend: str) -> None:
        calls.append(backend)
        raise LLMError("claude timed out after 1s")

    with pytest.raises(LLMError):
        await _run_chain(_cfg("claude", ("hermes",)), None, attempt, edit=True)
    assert calls == ["claude"]


async def test_review_op_falls_to_hermes() -> None:
    calls: list[str] = []

    async def attempt(backend: str) -> str:
        calls.append(backend)
        if backend == "claude":
            raise LLMError("claude timed out after 1s")
        return "review-from-hermes"

    out = await _run_chain(_cfg("claude", ("hermes",)), None, attempt, edit=False)
    assert out == "review-from-hermes"
    assert calls == ["claude", "hermes"]


async def test_hermes_backend_unconfigured_raises() -> None:
    from pr_conflict_bot.llm import _complete_via_hermes
    with pytest.raises(LLMError, match="not configured"):
        await _complete_via_hermes("prompt", _cfg("claude"), timeout=5)
