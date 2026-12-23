"""Structural (non-LLM) confidence assessment of a conflict resolution.

Deterministic heuristics over the raw merge conflict — no model call, so the
verdict is reproducible and unit-testable on plain text. A resolution is
"low confidence" when the conflict was structurally hard enough that a silent
auto-merge would be reckless:

- many conflict hunks in one file (lots of independent decisions), or
- a single very large hunk (a big contested span both sides rewrote), or
- many conflicted files at once.

On the automerge path a low-confidence resolution with **no verify gate** to
catch a mistake is handed to a human instead of pushed (see the pipeline). With
a passing gate the gate is the safety net and the resolution is trusted.

The marker parsing is pure text: feed it the zdiff3-conflicted file content
(`<<<<<<<` / `|||||||` / `=======` / `>>>>>>>`). It counts hunks and the largest
hunk's line span; it does not need git.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

_OURS = "<<<<<<<"
_BASE = "|||||||"
_THEIRS = "======="
_END = ">>>>>>>"


@dataclass(frozen=True)
class ConfidenceThresholds:
    """Upper bounds a resolution may reach and still be treated as confident.

    A value of 0 disables that check (nothing exceeds an infinite bound)."""
    max_hunks_per_file: int = 5
    max_hunk_lines: int = 40
    max_conflicted_files: int = 3


@dataclass(frozen=True)
class FileConflictStats:
    path: str
    hunks: int          # number of conflict hunks (`<<<<<<<` markers) in the file
    max_hunk_lines: int  # content lines in the largest single hunk (markers excluded)


@dataclass(frozen=True)
class Confidence:
    ok: bool
    reason: str  # human-readable "why not"; "" when ok


def stats_from_conflicted_text(path: str, text: str) -> FileConflictStats:
    """Count conflict hunks and the largest hunk's line span from marker text.

    A hunk runs from a `<<<<<<<` line to its matching `>>>>>>>`. `max_hunk_lines`
    counts the content lines between those markers (the `|||||||`/`=======`
    separators excluded), i.e. the size of the contested region. Malformed or
    unterminated markers are counted leniently — a lone `<<<<<<<` still counts as
    a hunk — so a weird file errs toward "looks hard" rather than "looks easy"."""
    hunks = 0
    max_span = 0
    in_hunk = False
    span = 0
    for line in text.splitlines():
        if line.startswith(_OURS):
            hunks += 1
            in_hunk = True
            span = 0
        elif line.startswith(_END):
            if in_hunk:
                max_span = max(max_span, span)
            in_hunk = False
        elif in_hunk and not (line.startswith(_BASE) or line.startswith(_THEIRS)):
            span += 1
    if in_hunk:  # unterminated final hunk
        max_span = max(max_span, span)
    return FileConflictStats(path=path, hunks=hunks, max_hunk_lines=max_span)


def assess(
    stats: Sequence[FileConflictStats], thresholds: ConfidenceThresholds
) -> Confidence:
    """Confident unless a structural bound is exceeded. First breach wins the
    reason so the veto comment names one concrete cause."""
    n = len(stats)
    t = thresholds
    if t.max_conflicted_files and n > t.max_conflicted_files:
        return Confidence(
            False,
            f"{n} conflicted files exceeds the confident limit of {t.max_conflicted_files}",
        )
    for s in stats:
        if t.max_hunks_per_file and s.hunks > t.max_hunks_per_file:
            return Confidence(
                False,
                f"{s.hunks} conflict hunks in `{s.path}` exceeds the confident "
                f"limit of {t.max_hunks_per_file}",
            )
        if t.max_hunk_lines and s.max_hunk_lines > t.max_hunk_lines:
            return Confidence(
                False,
                f"a {s.max_hunk_lines}-line contested region in `{s.path}` exceeds "
                f"the confident limit of {t.max_hunk_lines} lines",
            )
    return Confidence(True, "")
