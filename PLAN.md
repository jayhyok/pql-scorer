# Plan: pql-scorer in 5 PRs

## Context
RevOps needs a ranked list of accounts that sales should contact, based on product usage (PQLs). The repo is empty apart from an uncommitted `CLAUDE.md`. We'll build it in 5 small PRs, following the CLAUDE.md rules: weights live in `config.yaml`, no real data or secrets, one feature per branch and PR.

## Tonight's scope: Step 0 only
Do only Step 0, then stop. PR 1 has not started.

## Step 0: Bootstrap (one initial commit straight to `main`)
`main` has no commits, so PRs have nothing to target yet. Make one initial commit containing:
- `uv init --package --name pql-scorer` (src layout, `requires-python = ">=3.12"`), then `uv add --dev pytest` so `uv.lock` exists
- `.gitignore`: `.env`, `data/`, `runs/`, `.venv/`, `__pycache__/`, `.pytest_cache/`
- `CLAUDE.md` (already written)
- `PLAN.md`: this whole plan, saved in the repo

Check before committing: `uv sync` succeeds, `git status` shows only the files above (no `.venv/`), and nothing in the commit is a secret or data. Commit message: "Bootstrap project: uv package, .gitignore, CLAUDE.md, PLAN.md" with the Co-Authored-By line. No push; there's no remote configured.

## Folder layout
```
pql-scorer/
├── CLAUDE.md
├── config.yaml              # weights, caps, personal domains, domain aliases, size bands, top_n
├── pyproject.toml / uv.lock
├── src/pql_scorer/
│   ├── cli.py               # `pql-scorer generate | score` entry point
│   ├── config.py            # load and validate config.yaml
│   ├── generate.py          # synthetic data (PR1)
│   ├── load.py              # read CSVs, roll users up to accounts (PR2)
│   ├── score.py             # signals, weighted score, "why now" (PR3)
│   └── diff.py              # compare to the previous run (PR4)
├── tests/
│   ├── conftest.py          # small in-memory fixtures built by hand
│   └── test_generate.py, test_load.py, test_score.py, test_diff.py
├── data/                    # generated CSVs (gitignored)
├── runs/                    # dated output CSVs (gitignored)
└── .github/workflows/ci.yml # (PR5)
```
Dependencies: `pandas`, `pyyaml`. The generator uses stdlib `random` with a seed, so Faker isn't needed.

## PR 1: Synthetic data generator (`feat/synthetic-data`)
- `generate.py`: `generate(out_dir, seed, as_of)` writes `users.csv`, `events.csv`, `accounts.csv` in the schemas you specified.
- Plant scenarios on purpose so later steps have something to find: fast-growing teams, flat or declining accounts, mostly-Pro accounts, accounts with an open opportunity, users on gmail.com/outlook.com, 5-person and 10k-person companies, user domains with no row in accounts.csv, and one company whose users are split across two domains (e.g. `acme.example` and `acme-io.example`).
- Use made-up domains on the reserved `.example` TLD so no real company appears.
- CLI: `uv run pql-scorer generate --seed 42 --out data/`
- Tests: same seed gives identical output; columns and types are correct; every event's `user_id` exists in users.

## PR 2: Loading and rollup (`feat/load-rollup`)
- `config.py`: load `config.yaml`, fail with a clear error if a weight is missing or the weights don't sum to 1.
- **Domain aliases** go in `config.yaml`, mapping each alias to its canonical domain:
  ```yaml
  domain_aliases:
    acme.io: acme.com
    acme.co.uk: acme.com
  ```
  Validation fails with a clear message if an alias points to another alias (no chains), if a domain is both an alias and a canonical target, or if an alias or target is a personal domain.
