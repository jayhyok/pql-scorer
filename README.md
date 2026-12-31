# pql-scorer

Turns product-usage data into a ranked list of accounts sales should talk to (product-qualified leads). See `PLAN.md` for the build plan.

## Setup

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .   # lint, as CI does
```

## Product signals v2: segments, two alerts, one owner

```bash
./demo_v2.sh                 # the whole flow on synthetic data, about two minutes
DEMO_PAUSE=3 ./demo_v2.sh    # same, with a pause before each step
DEMO_INTERNAL=1 ./demo_v2.sh # also shows a change of segment cutoffs (an internal check)
DEMO_SHORT=1 DEMO_PAUSE=8 ./demo_v2.sh   # short mode for a two-minute recording, every line within 120 characters
```

The demo runs on `generate-v2-data --demo` (the base data plus demo accounts A-2001 up, mock opportunities and each contact's plan) and 20 made-up Talk to Sales requests in `demo/v2_requests/requests.csv`, in the live form's fields, with a made-up lookup in `demo/v2_requests/enrichment.csv` (`route-inbound-v2 --enrichment`). The order: data, inbound requests, adoption alerts, the warm outbound list, quality checks.

v2 is a simpler design, built after feedback on v1. It answers one question for each account: does a rep need to act now, and which rep?

This is a prototype on synthetic data. It has no live CRM, enrichment or email. Every threshold, segment cutoff and AE assignment is a placeholder, not Wispr policy.

| What happens | Where it goes |
|---|---|
| **Stated need** (the clearest signal): a known contact, or a sender whose email domain belongs to just one account, asks for something on the need list, such as SCIM or audit logs | Alert to the account's Sales owner (or, with none, an AE picked by round robin from its segment, for a person to confirm), listing every need with its date, plus a mock email and Slack message that is never sent |
| **"Other" with text:** a sales-facing question such as pricing or billing / a support question such as an open ticket | To the AE with no alert / to Support, not Sales (a keyword list in config, a placeholder) |
| **Already owned (mock opportunities, `--demo` data):** an account with an Open opportunity (an existing sales conversation) / a Closed Won and no Open one (an Enterprise customer) | `existing_conversations.csv`, for that AE / `customer_requests.csv`, for the customer engagement manager. Neither gets AE routing, round robin, an alert or a message. Only an Enterprise customer's expansion request (the pricing help topic, or a phrase such as "more seats") goes to the AE, labeled "Expansion", with no alert. Support requests still go to Support. Neither kind of account gets an adoption alert (it is held) or a place on the warm outbound list |
| **Adoption:** daily users reach 20% of employees (never below 50 people, never above 1,000) | Alert to the account's Sales owner |
| **Growth:** more active people than up to 90 days ago (the most it compares), or since the first snapshot for newer accounts | The **warm outbound list**: accounts growing via self-serve that sales can help convert sooner to the enterprise plan. Accounts with an alert in the same run are left off: an adoption alert, or a stated-need alert when the list is given that run's inbound output (`--inbound`, as the demo does). A request that made no alert doesn't remove an account. Only accounts near the top of their segment's size range, where the estimated contract value should be higher: at least half the segment's max (SMB 250, MM 1,250, Enterprise 5,000; no minimum for Strategic). That half is an untested placeholder. Weekly, up to 20 accounts per AE, worked when an AE has time or needs more pipeline. Optional to work and never an alert |
| **Unclear:** an unknown sender on a personal, shared or unknown domain, a request whose only need is "Other" with unclear text or isn't on the list, two Sales owners, or an invalid employee count | A review file for RevOps |

A "daily user" is someone active on 10 or more different dates in a 14-day window. The window ends on a fixed date, 2026-12-15, so every run gives the same result.

Two cases need care. An account with an invalid employee count can still send an alert while a person checks its size. The case goes to review instead of a rep if the account has no single current owner. The same happens if two contact records share an email: for adoption, any two on the account; for a stated need, the sender's own.

**What changed from v1**
- **Segments own the rules.** SMB, MM, Enterprise and Strategic each have their own block in `config.yaml`. All four start with the same values. You can change a rule, move a size cutoff, add a segment or merge two without touching the Python.
- **One Sales owner per account.** Each AE covers one segment. If an account's size puts it in another segment, the alert still goes to its current AE, and RevOps gets a review item. Nothing is reassigned automatically.
- **Simpler data.** Accounts and contacts link by a stable `account_id`. Team is a field on the contact, and there is no department object. An email domain is a clue for a reviewer, except that since 2026-12-30 a domain claimed by exactly one account routes an unknown sender to that account's AE (a placeholder rule in config).
- **Fewer alerts.** Growth alone doesn't interrupt a rep.

**What the AE sees.** Each mock message is labeled lines: why you, the need, the requester (with a made-up lookup of title, department and LinkedIn), the form answers (with the form's company size beside our employee count when they differ), the company, usage, the plans of the users signed up on the email's domain ("Pro - 14 users, Free - 98 users") and the account's last Closed Lost with its reason. `request_context.csv` has the same for every request. The plans, the lookup and the form fields other than the help topic are display only.

**How it's checked.** The demo ends with 16 quality checks on the output files, such as "every alert has one current Sales owner (or a round-robin AE from its segment)" and "every routed request has one mock message, never sent". They work out segments, thresholds and owners again without using the rule code. They still read the daily-user counts from the rule code's output, so they would miss a mistake in that count.

**Known limits**
- **It keeps no history between runs.** Each new run can alert again on the same request or the same adoption. The next step is a record of alerts already sent.
- **Round robin restarts every run.** With no history, the first AE in a segment gets the first unowned request of every run.
- **It assumes complete usage data.** A missing day counts as no activity, which is not safe for a real export.
- **The thresholds are untested.** They need to be checked against accounts that actually upgraded.
- **Segments don't have different rules yet.** Job titles by segment are the likely first difference.
- **Stated need is a proposed field.** The form options (company size, number of users, role, help topic) are the live form's as of 2026-12-29, copied by hand from the public form. Stated need, its list and the Other text are not on the live form; `v2.stated_need_list` is unverified.
- **Opportunities, plans and the lookup are made up.** No churn data: every Closed Won counts as a current Enterprise customer. The loss reasons and the expansion words are placeholders in config.

`PLAN.md` has the full rules, the decisions behind them and the open questions.

## Product signals v1: four alerts (`pql-scorer alerts`)

```bash
./demo.sh            # generate the demo data, then run the alerts
./demo.sh --tests    # same, after running the alert tests
```

This is the alert design from the GTM case study (Q2 and Q3). Four alerts create work; six ranking factors only order it; company size and the named list decide who owns it. Each account gets a one-line reason with a next step. Every threshold and weight is in the `alerts` block of `config.yaml`, and the thresholds are low-confidence starting points to calibrate on accounts that actually converted.

| Alert | Fires when (starting point) | Next step |
|---|---|---|
| Named account activity | a named account has any new signup, workspace or page visit in 7 days | help the first user; find the buyer |
| Team adoption | 15+ daily users (5+ days a week) on one team; 15+ company-wide under 100 employees; or 10%+ of employees daily, whichever comes first | reach that team's leader with their own usage |
| Consolidation | 2+ paid workspaces or 2+ billing owners, no company plan | admin review: one plan, one bill, admin controls |
| Security or admin interest | SSO, SCIM or HIPAA pages, admin limit hit, admin settings or a security ticket in 14 days | send the security pack; bring in IT |

**Ranking factors** (weights in `config.yaml`): self-paid Pro upgrades across the domain, daily over weekly use, work apps (Slack, Teams, IDE, Jira, work email) over personal, Flow + Notetaker over one product, words dictated (volume and week-over-week rise), and target personas (engineering, AI/ML, product, security, innovation, or a head-of-AI title). Score = 100 × Σ weight × factor, each factor 0 to 1.

**Routing:** named accounts go to their named AE first, whatever the score. Companies under 50 employees go to the self-serve path. Everyone else goes to the AE queue, ranked. A Talk to Sales request is never scored: it is listed for a person to triage.

**Data** (`pql-scorer generate-alerts-data`, written to `data/alerts/`): `accounts.csv` (with the named list and AE), `users.csv` (department, title, plan, who pays), `usage.csv` (per user, day, product and app: counts only, never content), `workspaces.csv` (plan, billing owner) and `web_events.csv` (security pages, admin limits, Talk to Sales). Twelve scripted companies each show one rule (see `_truth.csv`), surrounded by 24 quiet filler companies that never fire. Output goes to `runs/alerts_<as_of>.csv`.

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
