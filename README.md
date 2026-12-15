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

## Scoring

```bash
uv run pql-scorer score --data data/ [--as-of 2026-12-01] [--config config.yaml] [--runs runs/]
```

Prints the top accounts with a one-line "why now" each, plus a separate **training play** list (heavy dictation, little use of snippets, custom dictionary or command mode). It writes `runs/<as_of>.csv` and `runs/<as_of>_training.csv` (gitignored). `--as-of` defaults to the latest event date.

Each account gets four signals, each scaled 0–1 against fixed caps in `config.yaml`: active users in the last 14 days, week-over-week growth in words dictated, share of users on Pro, and company-size fit. The score is `100 × Σ weight × signal`. Accounts with an open opportunity, or with fewer than `min_active_users` active users, are left out. All weights, caps and thresholds live in `config.yaml`.

**`--as-of` and the observed event dates.** The score looks at the 14 days up to `--as-of`. The input's earliest and latest event dates show what was *observed*, not what the export covers: a quiet stretch with no usage looks the same as days the export left out.

- **Inside the observed dates:** scored and saved as usual, including sparse runs and runs where no account qualifies.
- **Inside, but the 14-day window reaches before the first observed event:** allowed, with a warning that usage on those earlier days is missing if the input doesn't cover them.
- **Outside the observed dates (coverage unknown):** scored, but **not saved** unless you confirm the date is intended, because the next run compares against saved runs. Use `--allow-outside-observed-range` on the command line, or `write_run(result, runs_dir, allow_outside_observed_range=True)` from Python. The printed report then notes that the date is outside the observed range.
- **Unsupported:** a malformed date, or no usage events at all with no `--as-of` to score.

**How runs are saved.** Both files are written under hidden temporary names first, then swapped into place one at a time: the training list first, the top list (the file the next run compares against) last. If saving fails, for example because the disk is full or a file is locked, the swap is undone and the run files for that date are exactly as they were. An earlier same-date run is kept, and no new or half-written top list appears. Rerunning the same command saves the run again.

This is not a two-file transaction:
- If the process is killed or the machine loses power between the two swaps, the new training list can sit next to the old top list. The top list itself is always either completely old or completely new.
- If undoing a failed swap also fails, the error names the training file that may be from the failed run, and where its previous version was kept.
- Two runs saving the same date at the same time can mix files.
- After a hard kill, hidden `.…tmp` or `.…bak` files may be left in the runs folder. They are never read as runs and are safe to delete.

**Limitations.**

- **Plans are current, not historical.** `users.csv` has each user's plan today. A past-dated run ignores users who signed up after `--as-of`, but it can't know whether a user was on Pro back then.

## Comparing with the last run

Each `score` run compares its top list with the newest earlier run in `runs/` and prints which accounts are new to the list and which dropped out. Accounts match on any shared domain, so adding a domain alias doesn't make a company look new. The run file's `new_to_top_n` column marks new accounts; on the first run, every account counts as new.

```bash
uv run pql-scorer score --data data/ --only-new   # print only accounts new since the last run
```

`--only-new` filters what's printed. The run file still holds the full list, because the next run compares against it.

**Run order matters.** Each run compares against the newest saved run dated *before* it, and its `new_to_top_n` flags are fixed when it is written. If you later add or redo a run for an earlier date (a backfill), newer run files are not recalculated: their flags still reflect the comparison made when they were written. To rebuild a consistent history, rerun the dates in order from oldest to newest.

A damaged previous run file (rows that don't match the header, or an empty domain) stops the run with the file and line, rather than guessing. Fix or remove that file and rerun.
