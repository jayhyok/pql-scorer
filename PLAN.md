# Plan: pql-scorer in 5 PRs

## Context
RevOps needs a ranked list of accounts that sales should contact, based on product usage (PQLs). The repo is empty apart from an uncommitted `CLAUDE.md`. We'll build it in 5 small PRs, following the CLAUDE.md rules: weights live in `config.yaml`, no real data or secrets, one feature per branch and PR.

## Status
Step 0 and PR 1 are merged into `main`. PRs 2–5 are built as stacked branches (`feat/load-rollup` → `feat/scoring` → `feat/diff` → `ci/github-actions`), to be merged in that order.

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
Dependencies: `pyyaml` (for `config.yaml`). CSVs are read with the standard library's `csv` module, so `pandas` isn't needed so far. The generator uses stdlib `random` with a seed, so Faker isn't needed.

## PR 1: Synthetic data generator (`feat/synthetic-data`)
- `generate.py`: `generate(out_dir, seed, as_of)` writes `users.csv`, `events.csv`, `accounts.csv`. The date defaults to the fixed value 2026-12-01, so a given seed always gives identical files.
- `events.csv` columns: `user_id, date, words_dictated, apps_used, snippets_used, dictionary_words_added, command_mode_used`. The three feature columns are daily counts (integers ≥ 0).
- Size: about 80 accounts in `accounts.csv` plus 4 domains with no company row; about 600 users, including about 60 on personal email; about 13,000 events over the 8 weeks up to the date. (The earlier estimate of 25,000 was wrong; seed 42 gives 79 accounts, 607 users and 13,283 events.)
- Plant one behavior per company: hot and growing (8), steady (15), small but paying (8), declining (12), dormant (15), hot but with an open opportunity (5), bad size fit (6), single enthusiast (6), **heavy dictation with no power-feature use (3)**, not in accounts.csv (4), and one company split across two domains (`acme.example` and `acme-io.example`).
- Also write `data/_truth.csv` (domain → planted pattern), so the ranking can be checked by eye. The scorer never reads it.
- Use made-up domains on the reserved `.example` TLD so no real company appears. Personal-email users use real domains (`gmail.com` and similar) with obviously fake names (`synthetic.user.0042@gmail.com`).
- Uses only the standard library; no new dependencies.
- CLI: `uv run pql-scorer generate --seed 42 --out data/` (`cli.py` replaces the `uv init` placeholder).
- Tests: same seed gives identical output; columns and types are correct; every event's `user_id` exists in users; all company domains end in `.example`; every planted pattern is present; training-play accounts have high words and near-zero feature use.

- **Follow-up: multi-seed robustness check.** The pattern tests run on seed 42 only. Add a check that the planted patterns hold across many seeds. A first attempt (rewriting the seed into a copy of the test file run outside `tests/`) failed `test_training_play_accounts_dictate_heavily_but_skip_power_features` for every seed, including 42, which passes in the repo. That suggests a problem with the harness, but the cause hasn't been found yet.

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
- As built: `load()` returns accounts (keyed by main domain), users and events, each tagged with its account. Companies in `accounts.csv` with no users are dropped. Users with unusable emails and events for unknown users are skipped with a warning. Broken files (missing columns, bad dates, unknown plans, duplicate user IDs, negative counts) stop with an error naming the file and line.
- `config.py` keeps all checks in `parse_config()` and reads YAML only in `load_config()`. A test reads and validates the real `config.yaml`.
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
- **Training play: a separate flag, kept out of the score.** It finds accounts whose users dictate heavily but barely use the power features (snippets, custom dictionary, command mode), so sales can offer free training as a way in.
  - An account qualifies when, over the last 14 days, its average words per active user is at least `training.min_words_per_user` **and** the share of active users who used any power feature is at most `training.max_feature_adoption`. It also needs at least `min_active_users`. All three thresholds are in `config.yaml`.
  - Accounts with an open opportunity are excluded, as in the main list.
  - It gets its own why-now line, e.g. "Heavy dictation (about 3,800 words per user per day) but only 1 of 9 active users has tried snippets, dictionary or command mode."
  - Output: a separate "Training play" section in the console and `runs/<as_of>_training.csv`, sorted by words dictated. An account can be on both lists.