- `load.py`: read the three CSVs and parse dates. Take the domain from the email, then:
  1. lowercase it and strip whitespace
  2. map it through `domain_aliases` to the canonical domain
  3. drop it if it's on `personal_domains`

  Apply the same normalization and aliasing to `accounts.csv` domains. If two accounts rows land on the same canonical domain, merge them: keep the canonical domain's company_name and employee_count, set `has_open_opportunity = any(...)` so an open opportunity on either domain still excludes the account, and log a warning.
  Then group users by canonical domain and left-join accounts. Domains with no accounts row are kept, with `company_name = domain` and unknown size.
- Output: one row per account, with its users and their events attached, plus a `domains` column listing every domain that was merged in.
- Tests: personal domains are dropped; case is normalized (`Bob@Acme.example`); alias users roll up to the canonical account; an open opportunity on the alias domain excludes the merged account; each bad alias config is rejected; domains without an accounts row are handled.

## PR 3: Scoring with tests (`feat/scoring`)
`as_of` is a CLI argument and defaults to the latest event date, so results are deterministic.

Signals, each scaled to 0–1 against **fixed caps in config** rather than min/max across accounts. That keeps scores stable from run to run, which PR4's diff depends on.

| Signal | Raw value | Scaling |
|---|---|---|
| `active_users_14d` | distinct users with an event in the 14 days up to `as_of` | `min(n / cap, 1)` |
| `wow_growth` | words in the last 7 days vs the 7 before: `(cur - prev) / max(prev, floor)` | clip to `[0, cap]` / cap |
| `paid_share` | Pro users / all users | already 0–1 |
| `size_fit` | employee_count against size bands in config | value from the band table; unknown size = 0 |

- `score = 100 × Σ weight × signal`. Accounts under `min_active_users` (config) are left out to cut single-user noise.
- Accounts with `has_open_opportunity = true` are excluded, then the top `top_n` (25) are kept.
- **Why now**: build the line from the two signals that contributed most, using the actual numbers, e.g. "8 active users in the last 14 days; usage up 120% week over week."
- Output: `runs/<as_of>.csv` (rank, domain, company, score, the four signals, why_now), plus a console table.
- CLI: `uv run pql-scorer score --data data/ [--as-of 2026-12-01]`
- Tests (hand-built fixtures in `conftest.py`, not the generator): each signal's math, zero last-week usage, caps, open-opportunity exclusion, a weight change in config changing the ranking, top-N cutoff, why-now text.

## PR 4: Diff vs last run (`feat/diff`)
- `diff.py`: find the newest file in `runs/` dated before the current run and add a `new_to_top_n` column (true if the domain wasn't in the previous top N).
- Console output adds a "New this run" section. With `--only-new`, only new accounts are printed or written.
- If there's no previous run, everything is marked new and a note says so.
- Tests: new, staying and dropped accounts; no previous file; the previous file is chosen correctly when there are several.

## PR 5: CI (`ci/github-actions`)
- `.github/workflows/ci.yml` runs on push and PR: `astral-sh/setup-uv`, `uv sync --locked`, `uv run pytest`, then a smoke test: `pql-scorer generate` followed by `pql-scorer score` on the fresh data.
- I'd also add `ruff check` and `ruff format --check`. It's optional; tell me if you don't want it.

## Verification
- Step 0 (tonight): `uv sync` and `uv run python -c "import pql_scorer"` succeed, `git log` shows one commit, and `git show --stat HEAD` lists only the bootstrap files (`pyproject.toml`, `uv.lock`, `.python-version` if uv creates one, `README.md` if uv creates one, `src/pql_scorer/__init__.py`, `.gitignore`, `CLAUDE.md`, `PLAN.md`).
- After each PR: `uv run pytest` passes.
- End-to-end after PR3: `uv run pql-scorer generate --seed 42 --out data/ && uv run pql-scorer score --data data/`. Check that the planted growing teams rank near the top, open-opportunity and gmail accounts are absent, the two-domain company shows up once with both domains, and each row has a sensible why-now line.
- After PR4: run `score` twice with different `--as-of` dates and confirm only the new accounts are flagged.
- After PR5: CI is green on the PR.
