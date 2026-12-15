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

**`--as-of` and the observed event dates.** The score looks at the 14 days up to `--as-of`. The input's earliest and latest event dates show what was *observed*, not what the export covers: a quiet stretch with no usage looks the same as days the export left out.

- **Inside the observed dates:** scored and saved as usual, including sparse runs and runs where no account qualifies.
- **Inside, but the 14-day window reaches before the first observed event:** allowed, with a warning that usage on those earlier days is missing if the input doesn't cover them.
- **Outside the observed dates (coverage unknown):** scored, but **not saved** unless you confirm the date is intended, because the next run compares against saved runs. Use `--allow-outside-observed-range` on the command line, or `write_run(result, runs_dir, allow_outside_observed_range=True)` from Python. The printed report then notes that the date is outside the observed range.
- **Unsupported:** a malformed date, or no usage events at all with no `--as-of` to score.

**How runs are saved.** Both files are written under hidden temporary names first. Any existing same-date files are copied to hidden backups. Then the files are swapped into place one at a time: the training list first, the top list (the file the next run compares against) last.

Each swap replaces a whole file at once, so a reader never sees a half-written file. The two swaps are separate, though: while a save is running, someone looking at the folder can briefly see the new training list next to the old top list.

If saving fails, for example because the disk is full or a file is locked, each swap that happened is put back. That includes a swap that completed just before the error. Each undo step is checked on disk rather than assumed. **When the undo succeeds**, the command reports that the run files for that date are as they were before the save: an earlier same-date run is kept, and no new or half-written top list appears. Rerunning the same command saves the run again.

This is not a two-file transaction:
- **If an undo step fails, or its outcome can't be confirmed,** the error says which files may be from the failed run, including the top list when that is the case. Their backups are kept and named. It does not claim the files are unchanged.
- **A kill or power loss during a save, or during its undo, skips the undo.** The two files can then be mismatched, or the top list can be the new one.
- **Saves are not coordinated.** Two saves of the same date into the same runs folder at the same time can mix files, and one save's undo can put back files over the other's. Run one save per runs folder at a time.
- **Hidden files can be left after a hard kill.**
  - `.<run file>.<random>.tmp` files are unfinished output from that save and are never read as runs.
  - `.<run file>.<random>.bak` files are copies from *before* that save. One may be the only remaining copy of the previous run, so keep it. A kill *while the backup was being copied* can leave it incomplete, though: compare it with the run file, and check that it has a header and complete rows, before restoring it by copying it over the run file.

**Limitations.**

- **Plans are current, not historical.** `users.csv` has each user's plan today. A past-dated run ignores users who signed up after `--as-of`, but it can't know whether a user was on Pro back then.

## Comparing with the last run

Each `score` run compares its top list with the newest earlier run in `runs/` and prints which accounts are new to the list and which dropped out. Accounts match on any shared domain, so adding a domain alias doesn't make a company look new. The run file's `new_to_top_n` column marks new accounts; on the first run, every account counts as new.

```bash
uv run pql-scorer score --data data/ --only-new   # print only accounts new since the last run
```

`--only-new` filters what's printed. The run file still holds the full list, because the next run compares against it.

**Run order matters.** Each run compares against the newest saved run dated *before* it, and its `new_to_top_n` flags are fixed when it is written. If you later add or redo a run for an earlier date (a backfill), newer run files are not recalculated: their flags still reflect the comparison made when they were written. To rebuild a consistent history, rerun the dates in order from oldest to newest.

**Damaged earlier runs stop the run instead of being guessed at.** The run stops with an error, and nothing is saved, if the earlier run file meets any of the conditions below. The error names the file, plus the line number when the problem is in the header or a row; problems with the whole file or the folder have no line number.
- has rows that don't match the header, an empty domain, or an account (any of its domains) listed twice
- repeats a header column
- has a rank that isn't a unique positive whole number of at most 9 digits
- isn't UTF-8 text
- can't be read, or the runs folder can't be read

**Choosing which run to compare against never guesses.** A run counts as the first run in two cases: the runs folder doesn't exist yet, or it is a usable folder with no run file dated before `--as-of`. A `--runs` path that is a file, a broken or looping link, or unreadable is an error. So is a run-like file name with an impossible date, such as `2026-11-31.csv`, because then the latest run can't be determined.

The newest run dated before `--as-of` is checked on disk. If it's a broken link, a folder, or unreadable, the run stops instead of quietly comparing against an older run. Older oddities don't affect the choice, and a link to a valid run file is followed.

Fix the file or move it out of the runs folder, then rerun.

These still count as valid comparison bases:
- a header-only file: a run where no account qualified, so everything this run counts as new
- older files without `rank` or `domains` columns
- files with extra columns
- files with ranks out of order
- files saved with a UTF-8 BOM by a spreadsheet app

Hidden `.tmp` and `.bak` files are never read as runs.