- Output: `runs/<as_of>.csv` (rank, domain, company, score, the four signals, why_now), plus a console table.
- CLI: `uv run pql-scorer score --data data/ [--as-of 2026-12-01]`
- As built: settings live under `scoring` (`top_n`, `min_active_users`, `active_users_cap`, `growth_cap`, `growth_floor_words`), `size_bands` and `training` in `config.yaml`, all validated. On seed 42 all 8 hot accounts rank 1–8, Acme appears once with both domains, and the training list is exactly the 3 planted accounts.
- **Open question:** an "active user" is anyone with one event in 14 days. On seed 42 a dormant account (6 users, one visit each, mostly last week) reaches rank 21. Counting only users active on 2+ days, or raising `growth_floor_words`, would stop that; it's a product call. Compared over 21 seeds: a 2-day rule keeps every hot account's rank and removes that rare dormant case, but leaves out about 8 more accounts per run and doesn't count half of users who signed up in the last 3 days. Default left at 1 day pending a decision.
- Tests (hand-built fixtures in `conftest.py`, not the generator): each signal's math, zero last-week usage, caps, open-opportunity exclusion, a weight change in config changing the ranking, top-N cutoff, why-now text; for the training play, each threshold edge, the flag never changing the score, and its why-now text.

## PR 4: Diff vs last run (`feat/diff`)
- `diff.py`: find the newest file in `runs/` dated before the current run and add a `new_to_top_n` column (true if the domain wasn't in the previous top N).
- Console output adds a "New this run" section. With `--only-new`, only new accounts are printed or written.
- If there's no previous run, everything is marked new and a note says so.
- Tests: new, staying and dropped accounts; no previous file; the previous file is chosen correctly when there are several.
- As built: `--only-new` filters only what's printed. The run file always keeps the full top list with the `new_to_top_n` column; if it held only new accounts, the next run would compare against a partial list and wrongly flag returning accounts as new. Accounts match the previous run on any shared domain, so adding an alias between runs doesn't make a company look new.

## PR 5: CI (`ci/github-actions`)
- `.github/workflows/ci.yml` runs on push and PR: `astral-sh/setup-uv`, `uv sync --locked`, `uv run pytest`, then a smoke test: `pql-scorer generate` followed by `pql-scorer score` on the fresh data.
- I'd also add `ruff check` and `ruff format --check`. It's optional; tell me if you don't want it.
- As built: runs on pushes to `main` and on every pull request (not on every branch push, which would run twice for PR branches). Uses `actions/checkout@v7` and `astral-sh/setup-uv@v10.4.2` (setup-uv has no moving `v10` tag; the first CI run failed on it). The smoke test checks the run file has 25 rows and the training file isn't empty. Ruff (approved) is a dev dependency; CI runs `ruff check` and `ruff format --check` before the tests. Rules: pycodestyle errors, pyflakes, import order, bugbear and pyupgrade, with 120-character lines.

## Verification
- Step 0 (tonight): `uv sync` and `uv run python -c "import pql_scorer"` succeed, `git log` shows one commit, and `git show --stat HEAD` lists only the bootstrap files (`pyproject.toml`, `uv.lock`, `.python-version` if uv creates one, `README.md` if uv creates one, `src/pql_scorer/__init__.py`, `.gitignore`, `CLAUDE.md`, `PLAN.md`).
- After each PR: `uv run pytest` passes.
- End-to-end after PR3: `uv run pql-scorer generate --seed 42 --out data/ && uv run pql-scorer score --data data/`. Check that the planted growing teams rank near the top, open-opportunity and gmail accounts are absent, the two-domain company shows up once with both domains, and each row has a sensible why-now line.
- After PR4: run `score` twice with different `--as-of` dates and confirm only the new accounts are flagged.
- After PR5: CI is green on the PR.
