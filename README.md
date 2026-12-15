# pql-scorer

Turns product-usage data into a ranked list of accounts sales should talk to (product-qualified leads). See `PLAN.md` for the build plan.

## Setup

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .   # lint, as CI does
```

## Synthetic data

All data is made up. Generate it with:

```bash
uv run pql-scorer generate --seed 42 --out data/ [--as-of 2026-12-01]
```

This writes four files to `data/` (gitignored):

| File | Contents |
|---|---|
| `accounts.csv` | domain, company_name, employee_count, industry, has_open_opportunity |
| `users.csv` | user_id, email, signup_date, plan (free/pro), last_active_date |
| `events.csv` | user_id, date, words_dictated, apps_used, snippets_used, dictionary_words_added, command_mode_used |
| `_truth.csv` | the pattern planted in each domain, for checking results by eye; the scorer never reads it |

The same seed and date always produce identical files. Company domains use the reserved `.example` TLD; personal-email users have obviously fake names (`synthetic.user.0042@gmail.com`).

## Scoring

```bash
uv run pql-scorer score --data data/ [--as-of 2026-12-01] [--config config.yaml] [--runs runs/]
```

Prints the top accounts with a one-line "why now" each, plus a separate **training play** list (heavy dictation, little use of snippets, custom dictionary or command mode). It writes `runs/<as_of>.csv` and `runs/<as_of>_training.csv` (gitignored). `--as-of` defaults to the latest event date.

Each account gets four signals, each scaled 0–1 against fixed caps in `config.yaml`: active users in the last 14 days, week-over-week growth in words dictated, share of users on Pro, and company-size fit. The score is `100 × Σ weight × signal`. Accounts with an open opportunity, or with fewer than `min_active_users` active users, are left out. All weights, caps and thresholds live in `config.yaml`.

## Comparing with the last run

Each `score` run compares its top list with the newest earlier run in `runs/` and prints which accounts are new to the list and which dropped out. Accounts match on any shared domain, so adding a domain alias doesn't make a company look new. The run file's `new_to_top_n` column marks new accounts; on the first run, every account counts as new.

```bash
uv run pql-scorer score --data data/ --only-new   # print only accounts new since the last run
```

`--only-new` filters what's printed. The run file still holds the full list, because the next run compares against it.
