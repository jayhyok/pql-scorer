# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

A RevOps tool that scores product-usage data to find product-qualified leads (PQLs): accounts that sales should talk to.

## Commands

Python, managed with uv. Tests use pytest.

```bash
uv sync                                         # install dependencies
uv add <package>                                # add a dependency
uv run pytest                                   # run all tests
uv run pytest tests/test_file.py::test_name     # run a single test
```

## Rules

- **Scoring weights live in `config.yaml`.** Never hard-code weights or thresholds in Python; read them from config.
- **No secrets or real customer data in git.** `.env` and data exports must be in `.gitignore`. Use synthetic data in tests and fixtures.
- **Small steps, straight to main.** Commit small, working, tested changes directly to `main`; open PRs later, when someone needs to review.
- **Plan first.** Explain your plan before writing code, and keep each change small enough to review.
