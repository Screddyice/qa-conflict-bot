"""Structural confidence heuristics: marker parsing + threshold assessment."""

from __future__ import annotations

from pr_conflict_bot.automerge.confidence import (
    ConfidenceThresholds,
    FileConflictStats,
    assess,
    stats_from_conflicted_text,
)

_ONE_HUNK = """\
line a
<<<<<<< ours
our change
our change 2
||||||| base
original
=======
their change
>>>>>>> theirs
line b
"""

_TWO_HUNKS = """\
<<<<<<< ours
x
=======
y
>>>>>>> theirs
middle
<<<<<<< ours
a
b
c
=======
d
>>>>>>> theirs
"""


def test_stats_counts_hunks_and_largest_span() -> None:
    s = stats_from_conflicted_text("f.py", _ONE_HUNK)
    assert s.hunks == 1
    # content lines between markers (base/separator lines excluded): our change,
    # our change 2, original, their change = 4
    assert s.max_hunk_lines == 4


def test_stats_two_hunks_reports_max_span() -> None:
    s = stats_from_conflicted_text("f.py", _TWO_HUNKS)
    assert s.hunks == 2
    # first hunk: x,y = 2; second: a,b,c,d = 4 (separator excluded) → max 4
    assert s.max_hunk_lines == 4


def test_stats_no_conflict_is_zero() -> None:
    s = stats_from_conflicted_text("f.py", "just\nnormal\ncode\n")
    assert s.hunks == 0 and s.max_hunk_lines == 0


def test_unterminated_hunk_still_counts() -> None:
    s = stats_from_conflicted_text("f.py", "<<<<<<< ours\nx\ny\n")
    assert s.hunks == 1 and s.max_hunk_lines == 2


def test_separator_lines_outside_a_hunk_are_ignored() -> None:
    # A Markdown setext heading underline looks like a `=======` separator.
    # Outside a hunk it must not start, end or grow anything.
    text = "Title\n=======\n" + _ONE_HUNK + "|||||||\n=======\n"
    s = stats_from_conflicted_text("README.md", text)
    assert s.hunks == 1 and s.max_hunk_lines == 4


def test_confident_when_under_all_bounds() -> None:
    stats = [FileConflictStats("a.py", hunks=2, max_hunk_lines=10)]
    c = assess(stats, ConfidenceThresholds())
    assert c.ok and c.reason == ""


def test_too_many_files_is_low_confidence() -> None:
    stats = [FileConflictStats(f"f{i}.py", 1, 1) for i in range(5)]
    c = assess(stats, ConfidenceThresholds(max_conflicted_files=3))
    assert not c.ok and "conflicted files" in c.reason


def test_too_many_hunks_is_low_confidence() -> None:
    stats = [FileConflictStats("big.py", hunks=9, max_hunk_lines=2)]
    c = assess(stats, ConfidenceThresholds(max_hunks_per_file=5))
    assert not c.ok and "conflict hunks" in c.reason and "big.py" in c.reason


def test_large_contested_region_is_low_confidence() -> None:
    stats = [FileConflictStats("big.py", hunks=1, max_hunk_lines=120)]
    c = assess(stats, ConfidenceThresholds(max_hunk_lines=40))
    assert not c.ok and "contested region" in c.reason


def test_zero_threshold_disables_a_check() -> None:
    stats = [FileConflictStats("f.py", hunks=99, max_hunk_lines=99)]
    c = assess(stats, ConfidenceThresholds(max_hunks_per_file=0, max_hunk_lines=0, max_conflicted_files=0))
    assert c.ok
