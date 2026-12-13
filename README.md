# pql-scorer

Turns product-usage data into a ranked list of accounts sales should talk to (product-qualified leads). See `PLAN.md` for the build plan.

## Setup

```bash
uv sync
uv run pytest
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
