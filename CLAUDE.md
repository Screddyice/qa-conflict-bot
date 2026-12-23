# qa-conflict-bot

## What this is

A GitHub bot that resolves merge conflicts on open pull requests using Claude Code
or OpenAI Codex, then pushes the resolution back to the PR branch so the human
author reviews and merges. The package name is `pr-conflict-bot`.

It writes to real PR branches, so treat any change to the resolution or push path as
high-blast-radius and cover it with a test first.

## Stack

Python `>=3.11`, pytest configured in `pyproject.toml`. Console script
`pr-conflict-bot`. **No `uv.lock`** in this repo, so install with pip into a venv.

## Commands

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
python3 -m pytest tests/
pr-conflict-bot --help
```

## Layout

`src/` is the package, `tests/` the suite, `systemd/` the unit files, `scripts/` the
operational glue, `examples/` the reference configuration.
