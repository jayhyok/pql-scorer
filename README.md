# pql-scorer

Turns product-usage data into a ranked list of accounts sales should talk to (product-qualified leads). See `PLAN.md` for the build plan.

## Setup

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .   # lint, as CI does
```

## Product signals v2: segments, three buckets of signals, one owner

```bash
./demo_v2.sh                 # the whole flow on synthetic data; in a terminal it waits for Enter between parts
DEMO_PAUSE=0 ./demo_v2.sh    # straight through, with no waiting (a number of seconds pauses before each step)
DEMO_INTERNAL=1 ./demo_v2.sh # also shows a change of segment cutoffs (an internal check)
DEMO_SHORT=1 DEMO_PAUSE=8 ./demo_v2.sh   # short mode for a two-minute recording, every line within 120 characters
DEMO_REQUESTS=demo/v2_requests ./demo_v2.sh   # all 20 made-up requests on today's form
DEMO_COLOR=0 ./demo_v2.sh    # no color (1 forces it on; by default only a terminal gets color, and NO_COLOR is respected)
```

The demo runs on `generate-v2-data --demo` (100 made-up accounts, mock opportunities, plans, workspaces, admin clicks and sign-ups) and 11 made-up Talk to Sales requests in `demo/v2_requests_11/requests.csv`, with a made-up lookup in `enrichment.csv` next to it. They are examples of accounts that came in through Talk to Sales. The form and its workflow are not built: in the proposal, the first page asks only for the work email, the rest is looked up in real time, and later pages ask for the request type and only what is missing or uncertain. `demo/v2_requests/` has 20 requests in the live form's fields, and the tests run both. In a terminal, the demo stops for Enter before each step and between the parts of steps 2 to 4 (Ctrl-D shows the rest without stopping); piped output, CI or a `DEMO_PAUSE` value runs unattended. It reads best at 120 columns or more. The order: data, clear inbound signals, high-intent signals, high-fit signals, quality checks. The accounts and their 61/21/10/8 split are made-up fixtures, not market data.

v2 is a simpler design, built after feedback on v1. It answers one question for each account: does a rep need to act now, and which rep?

This is a prototype on synthetic data. It has no live CRM, enrichment or email. Every threshold, segment cutoff and AE assignment is a placeholder, not Wispr policy.

| What happens | Where it goes |
|---|---|
| **Clear inbound signals: stated needs** (the clearest signal): a known contact, or a sender whose email domain belongs to just one account, asks for something on the need list, such as SCIM or audit logs | Alert to the account's Sales owner (or, with none, an AE picked by round robin from its segment, for a person to confirm), listing every need with its date, plus a mock email and Slack message that is never sent |
| **New company** (since 2026-12-31): an unknown sender whose email domain no account claims | An AE picked by round robin from the segment the form's company size gives (blank: SMB), labeled "New company", with no CRM account created; a person confirms. A second request from the same domain goes to the same AE; if it gives another size, the earliest request's size decides and the reason says so. The same need rules apply: a listed need alerts, a support ticket goes to Support, an unclear "Other" to RevOps |
| **Small orgs** (since 2026-12-31): a Talk to Sales request from an SMB company under 100 employees, by our count or, for a new company, by the form | Never a rep, to protect AE time: a sales question goes to a sales agent (automated, proposed, not built), anything else to self-serve. Support, an open opportunity and a customer's request still come first. A new sign-up there makes no high-fit alert either, even by a high-fit contact |
| **"Other" with text:** a sales-facing question such as pricing or billing / a support question such as an open ticket | To the AE with no alert / to Support, not Sales (a keyword list in config, a placeholder) |
| **Already owned (mock opportunities, `--demo` data):** an account with an Open opportunity (an existing sales conversation) / a Closed Won and no Open one (an Enterprise customer) | `existing_conversations.csv`, for that AE / `customer_requests.csv`, for the CSM. Whatever the request asks for, whoever already has the account gets an alert in the request's own words and a mock message: that AE (`stated_need`), or the CSM (`customer_request`). No new assignment, round robin or opportunity. With no single current AE or CSM, nobody is guessed: RevOps gets an `alert_owner_missing` review row. An Enterprise customer's expansion request (the pricing help topic, or a phrase such as "more seats") goes to the AE instead, labeled "Expansion", with a stated-need alert. Support requests still go to Support. Neither kind of account gets a high-intent alert (it is held) or a high-fit alert |
| **Closed lost recently** (since 2026-12-31): the account's latest Closed Lost is 0 to 30 days before as-of, or within a window its account owner set (`closed_lost_pause_days` in the mock CRM; 0 means no pause) and a manager approved (`closed_lost_pause_approved`). A window with no approval is ignored and goes to review | Paused: no high-intent alert (it is held) and no high-fit alert. A new inbound request still goes to the AE as usual, with a stated-need alert for a listed need, and its message says the account was closed lost recently, with the date and reason. The pause still holds after that request. An Open opportunity or a Closed Won comes first. 30 days is a placeholder, set per segment and the same in all four for now |
| **High-intent signals from existing workspaces and users** (since 2026-12-31, only when the data has the files): a workspace admin clicked an Enterprise feature (SCIM, audit logs, MDM, usage by person) in the last 14 days and nobody from the account has sent a Talk to Sales request since / 2 or more workspaces with 3 or more active people each / **adoption spreading** past the first workspace: 3 or more people signed up in another one in 14 days / a **heavy user or admin moved** here from another company and signed up with the new work email / a **usage dip**: a workspace of 5 or more people dictated 30% or more fewer words than the week before | One alert per account to its Sales owner, naming every signal with its evidence and dates. For a dip, the AE asks the admin first if it was planned; if not, it is a reason to offer usage by person. Held for review, not sent, for an open opportunity, an Enterprise customer, a recent closed lost, no single Sales owner, an invalid employee count or two contacts sharing an email. Only the click signal looks at requests |
| **High-fit signals: new users and workspaces** (since 2026-12-31): today, a high-fit contact signed up (a title with chief, VP, vice president, SVP, EVP, CEO, CFO, CIO, CISO, COO, CRO, CTO, head, director, IT, procurement or security, as whole words), or a first user or new workspace started at a high-fit account (the top 20% of its segment by employee count) | A real-time alert to the account's Sales owner, naming the person and why. There is no list to work through. Enterprise and Strategic alert on high-fit contacts only, to avoid noise. The prototype plays one day and is started by hand; a live version would run on each sign-up. No alert, with the reason in `not_alerted.csv`: a small org, no single Sales owner, a duplicate identity, an invalid count, an open opportunity, an Enterprise customer, a recent closed lost, or another alert in the same run |
| **Unclear:** an unknown sender on a personal or shared domain (or a domain two accounts claim), a contact with no account link, two contacts with one email, a malformed address, a request whose only need is "Other" with unclear text or isn't on the list, two Sales owners, or an invalid employee count | A review file for RevOps |

**The earlier adoption alert, off by default:** daily users reaching 20% of employees (never below 50 people, never above 1,000). `v2.adoption_alert: true` in `config.yaml` turns it back on; its code and tests are kept, and daily users stay in `account_metrics.csv` as context. No rule reads the usage snapshots any more.

A "daily user" is someone active on 10 or more different dates in a 14-day window. The window ends on a fixed date, 2026-12-15 in `config.yaml`, so every run gives the same result. The demo plays 2026-12-31 as today, on a copy of the config in its run folder.

Two cases need care. An account with an invalid employee count can still send a stated-need alert while a person checks its size (its high-intent alert is held). The case goes to review instead of a rep if the account has no single current owner. The same happens if two contact records share an email: for the high-intent alert, any two on the account; for a stated need, the sender's own.

**What changed from v1**
- **Segments own the rules.** SMB, MM, Enterprise and Strategic each have their own block in `config.yaml`. All four start with the same values. You can change a rule, move a size cutoff, add a segment or merge two without touching the Python.
- **One Sales owner per account.** Each AE covers one segment. If an account's size puts it in another segment, the alert still goes to its current AE, and RevOps gets a review item. Nothing is reassigned automatically.
- **Simpler data.** Accounts and contacts link by a stable `account_id`. Team and department (since 2026-12-31, display only) are fields on the contact, and there is no department object. An email domain is a clue for a reviewer, except that since 2026-12-30 a domain claimed by exactly one account routes an unknown sender to that account's AE (a placeholder rule in config).
- **Fewer alerts.** Daily use or growth alone doesn't interrupt a rep.

**What the AE (or the CSM) sees.** Each mock message is labeled lines: why you, the need, the requester (with a made-up lookup of title, department and LinkedIn; the department is the contact record's when it has one, and says which), the form answers (with the form's company size beside our employee count when they differ), the company, usage, the plans of the users signed up on the email's domain ("Pro - 14 users, Free - 98 users") and the account's last Closed Lost with its reason (plus a "Closed lost recently" line while the account is paused). `request_context.csv` has the same for every request. The plans, the lookup and the form fields other than the help topic are display only.

**How it's checked.** The demo ends with 21 quality checks on the output files, such as "every alert has one current Sales owner (or a round-robin AE from its segment; for a customer request, its one CSM)" and "every request routed to an AE, or alerted to its account's AE or CSM, has one mock message, never sent". They work out segments, owners, the signals with their evidence, valid holds, small orgs and today's high-fit sign-ups again from the inputs, without using the rule code. For the adoption alert, when it is on, they still read the daily-user counts from the rule code's output, so they would miss a mistake in that count.

**Known limits**
- **It creates no opportunities.** In the proposal, a verified inbound request creates one in the CRM when the account has none open. High-intent and high-fit signals are alerts only, and create one only if the rep accepts. None of that is built.
- **It keeps no history between runs.** Each new run can alert again on the same request, on the same admin click until it leaves the 14-day window or somebody from the account asks for Sales, and on the same workspaces for as long as they stay active. A high-fit alert is about one day's sign-ups, so running the same day twice repeats it. The next step is a record of alerts already sent.
- **Round robin restarts every run.** With no history, the first AE in a segment gets the first unowned request of every run, and a new company's second request in a later run may get another AE.
- **It assumes complete usage data.** A missing day counts as no activity, which is not safe for a real export.
- **The thresholds are untested.** They need to be checked against accounts that actually upgraded.
- **Click logging is an assumption.** Whether Wispr logs an admin's clicks on Enterprise features like this isn't known. There are dates but no times, so a request on the same day as a click counts as since. Usage has no workspace either, so each contact is in one workspace.
- **High-fit depends on the accounts in the data.** It is a ranking within the list of accounts given, so adding or removing accounts moves the cutoff. Accounts the same size as the last one in are in too.
- **High-fit titles match whole words only.** The list is in config, and includes "vice president", SVP, EVP and the common C-level abbreviations (CEO, CFO, CIO, CISO, COO, CRO, CTO). Other titles don't match until they are added, and "Program Coordinator" doesn't match COO.
- **High-fit uses size only.** The proposal also names industry, but the account data has none.
- **A person's move is an assumption.** The data links the old and new contact; whether Wispr can tell they are the same person isn't known.
- **A dip compares one week with the week before.** A holiday can look like a dip, so a live version needs more history.
- **Segments don't have different rules yet.** Job titles by segment are the likely first difference.
- **Stated need is read from the form's answers by hand, in this data.** The form options (company size, number of users, role, help topic) are the live form's as of 2026-12-29, copied by hand from the public form. The form already asks what we can help with and has a free text field for anything else; `stated_need` is the need taken from those answers, already matched to the list in this synthetic data, and `other_text` is the part of the anything-else answer that explains an "Other" need. Neither is a new form field. Reading the need from the free text is a next step, not built. `v2.stated_need_list` is still a placeholder.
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
