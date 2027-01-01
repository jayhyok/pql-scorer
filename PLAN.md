# Plan: pql-scorer in 5 PRs

## Context
RevOps needs a ranked list of accounts that sales should contact, based on product usage (PQLs). The repo is empty apart from an uncommitted `CLAUDE.md`. We'll build it in 5 small PRs, following the CLAUDE.md rules: weights live in `config.yaml`, no real data or secrets, one feature per branch and PR.

## Status
All five PRs are merged into `main`. Step 0 and PR 1 (#1) came first. PRs 2–5 were built as stacked branches and merged bottom-up with merge commits on 2026-12-15: #2 `feat/load-rollup` (`9341dd9`), #3 `feat/scoring` (`2b5df59`), #4 `feat/diff` (`9a4316c`) and #5 `ci/github-actions` (`a154e77`). CI passed on `main` at `a154e77`.

Follow-ups:
- **Done (local branch, not yet a PR):** this status update, CI concurrency and a job timeout, and multi-seed generator tests. See the PR 1 and PR 5 notes.
- **Done (2026-12-17, straight to `main`):** product signals v1, `pql-scorer alerts`: the case study's four alerts, six ranking factors, self-serve routing under 50 employees, and a one-line reason per account, on its own scripted synthetic data. See the README.
- **Open:** the active-user definition. It's a product decision; see the PR 3 open question.
- **In progress: product signals v2.** On `main` up to 47b8a11 (2026-12-29): Days 3-5b, segments, the "adoption" rename, the warm outbound list and its size filter, the demo and quality checks. Added 2026-12-30: the demo feedback (below: domain routing, Other by its text and Support, round robin, mock messages, the 90-day maximum, alerts leave accounts off the list, 14 checks, `DEMO_SHORT=1`). Added later on 2026-12-30: form, lookup, plans and opportunities on inbound requests (below; opportunities change routing, 16 checks). Added 2026-12-31: the closed lost pause, new companies, the 100-account demo, and (local, for review) the three buckets of signals (below: "Three buckets"), 21 checks. Added 2027-01-01 (local, for review): owner alerts. See "Product signals v2" below. v1 (scoring, diff, `alerts`, `demo.sh`) is unchanged.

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

- **Multi-seed robustness check (follow-up, done).** The generator's invariants now run on 14 fixed seeds, including 0 and 42, instead of seed 42 only. The earlier attempt's "fails on every seed, including 42" result came from that harness; run directly, seed 42 passes. The real finding was seed sensitivity in one check. Training-play accounts were required to average at least 2× a typical steady account, but each user's volume is random and these accounts have only 5–10 users. Over 100 seeds, 29 had an account under 2×; over 1,000 seeds the lowest was 1.29× (pooled 1.53×). A few seeds also had one steady account with no feature use.
  - **Across seeds:** each training account must reach ≥ 1.2× the steady median and the three pooled ≥ 1.4×, with near-zero power-feature use (at most one use) and ≥ 80% of steady accounts using features. These bounds come from the 1,000-seed sweep with margin; they're checked on the 14 listed seeds, not proven for every seed.
  - **Seed 42 only:** the original 2× check is kept as a separate test, because the documented results use seed 42.
  - **Generator unchanged,** so the seed-42 data and results are the same. Breaking the generator in the training words, training feature use, hot growth or domains fails these tests on every seed.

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
- **Open question: what counts as an active user (default unchanged: 1+ day in the last 14).** On seed 42 a dormant account (6 users, one visit each, mostly last week) reaches rank 21. Several definitions were compared on synthetic seeds 1–20 and 42, changing only the active-user count. Totals over 21 runs:

  | Rule | Hot in top 8 (of 168) | Dormant in top 25 | Declining in top 25 | Left out for too few active | Top-25 changes vs current | Users who signed up in the last 7 days who are counted |
  |---|---|---|---|---|---|---|
  | **14 days, 1+ day (current)** | 165 | 1 | 26 | 240 | — | 667/667 |
  | 14 days, 2+ days | 165 | 0 | 22 | 410 | 10 | 513/667 |
  | 7 days, 1+ day | 166 | 0 | 18 | 329 | 10 | 667/667 |
  | 28 days, 1+ day | 165 | 3 | 27 | 171 | 3 | 667/667 |
  | 28 days, 2+ days | 164 | 0 | 27 | 295 | 5 | 513/667 |

  **Recommendation: keep 14 days, 1+ day,** until there is a product basis to change it.
  - Finding growing accounts, the main job, is the same under every rule.
  - It counts every new user immediately. Growing accounts often add people in the last week or two, and a 2-day rule misses 23% of those users.
  - It leaves out the fewest real accounts apart from 28 days. 28 days drops fewer but lets more dormant and declining accounts through.
  - It matches the 14 days the growth signal already spans (this week plus last week), and `active_users_cap` (10) was set for a 14-day count.
  - Its costs are small: about 0.4 more declining accounts per top 25 than a 7-day window (26 vs 18 over 21 runs), and the rare dormant case (1 in 21 runs).
  - A 7-day window looks best on paper, but it duplicates the week-over-week growth signal and drops users who dictate weekly rather than daily. The synthetic generator barely models those users (it uses high daily activity rates), so these numbers can't settle it.

  **What would justify a change:**
  - which past PQLs converted (to backtest the definitions on real outcomes)
  - how often real customers dictate (daily or weekly)
  - feedback from sales about one-visit trial teams showing up

  If it changes, the window and the minimum active days should become settings in `config.yaml`, not code. `WINDOW_DAYS` is currently a constant in `score.py`.
- Tests (hand-built fixtures in `conftest.py`, not the generator): each signal's math, zero last-week usage, caps, open-opportunity exclusion, a weight change in config changing the ranking, top-N cutoff, why-now text; for the training play, each threshold edge, the flag never changing the score, and its why-now text.

## PR 4: Diff vs last run (`feat/diff`)
- `diff.py`: find the newest file in `runs/` dated before the current run and add a `new_to_top_n` column (true if the domain wasn't in the previous top N).
- Console output adds a "New this run" section. With `--only-new`, only new accounts are printed or written.
- If there's no previous run, everything is marked new and a note says so.
- Tests: new, staying and dropped accounts; no previous file; the previous file is chosen correctly when there are several.
- As built: `--only-new` filters only what's printed. The run file always keeps the full top list with the `new_to_top_n` column; if it held only new accounts, the next run would compare against a partial list and wrongly flag returning accounts as new. Accounts match the previous run on any shared domain, so adding an alias between runs doesn't make a company look new.

## PR 5: CI (`ci/github-actions`)
- `.github/workflows/ci.yml` runs on push and PR: `astral-sh/setup-uv`, `uv sync --locked`, `uv run pytest`, then a smoke test: `pql-scorer generate` followed by `pql-scorer score` on the fresh data.
- Ruff was approved and added (see As built).
- As built: runs on pushes to `main` and on every pull request (not on every branch push, which would run twice for PR branches). Uses `actions/checkout@v7` and `astral-sh/setup-uv@v10.4.2` (setup-uv has no moving `v10` tag; the first CI run failed on it). The smoke test checks the run file has 25 rows and the training file has at least one lead. Concurrency: pull-request runs are grouped per PR, so a newer run cancels the older one. Pushes to `main` get one group per commit, so they are never cancelled. The job times out after 10 minutes (a run takes about a minute). Ruff (approved) is a dev dependency; CI runs `ruff check` and `ruff format --check` before the tests. Rules: pycodestyle errors, pyflakes, import order, bugbear and pyupgrade, with 120-character lines.

## Verification
- Step 0 (tonight): `uv sync` and `uv run python -c "import pql_scorer"` succeed, `git log` shows one commit, and `git show --stat HEAD` lists only the bootstrap files (`pyproject.toml`, `uv.lock`, `.python-version` if uv creates one, `README.md` if uv creates one, `src/pql_scorer/__init__.py`, `.gitignore`, `CLAUDE.md`, `PLAN.md`).
- After each PR: `uv run pytest` passes.
- End-to-end after PR3: `uv run pql-scorer generate --seed 42 --out data/ && uv run pql-scorer score --data data/`. Check that the planted growing teams rank near the top, open-opportunity and gmail accounts are absent, the two-domain company shows up once with both domains, and each row has a sensible why-now line.
- After PR4: run `score` twice with different `--as-of` dates and confirm only the new accounts are flagged.
- After PR5: CI is green on the PR.

---

# Product signals v2

v1 history above is kept as it was built. v2 is a separate, simpler model in `src/pql_scorer/v2/`. It doesn't change v1's code, data, CLI commands, `demo.sh`, CI steps or the `evidence/` folder. The files in `evidence/` are kept locally; they are not in git.

## Goals
- **One account, one stable ID.** Each account has an `account_id` (`A-0001`). Names and domains can change or collide; the ID doesn't.
- **Domains are clues, not keys.** Known contacts link to accounts only through `account_id`, never through a domain. For an *unassociated* inbound contact (an unknown sender), a domain can suggest candidate accounts for a person; it never routes automatically.
- **Unknown senders default to human review until an explicit rule exists.** This covers a domain that matches exactly one account, a domain that matches two or more, a personal domain, no match at all, and too little information to tell. A single matching domain is still only a suggestion.
- **Simple contacts.** `team` is a text field on the contact. There is no department object.
- **Clear ownership.** One Sales commercial owner at a time. Signing a contract doesn't swap the owner automatically, but a person can reassign it (a new dated row). CS supports product value alongside Sales and isn't the commercial owner.
- **Fixtures first.** The data, and the outcomes we expect from it, are written before the engine, so the engine can be checked against answers it couldn't influence.

## Steps
- **Day 3 (reviewed):** v2 settings, the account/contact schema, a deterministic generator with hand-built fixtures and seeded filler, a recorded `_expected.csv`, and tests for fixture shapes, boundaries, ownership, determinism and safe output. CLI: `pql-scorer generate-v2-data --out data/v2`.
- **Day 4 (built locally, for review):** the evaluator in `src/pql_scorer/v2/evaluate.py`. CLI: `pql-scorer evaluate-v2 --data data/v2 --out <new folder>` (default `runs/v2/<as-of>`). It reads only the synthetic v2 files and writes four new local files. See "Day 4: evaluator" below.
- **Day 5 (built locally, for review):** the inbound matcher in `src/pql_scorer/v2/inbound.py`. CLI: `pql-scorer route-inbound-v2 --data data/v2 --requests <folder>/requests.csv --as-of YYYY-MM-DD --out <new folder>`. Known contacts route to one unambiguous owner. Everything else goes to human review with candidate accounts at most. See "Day 5: inbound matcher" below.
- **Segments (2026-12-26, built locally, for review):** SMB / MM / Enterprise / Strategic cutoffs and the SMB default for a missing count, all in `config.yaml` (see "Prototype assumptions"). The alert rule is unchanged.
- **CI smoke for v2 (2026-12-26; passed on GitHub on 2026-12-29, commit 2426011):** `generate-v2-data` then `evaluate-v2`, checking one alert (A-0001) and five review items; then `route-inbound-v2` on the five synthetic requests from `test_on_the_day3_fixtures`, checking two routed (R1 to AE-1, R2 to AE-2) and three for review. The scripts were run as written, locally, outside the repo.

## Prototype assumptions (placeholders, not facts)
All are in the `v2` block of `config.yaml`, labelled as placeholders.
- **As-of date: 2026-12-15.** Fixed so every run is repeatable. Not "today".
- **Active window: 14 days, inclusive, ending on the as-of date** (2026-12-02 to 2026-12-15).
- **Daily user: active on at least 10 distinct dates in that window.** This matches v1's placeholder (5 days a week over 14 days). A test checks that the two stay equal.
- **Hot (changed 2026-12-28; replaced "15+ daily users on one team"): daily users across the whole account, with a threshold by size.** Daily users must reach the segment's share of the employee count, rounded up (each segment's `adoption.share` in `v2.segments`: 20% for SMB, MM, Enterprise and Strategic), but the threshold is never below the segment's floor of 50 (`adoption.floor`, to cut noise) and never above its cap of 1,000 (`adoption.cap`). Since 2026-12-29 every one of these is set per segment (see "Segments"). With the repo values: 50 up to 250 employees, 20% from 250 to 5,000, and 1,000 above that. All placeholders, not Wispr policy. "Daily" is the 10-of-14 distinct-date proxy below.
  - *History (all 2026-12-28):* first 20% from 100 employees and "more than 20" below (**replaced by the 50 floor**); then "20 or more" below 100; a 200 any-size cap, raised to 500; then the current floor of 50 at every size and cap of 1,000. The floor applies everywhere, not only under 100 employees (decided with you): otherwise a 150-employee org would need 30 while a 99-employee org needed 50.
  - *Ties:* when the rounded-up share equals the floor or the cap (249, 250 or 5,000 employees), the share wording is kept.
  - *Missing count:* the floor (50), since no share can be worked out.
  - *Invalid count:* only the 1,000 cap (`v2.invalid_count_rules.adoption.cap`, since 2026-12-29). Below 1,000 it gets just its `size_invalid` review item. At 1,000+ the alert **is routed** to the Sales owner, not held for the size. The size still gets its `size_invalid` item, which then says the alert was routed anyway. Owner and identity problems still hold the alert.
- **Employee segments: SMB 1–499, MM 500–2,499, Enterprise 2,500–9,999, Strategic 10,000+** (since 2026-12-29: they match the size options on Wispr's Talk to Sales form, so one form answer places an account; each segment's `min` and `max` in `v2.segments`, previously `v2.employee_bands`). Earlier: SMB 1–249, MM 250–999, Enterprise 1,000–9,999, Strategic 10,000+ (2026-12-26 to 2026-12-29), and before that 1–99 / 100–499 / 500–2499 / 2500+. The cutoffs are still a prototype assumption, *not* Wispr's confirmed segments or territories. Invalid counts (0, negatives, decimals, signs, "1,200", words) get no segment and are never guessed.
- **A missing (blank) employee count takes a default segment: SMB** (`v2.missing_employee_segment`, a placeholder in config, not in Python), and all of that segment's rules. `size_status` stays `missing`, `employees` and penetration stay blank, and a missing count alone sends nothing to review and holds no alert.
- **"Tier" in the mock Salesforce file is the employee segment.** A prototype choice, adopted for Day 4. For a missing count, the default segment fills only a blank mock CRM tier; an existing tier is kept.
- **Acme's mock CRM last signal: "adoption: 80 contacts each active on 10+ distinct dates in 14 days, 20.0% of 400 employees (SMB threshold 20%; distinct-date proxy, not same-day daily actives)", dated as-of** (MM until the cutoffs changed on 2026-12-29). The brief doesn't specify it. This is a prototype choice, not a confirmed requirement. When an account is hot and also shows the week-over-week rise, the last signal records the hot count.
- **"Daily" is a proxy.** A qualifying contact is active on 10+ distinct dates in the 14-day window. That is not a literal same-day daily-active count, so outputs say "distinct dates", not "daily".
- **Complete usage coverage (synthetic only).** `usage.csv` has no coverage metadata, so a missing contact-date row is read as "no activity that day". That holds for the synthetic generator. It is **not** safe for real exports that may be partial (missed days, sampled users, late rows): there, absence can't prove zero activity, so counts and growth could be understated and a zero baseline could be an export gap. Real exports need coverage metadata or another check before this evaluator is used on them.
- **Owners are placeholders: 11 AEs and `CSM-1`, with a made-up segment split (2026-12-29).** SMB: AE-1, AE-2, AE-3. MM: AE-4, AE-5, AE-6. Enterprise: AE-7, AE-8, AE-9. Strategic: AE-10, AE-11 (since 2026-12-29, with the new cutoffs; before that AE-1 covered MM and AE-4 SMB). No default account has an owner mismatch. Each AE covers exactly one segment (`owners.csv` has a `segment` column); a segment can have several. This is not a real territory plan. (**Superseded.** The newest split, 2026-12-31, is 4 SMB, 3 MM, 3 Enterprise and 1 Strategic: AE-1 to 4, AE-5 to 7, AE-8 to 10, and AE-11. See "One AE moved from Strategic to Enterprise" below.) The "Salesforce" file is a local mock CSV. No live CRM, enrichment or email.

## Data (`data/v2/`, gitignored)
| File | Contents |
|---|---|
| `accounts.csv` | account_id, account_name, employee_count (raw text, so it can be missing or invalid) |
| `account_domains.csv` | account_id, domain, kind (primary or alias): matching clues only |
| `contacts.csv` | contact_id, **account_id** (known association; blank for unassociated inbound), email, team, title, signup_date |
| `usage.csv` | contact_id, date, words_dictated |
| `owners.csv` | owner_id, role (sales or cs) |
| `owner_assignments.csv` | account_id, owner_id, role, start_date, end_date (blank = current), note |
| `mock_salesforce_accounts.csv` | account_id, size_tier, last_signal, last_signal_date, signed_date (all fields start blank except signed_date) |
| `_expected.csv` | expected Day 4/5 outcome per scenario, each with status "expected (written before the Day 4/5 engines); not a result: tests/test_v2_evaluate.py compares it" (relabelled 2026-12-26 from "not implemented or tested yet", which had become false) |

## Fixtures and expected outcomes (written before the engines; the Day 4 tests now compare actual output with them)
| Fixture | Built as | Expected outcome |
|---|---|---|
| Acme `A-0001`, 400 employees | exactly its hot threshold in daily users: 80 (20% of 400). The core is 14 every day on engineering, one on exactly 10 dates, a 20th contact on 9 dates (active, not daily) and 4 daily on sales. Then 61 more every day on engineering, added after the other fixtures so the other contact IDs don't move | exactly one hot alert to AE-1, with the reason "80 distinct daily users: 20.0% of 400 employees (SMB threshold 20%) …"; segment SMB (MM until 2026-12-29) |
| Birch `A-0002`, 60 employees | words 10,000 → 12,000 (exactly +20%) across the two 7-day intervals; 5 users | mock Salesforce updated: size_tier SMB, last signal "words dictated up 20% week over week", date 2026-12-15; **no alert** |
| `northwind.example` | an alias of both Dunlin `A-0003` and Elm `A-0004`; 3 contacts with blank account_id | human review, uncertain match, no owner routing |
| `synthetic.user.0001@gmail.com` | personal domain; blank account_id | human review, uncertain match, no owner routing |
| Fir `A-0005` | employee_count blank | default segment SMB (placeholder); size_status missing; penetration blank; no review; no alert |
| Gorse `A-0006` | employee_count `-20` | no segment guessed; data review; no alert |
| Filler `A-1001`+ | seeded; ≤ 6 contacts, words at most 10% up | nothing fires |

Ownership in the fixtures: Birch was reassigned AE-3 → AE-2 by a person before it signed. The signature date changes no owner. CSM-1 supports Birch and Dunlin.

## Test expectations (Day 3: tested now)
- Settings: the placeholder values, v2's daily rule equals v1's, band validation (start at 1, no gaps or overlaps, one open last band, unique labels), and rejection of bad values.
- Segment boundaries (since 2026-12-29): 1, 499 (SMB) | 500, 2,499 (MM) | 2,500, 9,999 (Enterprise) | 10,000 and up (Strategic), with both sides of each edge tested (499/500, 2,499/2,500, 9,999/10,000). Missing inputs take the configured default (SMB) with status `missing`; invalid inputs get no segment. A `missing_employee_segment` that isn't a band label is rejected.
- Schema: exact columns, no department column, stable unique IDs, and foreign keys (contacts → accounts, usage → contacts, assignments → owners and accounts, one mock CRM row per account). Only the four unassociated inbound contacts have a blank account_id.
- Ownership: exactly one current Sales owner per account, no overlapping Sales periods, no owner change on a signature date, and owner roles match.
- Fixture numbers, measured independently from the written CSVs: Acme exactly on its hot threshold (80 daily users, 76 on engineering and 4 on sales, with the 10-date and 9-date boundary users), Birch exactly 10,000 → 12,000, and only Acme is hot and only Birch signals, across five seeds.
- Determinism: the same seed gives identical bytes; fixture rows are identical for every seed; different seeds change only filler.
- Other settings: supported variants (later or leap-day as-of, lower thresholds, a 21-day window, other bands) keep every expectation true. Unsupported ones are refused before anything is written.
- Output safety: never writes over an existing file, including v1's `data/alerts`, a mixed folder or a link. Exclusive creation means a file appearing mid-run isn't truncated. A partial write is reported, and nothing is deleted.

## Why it's built this way (for learning)
- **Expected outcomes before the engine.** If the engine came first, it would be tempting to write down whatever it produced as "expected". Writing `_expected.csv` first, and labelling it as untested, keeps the expectation independent.
- **Fixtures by hand, filler by seed.** Hand-built fixtures make each rule visible (exactly 15 users, exactly +20%) and identical under every seed. Seeded filler adds realistic noise, but is bounded so it can never cross a threshold and blur the fixtures.
- **Boundary fixtures.** Acme includes a user on exactly 10 dates and one on 9. If an engine uses `>` where it should use `>=`, or counts rows instead of distinct dates, the count moves off 15 and a test catches it.
- **Known identity beats inference.** `contacts.account_id` records what we know. Domain clues are only for contacts nobody has associated, and an ambiguous clue goes to a person rather than to a guessed owner.
- **Refuse rather than mislead.** If the settings change so that a fixture can no longer show its expected outcome (say, a hot threshold of 16), the generator refuses and writes nothing, instead of writing an `_expected.csv` that is now false. It also measures its own rows before writing, as a safety net.
- **Never destroy data.** v1 and v2 both write `accounts.csv` and `usage.csv`, so pointing v2 at v1's folder would have overwritten it. v2 opens every output with exclusive creation (`"x"`). A collision fails without touching anything, even one that appears mid-run. It never deletes, because deleting by name can race with someone else's file. It reports what it created instead.

## Day 4: evaluator (built locally; tested on synthetic data only)
All rules are the prototype assumptions above, not verified Wispr policy.

**Inputs are checked strictly.** The run stops, naming the file and line, on: a wrong header, a ragged row, a duplicate ID, a broken foreign key, a malformed date or word count, usage dated after as-of, usage before the contact's signup, a signup after as-of, two usage rows for the same contact and date, or a mock CRM `last_signal_date` or `signed_date` after as-of (a record can't describe the future). Owner assignments that start after as-of are valid input: they are scheduled and simply don't apply yet. A duplicate or future row could otherwise inflate a metric, so it is rejected rather than quietly skipped. `_expected.csv` is never read.

**Metrics (known contacts only, linked by `account_id`).**
- *Qualifying ("daily") contact:* active on 10+ distinct dates in the inclusive 14 days ending on as-of (2026-12-02 to 2026-12-15). A distinct-date proxy, not same-day daily actives.
- *Hot:* distinct daily contacts across the account (any team, blank included) reach the size threshold. The segment's share (20%) of the employee count, rounded up, never below the floor of 50 or above the cap of 1,000. A missing count takes the floor; an invalid count only the cap. See "Prototype assumptions". `account_metrics.csv` adds `daily_contacts_window`, `adoption_rule` (`share`, `floor`, `count_only` or `any_size`) and `adoption_threshold` (`hot_rule` and `hot_threshold` until 2026-12-29).
- *Week over week:* the trailing 7 days (12-09 to 12-15) against the 7 before (12-02 to 12-08). With a zero earlier interval, growth is blank, never "up". The 20% comparison uses exact fractions, so +20% counts and +19.99% doesn't.
- *Penetration (a metric only):* distinct known contacts active at least once in the window, divided by a positive employee count. A missing or invalid size makes it unknown (blank), not 0; a missing count's default segment is not an employee number.

**Outcomes.**
- **Hot:** at most one alert per account, to its one current Sales owner, with a concrete reason that gives the count and the threshold it met ("… : 20.0% of 400 employees, at or above the SMB threshold of 20%", or "… : 50 or more, the floor at every org size (60 employees)").
- **Hot and signal together:** still one alert. The reason adds "words dictated up N% week over week", and the mock CRM's last signal records the hot count.
- **Signal only (Birch):** no alert. Size tier, last signal and date are parked in `mock_crm_updates.csv`.
- **Review instead of guessing:** no current Sales owner, two or more current Sales owners, or an invalid employee count each add an `account_review` item. A hot alert on such an account is held in review (`adoption_alert_held`; `hot_alert_held` until 2026-12-29), not routed. One exception, decided 2026-12-28: a 1,000+ any-size alert (the cap) on an account whose only problem is an invalid count is routed, and its `size_invalid` item says so. A CS assignment alone is not a Sales owner. With an invalid size, an existing mock CRM tier is kept, not cleared or recomputed, and the review item says so.
- **Missing employee count (changed 2026-12-26):** takes the configured default segment (SMB, a placeholder). It adds no review item and holds no alert. `size_status` stays `missing` and penetration stays blank. The default fills the mock CRM tier only when it is blank; an existing tier is kept.
- **One person, one contact:** two or more contact IDs whose emails match after trimming and lowercasing may be one person counted twice. Each such email gets an `identity_review` item. Every account involved (on the same account, across accounts, or with an unassociated contact) is held: no alert is routed and no CRM signal is parked. In `account_metrics.csv`, every value that depends on counting people or their usage is written as `untrusted`, never as a number, yes/no or blank, so it can't be mistaken for a confirmed value: known, active and daily contacts, penetration, top team and its count, both weeks' words, growth, hot and signal. Size, owner and `identity_status` stay as they are. If the raw counts reach the hot threshold, the review item is `possible_hot_held`. Its text quotes no counts and says that hot is unverified until the identities are resolved. This fails closed even when the account would be hot without the duplicate.
- **Ownership is dated:** the Sales owner on as-of comes from `owner_assignments.csv` (start and end inclusive). A signature date never changes it; a dated reassignment row does. A reassignment starting after as-of doesn't apply yet.
- **Unassociated contacts:** left out of every account metric and listed as `inbound_review` items. The Day 5 inbound matcher keeps them in human review too: it never invents a link for them, and lists domain candidates at most.
- **Deferred, not applied:** v1's 10%-of-employees and one-team rules, and v1's other alert types (named account, consolidation, security interest, self-serve routing, Talk to Sales). For example, 12 daily contacts at a 100-employee company make no alert in v2, which needs 20.

**Outputs:** `alerts.csv`, `review_queue.csv`, `mock_crm_updates.csv` (the input mock CRM values plus the changes, with a `changed` column) and `account_metrics.csv` (including `top_team_qualifying_contacts` and `identity_status`). They go into a new folder that the run creates exclusively: it must not exist yet and must be outside the input folder and all its subfolders. Each file is created exclusively. **The four files are not written atomically as a set.** If a write fails partway, the error names every file already created (the last may be incomplete), and nothing is deleted. The partial folder is left for a person to remove.

**On the fixtures (actual output, tested):** one alert, A-0001 Acme to AE-1, "80 distinct contacts each active on 10+ distinct dates in the 14 days 2026-12-02 to 2026-12-15: 20.0% of 400 employees, at or above the SMB threshold of 20%" (MM until 2026-12-29), with the proxy-worded last signal above. Birch gets no alert and is parked as tier SMB with "words dictated up 20% week over week" on 2026-12-15. Fir takes the default segment SMB with no review; Gorse goes to size review. The four unassociated contacts go to inbound review.

**Tests (`tests/test_v2_evaluate.py`):** the actual CLI output on the fixtures, checked against concrete values and against `_expected.csv`. Hand-built cases cover: 79 vs 80 daily contacts at 400 employees, 9 vs 10 dates, the window's first and last day, teams combining and blank teams counting, one alert across many teams, the hot thresholds by size (49 vs 50 at 1 to 245 employees, on the floor; the share boundary in each segment, including 249 and 250, where the share meets the floor, and 251, just above it; a per-segment share from config; a missing count on the floor; 999 vs 1,000 above 5,000 employees and for invalid counts, which route at 1,000 unless an owner problem holds them; 999 vs 1,000 at 5,000 employees, where the share and the cap meet), the growth boundaries (+20%, +19.99%, decline, zero baseline), the interval edges, hot together with a signal, penetration as a metric (including unknown sizes), missing, conflicting and CS-only owners, dated and future reassignment, no swap at signature, 17 kinds of bad input, and CLI exit codes. After the Day 4 review they also cover:
- a kept tier with a missing or invalid size (through the CLI's actual output), a blank tier filled with the default for a missing count, and a hot alert that routes when the count is only missing;
- the proxy wording of the last signal;
- duplicate emails on one account, across two accounts and with an unassociated contact, including 79 distinct contacts plus a duplicate (not hot, held). CLI regressions check the actual CSVs: no alert, no parked signal, every identity-dependent metric `untrusted`, `possible_hot_held` text with no digits, and a clean account in the same run still alerting normally;
- absent-row semantics under the coverage assumption;
- future CRM dates rejected while a scheduled owner assignment is accepted;
- outputs refused inside the input tree (the folder itself and its subfolders) and in an existing folder;
- a collision with a file that appears mid-write;
- a separate injected disk failure mid-file. That error names all three created files, the partial file stays, and the inputs and an unrelated file are untouched.

**Why it's built this way (for learning).**
- *Reject rather than skip bad rows.* Skipping a duplicate hides it, and keeping it double-counts it. Stopping with the file and line makes the data problem visible before anyone acts on a metric.
- *Exact fractions at the boundary.* With floats, `(12000 - 10000) / 10000 >= 0.2` happens to work, but other values can land a hair either side. `Fraction` makes "exactly +20%" exact.
- *Hold, don't guess.* When the owner is unclear or the size is invalid, the alert waits in review with its full reason, so a person can act on it once the data is fixed.
- *One metric, one meaning.* Penetration is reported but drives nothing, so a later rule can use it deliberately rather than inheriting v1's 10% threshold by accident.

## Day 5: inbound matcher (built locally; tested on synthetic data only)
A synthetic, local prototype, not live routing. Every rule is a prototype assumption, not verified Wispr policy.

**Inputs.** The v2 data folder, loaded by the strict Day 4 loader against the routing date. A requests CSV: `request_id, received_date, email, company_name, stated_need` (`stated_need` added 2026-12-28; see "Day 5b"). `company_name` is carried through and never used to match.

**Routing as-of.** `--as-of` is required (no default). Sales-owner intervals are inclusive at both ends. On the routing date:
- no Sales assignment at all is `sales_owner_missing`;
- assignments exist but none covers the date: `sales_owner_gap`;
- two or more *distinct* owners cover it: `sales_owner_conflict` (the same owner twice is fine);
- a CS-only account is missing a Sales owner;
- a signature date never changes the owner.

**Limitation: not a historical snapshot tool.** The full loader is reused with the routing date. Any usage, signup or mock CRM date after it rejects the whole dataset (exit 2, nothing written). A past as-of works only if no row in the data is later than it.

**Requests file (stops before any output):**
- a wrong header or a ragged row;
- a non-blank `request_id` that repeats with a different payload. The payload is the five field strings as the CSV reader decodes them, compared exactly, whitespace included. It is not whole-record byte identity: two rows that are quoted differently or end lines differently but decode to the same five strings count as identical. Identical repeats are collapsed into one request with `duplicate_count` and all `lines`.
- Blank request IDs are never merged: each blank-ID row is its own `incomplete_request` review item.

**Outcome per request (exactly one: routed or review):**
1. **Incomplete or malformed:** a blank field, a bad or future `received_date`, or an email outside the conservative prototype address subset. That subset, after trimming and lowercasing, is:
   - local part `a-z 0-9 . _ % + -`, with no leading, trailing or doubled dot;
   - two or more domain labels of `a-z 0-9 -`, none starting or ending with `-`;
   - a final label of two or more letters.

   This is **not full RFC validation**: quoted local parts, IP-literal domains and international names go to review on purpose. A malformed address never matches, even a contact that stored the same malformed text. Plus-addresses are valid but not folded (`alice+news@` is not `alice@`).
2. **Two or more contact rows with that email:** `duplicate_identity`, even on one account or with an unassociated row. No row or owner is chosen; the associated accounts are listed as candidates.
3. **Exactly one contact row with an account link:** routed to that account's one current Sales owner, or the owner review reason above.
   - **Synthetic precedence (prototype assumption, not confirmed live policy):** this holds even on a personal domain or a domain claimed by several accounts, because the whole known address matches. Unknown or unassociated senders on those domains still go to review.
4. **Exactly one contact row with a blank link:** `unassociated_contact`. A blank link is not a known match; domain candidates are listed. A link to an account that doesn't exist is a dangling key, and the loader rejects the dataset before any output.
5. **No contact row:**
   - a personal or shared mail domain (the `personal_domains` list) is `personal_domain`;
   - a domain claimed by two or more accounts is `ambiguous_domain`;
   - by exactly one: `unique_domain_only`;
   - by none: `no_match`.

   All four go to human review. A domain is at most a candidate. No new-account or segment routing is invented.

**Outputs:** `routed.csv`, `inbound_review.csv` and `summary.csv` (counts by reason). They go in a new folder the run creates, outside the data folder, the requests file's folder and their subfolders, so keep the requests file in its own folder. Each file is created exclusively, and the outputs are sorted by request ID, so they're deterministic. `alerts.csv` (Day 5b) is written too. **The files are not written atomically as a set.** On a failure partway, the error names every file already created, and nothing is deleted.

**Expected vs tested.**
- **Tested (actual CLI CSVs, `tests/test_v2_inbound.py`, 86 tests):**
  - normalization (request and stored emails);
  - known routing;
  - duplicate identities (same account, two accounts, associated plus unassociated, two unassociated);
  - a single unassociated contact, and a dangling link rejected with no output;
  - missing, gap, conflict, CS-only and same-owner-twice;
  - inclusive handover boundaries (12-09, 12-10, 12-11, 12-15), an overlap on the handover day, a gap between assignments, and no swap at signature;
  - 15 incomplete and malformed request cases, plus 12 malformed-punctuation cases, including a contact that stored the same malformed address;
  - plus-addresses that route, and one that isn't folded;
  - personal, shared, ambiguous, unique-domain and no-match senders, and `company_name` ignored;
  - the synthetic precedence on personal and shared domains;
  - historical as-of rejections (later usage, later signature) and a historical date that works;
  - identical and conflicting repeats with exact raw payloads, and independent blank IDs;
  - a bad header, a ragged row, and the required `--as-of`;
  - request order not changing the outputs, and identical bytes on rerun;
  - the Day 3 fixtures end to end;
  - outputs refused inside either input tree, an existing output folder, a file appearing mid-write, and an injected disk failure that names all created files and deletes nothing;
  - inputs unchanged on every run.
- **Expected but not tested:** real exports, real address books, live CRM ownership, and concurrent processes (the race tests inject failures in-process).

**Why it's built this way (for learning).**
- *Exact address, not domain.* An address identifies a person we already know. A domain only says where they might work, so it can suggest candidates but never route.
- *Two rows, no pick.* Choosing one of two matching contacts would be a guess dressed up as a match.
- *Gap vs missing vs conflict.* They have different fixes: add an owner, extend or close a date range, or resolve two claims. So they get different review reasons.
- *Exact raw payloads.* Comparing normalized values would let two different submissions silently merge. Stopping on any raw difference makes the conflict visible before anything is written.

## Day 5b: stated-need alert in the inbound matcher (built locally 2026-12-28; tested on synthetic data only)
A second v2 alert, separate from the Day 4 adoption (hot) alert, which is unchanged. Every rule here is a prototype assumption, not verified Wispr policy.

**Plan field.** No rule uses a plan. Until 2026-12-30 the data had none; since then the `--demo` data has each contact's plan (`contact_plans.csv`), shown on requests only.

**Input.** A `stated_need` column on the requests CSV: blank, or one or more needs separated by ";" ("SCIM; Audit logs"). The allowed values are placeholders in `v2.stated_need_list` (`v2.stated_needs` until 2026-12-29): SCIM, Audit logs, MDM, Enforced data policy, PO or invoice terms, App blocking, Named-member usage, Other. `v2.stated_need_other` (Other) is on the list but never alerts. Each part is trimmed and matched ignoring case; empty parts are ignored. A file in the Day 5 four-column format is rejected.

**Rules.**
- A request that would route today (a known, linked contact with one current Sales owner):
  - blank need: routes as before, no alert;
  - at least one listed need: routes, and the needs count toward the account's alert. Any unclear parts (Other or unlisted) are named in the alert's reason ("also stated, unclear: Other (R1)"), never dropped, and add no review row;
  - only unclear parts: `need_unclear` review instead of routing; the detail names the need text and the Sales owner.
- A request that goes to review today keeps its reason code; a stated need is added to the detail ("; stated need: SCIM"). No alert.
- Employee count and size never block the alert.

**`alerts.csv`** (`alert_type, account_id, owner_id, segment, stated_needs, received_date, request_ids, reason`; `segment` added 2026-12-29): at most one `stated_need` row per account per run, to its Sales owner. Since 2026-12-29 only the needs in the account's segment's `stated_need_alerts` make the alert; a listed need the segment doesn't alert on still routes, and the reason says so. Every alerting need from every routed request on the account appears once, in config order, with its latest received date; the reason also names the requests that stated it on that date. `received_date` is the latest date of all; `request_ids` lists every contributing request. Example: `stated_needs` "SCIM (2026-12-14); MDM (2026-12-12)". `summary.csv` adds `alerts` and `review:need_unclear`.

**Tested (`tests/test_v2_inbound.py`, actual CLI CSVs):** on the Day 3 fixtures, Elm's known contact (A-0004, 3,000 employees) asking for SCIM makes exactly one alert to its AE (AE-1 then; AE-8 since the 2026-12-29 AE split) while the evaluator gives Elm no adoption alert; the same contact with a blank need makes none; unknown senders asking for SCIM go to review with the need in the detail. Also: an owner problem keeping its review; two needs in one request; needs in separate requests on different dates; a repeated need keeping its latest date; requests sharing that date all named; one alert per account across accounts; a listed need plus Other; only unclear needs (five forms); trimming, case and empty parts; blank needs; employee counts that are blank, invalid or tiny; the need as part of the repeat payload; the Day 5 header rejected; and config validation of the list.

## Segments: every v2 alert rule belongs to a segment (built locally 2026-12-29; tested on synthetic data only)
Goal: test rules, or change the segments themselves, by editing config only. The rule values are unchanged (all four segments start with the 2026-12-28 values), and no new segment-specific rule was invented. All placeholders, not Wispr policy.

**Config (`v2` block).**
- `segments`: a list, each with `label`, `min`, `max`, `adoption: {share, floor, cap}`, `growth: {min_wow_growth}` and `stated_need_alerts` (the listed needs that make a stated_need alert in that segment).
- `stated_need_list`: the one master list of allowed needs (Other included, and `stated_need_other: Other` never alerts).
- `missing_employee_segment` (SMB): a blank count takes that segment and all its rules.
- `invalid_count_rules`: an invalid count has no segment; this small block keeps today's behavior: the 1,000 cap for adoption, today's +20% growth signal (never an alert), and every listed need.
- Rejected: gaps, overlaps, a first segment not at 1, a bounded last segment, duplicate labels (ignoring case), a missing or unknown rule, a cap below its floor, an alert need not on the master list or equal to Other, and every replaced key (`employee_bands`, `hot_min_daily_share_by_segment`, `hot_min_daily_users_floor`, `hot_any_size_min_daily_users`, `signal_min_wow_growth`, `stated_needs`, and the older ones), each with a "replaced" message.
- Kept global, since they define how things are measured: `as_of`, `active_window_days`, `daily_active_min_days`, `wow_interval_days`.

**One lookup.** `settings.segment_for(employee_count, settings)` returns the size check and the rules. `evaluate.py` (adoption and growth), `inbound.py` (stated needs) and the generator all use it. A test checks that no segment label is written in `settings.py`, `evaluate.py` or `inbound.py`.

**Owners.** `owners.csv` has a `segment` column (blank for CS; a Sales owner with none stops the run). The AE split is made up (see "Prototype assumptions"). Acme stays with AE-1, Dunlin moved to AE-7 and Elm to AE-8; Birch (AE-2), Fir (AE-3, missing count: SMB) already matched. Filler accounts draw an AE from their own segment with the same random draw as before, so accounts, domains, contacts, usage and mock CRM files are byte-identical to before (a test pins their SHA-256). With the new cutoffs (later on 2026-12-29), Dunlin moved again, to AE-4 (MM), and Hazel to AE-5 (MM); see "Segment cutoffs changed" below.

**Owner from another segment.** If an account's one current Sales owner covers another segment, including a label the config no longer has, the alert still goes to that AE and the account gets an `owner_segment_mismatch` review row for RevOps: in `review_queue.csv` for every such account, and in `inbound_review.csv` once per account that requests routed to, naming them. Nothing is held and nothing is ever reassigned automatically. An invalid count has no segment to compare; with no single owner there is nothing to compare either.

**Segment shown.** Both `alerts.csv` files have a `segment` column (blank for an invalid count) and the reasons name it ("the SMB threshold of 20%", "the SMB floor", "the Strategic cap", "the invalid-count cap (no segment)", "stated need from known contacts on A-0004 (Enterprise): …").

**How to test a segment rule.**
1. Generate the synthetic data once with the repo config: `.venv/bin/pql-scorer generate-v2-data --out <new folder>/data`.
2. Copy `config.yaml` to a new folder and edit only the `v2.segments` entry (or entries) you want to test: a share, floor or cap, the growth threshold, the alerting needs, or the bands themselves (move a `min`/`max`, add a segment, or merge two).
3. Run both commands on the same data, once with each config, each into a new output folder: `evaluate-v2 --data … --config <copy> --out …` and `route-inbound-v2 --data … --requests … --as-of 2026-12-15 --config <copy> --out …`.
4. Compare the outputs: `alerts.csv` (and its `segment` column), `account_metrics.csv` (`size_tier`, `adoption_rule`, `adoption_threshold`), and the review files, where `owner_segment_mismatch` lists accounts whose AE no longer matches.

`tests/test_v2_segments.py` does exactly this, on one dataset (cases as updated for the new cutoffs, 2026-12-29): (a) a stricter SMB share (30%) changes only SMB accounts (every other account's metrics are identical), and Acme's 80 daily users no longer alert (it needs 120); (b) moving the SMB/MM cutoff to 249/250 (the demo's step 5) makes Acme MM, applies MM's rules (here a 10% share, so the floor of 50) and flags AE-1, who covers SMB; (c) a fifth segment, "Large" (3,000 to 9,999, a made-up label, no SCIM alert; Enterprise becomes 2,500 to 2,999), takes Elm: its SCIM request still routes to AE-8 with no alert, and Elm is flagged; (d) merging MM and Enterprise into "MM-Ent" (500 to 9,999) flags Dunlin, Hazel and Elm, and Elm's stated-need alert says MM-Ent. In (b), (c) and (d) every account whose AE no longer matches shows up in review. The default config gives one adoption alert (Acme, AE-1, SMB) and one stated-need alert (Elm, AE-8, Enterprise), with no mismatch.

**Not built: job titles.** The next segment rule to add is job titles (for example, which titles count toward a segment's rule). Contacts already carry a `title` column, but no rule reads it. It is not built.

## Rename: "hot" is "adoption" in v2 outputs (2026-12-29)
Output text only; internal code names (`hot_threshold`, `HotThreshold`, `hot` variables) still say "hot", and no rule changed.
- `alerts.csv` alert value: `hot` → `adoption`. The mock CRM last signal starts "adoption: …".
- Review codes: `hot_alert_held` → `adoption_alert_held`, `possible_hot_held` → `possible_adoption_held`; their details say "adoption alert held".
- `account_metrics.csv`: `hot`, `hot_rule`, `hot_threshold` → `adoption`, `adoption_rule`, `adoption_threshold`.
- `_expected.csv`: scenario `acme_hot` → `acme_adoption`, expected alert "adoption (exactly one)". The printed summary says "adoption alert(s)".

Elsewhere in this file, "hot" in the older sections means this adoption alert.

## Weekly growth list (built locally 2026-12-29; tested on synthetic data only)
**Superseded 2026-12-31:** the growth rule, the snapshots and the size minimum below no longer decide the list; see "New secondary alert and warm outbound rule".

Growth alone never makes an alert: it puts an account on its AE's weekly list. Every rule is a prototype assumption, not verified Wispr policy.

**Name and meaning (2026-12-29): the warm outbound list.** These are growing accounts that would likely have converted through self-serve eventually; sales help is there to speed that up. AEs work the list when they have time or need more pipeline. It is weekly, up to 10 accounts per AE (since 2026-12-31), optional to work, and never an alert. Both parts are **untested hypotheses**: that these accounts would convert on their own, and that sales speeds it up. Nothing here says they convert faster than cold accounts. The command `growth-list-v2`, the file `growth_list.csv`, the config keys (`growth_list.max_accounts`, `growth_lookback_days`) and the code names are the warm outbound list; they keep their names.

**Size filter (2026-12-29).** Sales time has to pay off, so the list only holds accounts near the top of their segment's size range, where the estimated contract value should be higher. A growing account is listed only if its employee count is at least `growth_list.min_share_of_segment_max` of its own segment's max, rounded up: 0.5 for SMB, MM and Enterprise (250, 1,250 and 5,000 with today's cutoffs) and null for Strategic, which has no max (no minimum). Half the segment's max is an **untested placeholder**. Because it's a share, it follows the cutoffs when they move. Under it, the account goes to `left_off.csv` as `below_segment_minimum_size`; a growing account with a missing count goes there as `missing_employee_count`, since its size can't be told (it is still SMB everywhere else). Both apply before ranking, so they don't use up the 10 places; an account that didn't grow is only counted as not grown. The minimum comes from the account's own segment even when its AE covers another. The filter changes no alert, routing or review result (a test compares every evaluator and inbound file, byte for byte, with the filter off). Quality check 7 also fails a listed account under its minimum or with no count; the total stays at 9 checks. On the synthetic data only Acme (400) and Hazel (2,000) stay listed; Birch, Fir and fillers A-1001, A-1004 and A-1007 join Gorse in `left_off.csv`.

**Data.** A new input, `account_snapshots.csv` (`account_id, snapshot_date, active_people`). Every v2 command reads it; a header-only file is valid. The run stops on an unknown account, a date after as-of, two snapshots for one account and date, a value that isn't a whole number, or an as-of snapshot that differs from the evaluator's active contacts. The generator writes weekly snapshots ending on as-of and going back 91 days (14 dates). Older values follow a fixed, made-up pattern with no random draws: Acme +30, Birch +2, Dunlin flat, Elm −2, Fir +1, Gorse +1 (left off anyway), filler cycling +1, flat, −1.

**Hazel (A-0007), added 2026-12-29.** Hazel Systems: 2,000 employees (MM since the 2026-12-29 cutoffs; Enterprise before), AE-5 (AE-8 before), live for 42 days (its 6 contacts signed up, and its AE's assignment started, 42 days before as-of). Snapshots start 42 days back and grow from 2 to 6. Steady usage: no growth signal, and 6 daily users is far below its adoption threshold, so no alert. Its rows come after every other row, so no existing row or ID moves (a test pins the old files' SHA-256 with Hazel's rows set aside). `check_supported` now also refuses settings needing more than 42 days of usage history.

**Rule (`growth-list-v2 --data … --out <new folder>`).**
- *Active people now:* the evaluator's active contacts (known contacts active at least once in the 14-day window).
- *Change:* active people now minus active people in the newest snapshot at least `v2.growth_lookback_days` (90, placeholder, shared) old. With less history, the first snapshot. `days_compared` always shows how far back (91 for a full weekly history, 42 for Hazel).
- *Listed:* only accounts that grew, for the current Sales owner, ranked by people gained, then by account_id, within one AE and one segment, up to the segment's `growth_list.max_accounts` (10 since 2026-12-31, the user's decision; 5, then 20 on 2026-12-29; placeholder, per segment in `v2.segments`). A missing count takes the default segment, with a blank share.
- *Owner from another segment:* the account stays on its current AE's list under its own segment, and `owner_segment_mismatch` says "AE-2 covers SMB". Never reassigned.
- *Left off* (`left_off.csv`, one row per account, every reason joined by ";"): `invalid_employee_count`, `no_clear_owner` (none or several), `duplicate_identity`, `only_one_snapshot` (no snapshot before as-of). `invalid_count_rules` has no `growth_list`.
- *Counted only* in the printed summary: accounts that didn't grow (change 0 or less) and those past the limit.

**`growth_list.csv`:** `owner_id, segment, rank, account_id, active_people_now, change, days_compared, share_of_employees, adoption_alert, owner_segment_mismatch`. `share_of_employees` is the evaluator's penetration (blank for a missing count). `adoption_alert` is "yes" when the evaluator routes an adoption alert for the account in the same run.

**Tested (`tests/test_v2_growth.py`):** a 90-day change (older snapshots ignored), less history (89 and 42 days), the lookback from config, an AE with 7 growing accounts under a limit of 5 set in the test's own config (5 listed, a tie broken by account_id, 2 past the limit), a different `max_accounts` for one segment by config only (the other segment unchanged), flat and shrinking accounts, a missing count, a mismatch, each left-off reason and one row naming several, growth adding no alert (alerts, review, CRM updates and metrics identical with and without the history), the command writing only the two files and never replacing a folder, every loader check, and the generated data through the CLI (weekly snapshots ending on the evaluator's count, Hazel, Acme, Birch, Fir, Gorse).

**How to test a growth rule:** as for segments (above), copy `config.yaml`, change `growth_lookback_days` or a segment's `growth_list.max_accounts`, and run `growth-list-v2` on the same data into a new folder.

## v2 demo and quality checks (built locally 2026-12-29; synthetic data only)
**`demo_v2.sh`** (about two minutes). It uses the same runner as `demo.sh` (`uv run`), overridable with `PQL` and `PY`. Each run goes to a new `runs/demo-v2-<date-time>/` folder; `DEMO_RUNS` changes the parent folder and `DEMO_PAUSE` waits between steps. Each step prints a heading and small tables (`pql_scorer/v2/show.py`):
1. the synthetic data (15 accounts, 11 AEs, 4 segments);
2. the adoption alert (Acme to AE-1);
3. four requests from the committed synthetic `demo/v2_requests/requests.csv`:
   - D1, Elm "SCIM; Audit logs": one alert to AE-8 with both needs;
   - D2, Acme "Other": review naming AE-1;
   - D3, Birch, no need: routes to AE-2;
   - D4, an unknown sender asking for SCIM: review;
4. the growth list (Hazel at 42 days);
5. re-segmentation: a config copy in the run folder with SMB 1–249 and MM 250–2,499 (1–499 and 500–999 until the default cutoffs changed on 2026-12-29). On the same data Acme becomes MM, still alerts to AE-1, and gets a RevOps mismatch row;
6. the quality checks on both configs.

The repo config is never changed.

**`python -m pql_scorer.v2.checks`** prints PASS or FAIL per check, naming what failed, and exits 1 on any FAIL. It imports none of the rule code: segments, thresholds (share × employees rounded up, held between floor and cap), current owners and mismatches are worked out from the YAML and the input CSVs; daily users come from `account_metrics.csv`. It fails closed: a missing file, header, column, config key or a number it can't read is a FAIL. The checks:
1. every alert has its one current owner, the right non-blank segment and a reason;
2. no account has two alerts of a type in one run;
3. every request has exactly one outcome (mismatch rows aren't outcomes);
4. no alert comes from an unknown sender;
5. no adoption alert is below its threshold;
6. growth alone made no alert (no alerts file from the growth list, only the two alert types, growth rows agree with alerts.csv);
7. no growth list is over its segment's limit, and every listed account is at or above its segment's minimum size (since 2026-12-29);
8. every owner mismatch is in review;
9. completeness: every account at or above its threshold has an alert or a hold, and every routed request naming an alerting need is in an alert, so empty files can't pass.

`tests/test_v2_checks.py` breaks each check on purpose in a copy of real outputs, including removing Acme's or Elm's alert, a missing file or column, and an unreadable number. It also runs the demo end to end.

**Repeat requests (checked 2026-12-29, not changed).** Two separate SCIM requests from one contact on two dates in one run make one alert naming both, with the latest date (the Day 5b "one alert per account per run" rule). An exactly replayed row is processed once. Separate runs, say one a day, each alert, since the matcher keeps no history.
- **Flagged, not built:** one run giving two alerts for requests a month apart would change that rule.
- **Flagged, not built:** telling a replay in a later run from a new request would need a record of past runs.
- The synthetic data can't show a later as-of, since it ends on 12-15.

**Settled (2026-12-29): a blank segment for an invalid count.** The rules still route an alert for an account with an invalid employee count (the 1,000+ cap, or a stated need), and it has no segment. Check 1 accepts a blank segment only for such an account while it is in review for its size (`size_invalid`); any other blank segment fails. Tests cover the allowed case, the same alert without the size review, and a blank segment on a valid or missing count.

## Segment cutoffs changed (2026-12-29; synthetic data only)
Decided on 2026-12-29: **SMB 1–499, MM 500–2,499, Enterprise 2,500–9,999, Strategic 10,000+** (were 1–249, 250–999, 1,000–9,999, 10,000+). Why: they match the size options on Wispr's Talk to Sales form, so one form answer places an account. They are still an assumption, not Wispr's confirmed segments. Only the four ranges in `v2.segments` changed; every rule value and v1 are as they were.

- **Accounts:** no fixture employee count changed. Acme (400) is now SMB and stays with AE-1; Dunlin (1,200) moved from AE-7 to AE-4 and Hazel (2,000) from AE-8 to AE-5, both MM; Elm (3,000) stays with AE-8 in Enterprise. Birch (60), Fir (missing: SMB) and Gorse (invalid) are as before.
- **AE split (made up):** AE-1 now covers SMB and AE-4 MM, so SMB is AE-1, 2, 3 and MM AE-4, 5, 6. No default account has an owner mismatch.
- **Filler sizes no longer follow the cutoffs.** The generator used to draw each filler's employee count from the config's bands, so new cutoffs would have redrawn the counts and changed every random draw after them. The draw ranges are now fixed in `generate.py` (`FILLER_SIZE_RANGES`, the old cutoffs, labelled "synthetic draw ranges, not segments"); each filler's AE still comes from its segment under the config's cutoffs. Filler counts, contacts and usage are byte-identical to before, and a test checks that changing the cutoffs (back to the old ones, to three made-up bands, or a merge) changes none of them.
- **Alerts on the default data:** the same two (Acme's adoption alert to AE-1, now segment SMB; Elm's stated-need alert to AE-8, Enterprise). Growth list: Acme tops AE-1's SMB list, Hazel AE-5's MM list.
- **Demo step 5** now moves SMB/MM to 249/250 (MM 250–2,499), since the old example (499/500) is now the default.

## Demo feedback (built locally 2026-12-30, for review; synthetic data only, nothing sent)
From the review of `runs/demo-v2-20261230-114314`. Every rule below is a placeholder in `config.yaml`, not verified Wispr policy.

- **Demo order:** 1 data, 2 inbound, 3 adoption, 4 warm outbound list, 5 quality checks. The re-segmentation step shows only with `DEMO_INTERNAL=1`; its checks still run into `checks.txt`.
- **Demo data:** `generate-v2-data --demo` adds A-2001 to A-2015 and 13 named requester contacts after every base row (`usage.csv` is sorted by date, so its rows interleave). Without `--demo` every file is byte-identical to before except `account_snapshots.csv`, whose dates moved from 91, 84, … to 90, 83, … days (below). A second adoption alert in each segment; AE-5 has five growing MM accounts above the list minimum (and Umber, 600, under it); Violet has no Sales owner, Xylem two, Wren a duplicate email. No `_expected.csv` rows: no test compares them.
- **20 requests** (`demo/v2_requests/requests.csv`, with the form's `requester_name, job_title, department, other_text`). Every value of `v2.stated_need_list` appears. That list is unverified. (Since the later change the same day, the file has the live form's fields. Since 2026-12-31, stated need is described as the need taken from the form's answers, not a proposed field: see below.) Every demo request names a need; blank-need handling is tested in unit tests only.
- **Domain routing (decided 2026-12-30, `v2.route_unique_domain: true`).** An unknown sender, with no contact row, on a domain claimed by exactly one account (not personal) routes to its Sales owner, marked "domain match, not a known contact"; listed needs alert. This replaces "a unique domain is only a candidate". Shared, personal or unmatched domains, and a contact row with no account link, still go to review. Effect on the base fixtures: `new.person@birch.example` (R5 in CI and `test_on_the_day3_fixtures`, D04 in the demo) now routes to AE-2.
- **Other by its text (`v2.other_need_keywords`).** Sales-facing words (billing included) and no support word: routed to the AE, no alert (Other never alerts). A support word and no sales word: `support.csv`, for Support, not Sales, whoever sent it. Neither or both: RevOps `need_unclear`. Other is shown as `Other (text)` everywhere.
- **Round robin (`v2.round_robin_unowned: true`).** An account with no current Sales owner (none, or a gap; two is still a conflict for review) gets an AE who covers its segment, in owners.csv order, one turn per routed request in a run. A mock assignment a person confirms; the owner data is never changed. Adoption alerts with no owner are still held, as before.
- **Mock messages (`mock_messages.csv`).** One per routed request, for email and Slack, **never sent**: why this AE (current owner, domain match or round robin), the need, the requester's name, title, department and email, and the account's employees, users signed up and users active in the window.
- **Warm outbound list:** compares with the oldest snapshot at most 90 days old (90 days is now the maximum; the snapshots are now at 90, 83, …, 6 and 0 days); none that recent: `no_recent_snapshot`. Accounts with an alert in the same run are left off: an adoption alert (`adoption_alert_sent`), so on the base data Acme is left off and only Hazel is listed, and since a second decision the same day a stated-need alert (below). The demo shows `+N` and "last N days".
- **Size minimum vs midpoints (reported, not changed).** The list's minimum is half the segment's max (SMB 250, MM 1,250, Enterprise 5,000). The segment midpoints would be 250, 1,500 and 6,250. Only SMB matches, so "the larger half of a segment" is not exactly what the filter does.
- **Quality checks: 14** (were 9). New: 10 mock messages, 11 Other by its text, 12 every route is a known contact's account or the one account claiming the domain, 13 no account on the list has an adoption or a stated-need alert this run, 14 every request names a need (only with `--require-needs`, as in the demo). Changed: 1 accepts a round-robin AE from the account's segment, 3 counts Support, 4 accepts a domain route.

**Stated-need alerts leave an account off the list too (the user's decision, 2026-12-30).** `growth-list-v2 --inbound <route-inbound-v2 output>` reads that run's `alerts.csv`; an account with a `stated_need` alert there goes to `left_off.csv` as `stated_need_alert_sent`, with every other reason it has (Acme: `adoption_alert_sent;stated_need_alert_sent`). A request that made no alert (routed with none, Support, review) removes nothing: Rowan (Support) and Spruce (RevOps review) stay listed. Without `--inbound` the output is byte-for-byte what it was; a missing or malformed `alerts.csv` stops the run and writes nothing. The demo passes `--inbound`, so Hazel (D05) and Quince (D11) leave AE-5's list; two growing MM accounts were added to `--demo` after every existing row (A-2016 Yarrow Foods 1,600, +7; A-2017 Zinnia Software 1,350, +6; no alert, no request), so AE-5 still has five and Rowan (+12) stays first. Quality check 13 now fails for a listed account with either alert. CI's growth step runs without `--inbound`, so its counts are unchanged. Alert reasons are named only for accounts that grew; an account already left off for an earlier reason (Violet: no clear owner) keeps only that reason, as before.

**Small fixes (2026-12-30).** `DEMO_SHORT=1` for a two-minute recording: every line within 120 characters, the routed table without the message column and the full mock messages for D01, D04 and D08 only (the rest are in `mock_messages.csv`), a count per left-off reason instead of the table, and `DEMO_PAUSE` before steps 1-5 and before the routed table, the three messages and Support plus RevOps review. The default demo is unchanged apart from two things: D17's text ("Can someone walk me through our account?", still RevOps `need_unclear`) and one removed line. Beside a listed need, Other's text is now sorted with the same keyword rules for the alert reason: D11's quote reads "also stated, sales-facing"; routing is unchanged.

## Form, lookup, plans and opportunities (built locally 2026-12-30, for review; synthetic data only, nothing sent)
The user's request and edits, 2026-12-30. Every value is a placeholder in `config.yaml`, not verified Wispr policy. Opportunities change routing; the rest is display only.

- **Requests file:** the live form's fields (`requester_name, company_size, number_of_users, role, help_topic, anything_else`) plus `stated_need, other_text`, taken from the form's answers (called proposed fields until 2026-12-31; see below). The options are in `v2.form_options`, as the user gave them (the live form as of 2026-12-29); an unknown option stops the run. `job_title` and `department` moved to the lookup. The nine- and five-column files still load. D02 (Acme) says 500-2499; our data says 400: both are shown.
- **Lookup (`--enrichment demo/v2_requests/enrichment.csv`):** title, department, industry, country, LinkedIn and website, `.example` links only. D13 (Gmail), D16 (unknown company) and D20 (malformed) have none: "not found". Without the flag: "not looked up".
- **Plans (`contact_plans.csv`, `--demo`):** one per contact, by email domain: Enterprise for a Closed Won account's primary domain only (Dunlin, Maple); Birch Growth Full; Elm Pro plus Free; Violet Growth Limited plus Free; the other domains take the three mixes in turn. Shown as "Pro - 14 users, Free - 98 users"; personal or malformed: "not available"; nobody signed up: "none". Northwind (Dunlin's shared alias) is not Dunlin's primary domain, so it isn't Enterprise.
- **Opportunities (`mock_salesforce_opportunities.csv`, `--demo`):** Kestrel Open (expected 2027-01-29); Dunlin Closed Won on its signed_date; Maple Closed Won 2026-03-16 (its signed_date set to match, CSM-1 its CSM from then); Elm Closed Lost 2026-08-14, Budget; Oak two Closed Lost (2025-11-03 Timing, 2026-06-22 Chose a competitor). **Birch's base rows change under `--demo` only:** its signed_date is cleared and its CSM-1 assignment removed (a self-serve Growth account). Without `--demo` the data is unchanged and has neither file.
- **Routing:** status (Open first, then Closed Won) is applied right after a request matches one account, after the Support sorting. Results on the demo, as expected: 9 to AEs (D09, Maple, labeled Expansion: its help topic and "more seats"), D06 an existing conversation (AE-4), D03 CSM (CSM-1), D12 Support, 8 RevOps; 7 stated-need alerts (were 9: no D03, D06; since 2027-01-01 both alert their owners, see "Owner alerts"). 6 adoption alerts, with Kestrel and Maple held; AE-5's warm outbound list unchanged (Rowan, Yarrow, Zinnia, Tamarack, Spruce).
- **Messages and `request_context.csv`:** labeled lines (Why you, Need, Requester, Form answers, Company, Usage, Plans on this domain, Last closed lost). The demo's step 2 shows "Submitted on the form" and "Looked up" tables (links only in the messages and the CSV), then the routed requests, three messages (D01, D08, D09; D16 replaced D08 on 2026-12-31) and the two that already have an owner; step 3 shows the held adoption alerts. Short mode pauses 9 times.
- **Checks: 16.** 10 also wants every context field in the message and one context row per request (and the right last Closed Lost); 15 adds up each plan breakdown from `contact_plans.csv` and `contacts.csv`; 16 works out each status from the opportunities file and the expansion rule from config. 3 counts the two new outcomes; 9 expects no stated-need alert from an Enterprise customer. (**Superseded 2027-01-01** by "Owner alerts".)
- **CI:** one line changed: mock messages are now several lines inside one CSV cell, so the inbound step counts records with Python instead of `wc -l`.

## Matched to the deck: closed lost pause, new companies, department (built locally 2026-12-31, for review; synthetic data only, nothing sent)
The user's request and answers, 2026-12-31. Every value is a placeholder in `config.yaml`, not verified Wispr policy. The warm outbound limit stays at 10. Geography is not in this change.

- **Names.** Primary alert: inbound stated need. Secondary alert: meaningful adoption. Warm outbound: high-fit accounts, meaning at least half of their segment's top size (SMB 250, MM 1,250, Enterprise 5,000); Strategic has no top size, so no minimum. Command names, file names, config keys and alert values are unchanged.
- **Stated need (wording only).** No new form field is proposed. The live form already asks what we can help with and has a free text field for anything else. `stated_need` is the need taken from those answers, already matched to the list in this synthetic data; `other_text` is the part of the anything-else answer that explains an "Other" need. Reading the need from the free text is a next step, not built. The list is still a placeholder. The column names stay.
- **Closed lost pause (`v2.closed_lost_pause_days: 30`; `evaluate.closed_lost_pause`).** An account whose latest Closed Lost is 0 to 30 days before as-of (inclusive) is paused: its adoption alert is held ("closed lost recently: 2026-12-01, Budget") and it is left off the warm outbound list (`closed_lost_recently`). A rep's window per account is an optional last column of `mock_salesforce_accounts.csv`, `closed_lost_pause_days` (blank: the default; 0: no pause; anything but a whole number stops the run; files without the column still load). An Open opportunity or a Closed Won comes first. A new inbound request breaks the pause only for itself: it goes to the AE as usual, a listed need still makes a stated-need alert, and the message adds "Closed lost recently: date, reason (N days ago, within the pause …)". The adoption alert and the warm outbound list stay paused after it. Support still goes to Support.
- **New companies (`v2.route_new_company: true`).** Only what was `no_match`: a well-formed address no contact has, on a domain that isn't personal or shared and that no account claims. The segment comes from the form's `company_size` (the option's low end, so 51-99 is SMB; blank: SMB, the default segment), then a round-robin turn among that segment's AEs, shared with the other round-robin requests. Every request from the same domain in a run gets the same AE; with different sizes, the earliest request (received date, then request ID) decides and the reason notes the difference. Labeled "New company"; no account is created; a person confirms. Same need rules as known accounts: a listed need its segment alerts on alerts, a support ticket goes to Support, an unclear "Other" or unlisted need to RevOps (`need_unclear`). Personal, shared, unlinked, duplicate and malformed emails still go to RevOps.
- **Alert key (the user's choice).** `alerts.csv` has a new last column, `new_company_domain`: blank for an account's alert; for a new company the `account_id` is blank and the alert is keyed by the domain (one per domain per run). `growth-list-v2 --inbound` reads both headers and skips new-company rows (no account to leave off).
- **Department.** `contacts.csv` has `department` right after `team`: a field on the contact, not an object, display only. The message and `request_context.csv` show one department: the matched contact's if it has one, otherwise the lookup's, with its source (`department_source`: contact record, lookup, request). `contacts.csv` without the column still loads. Base data: only that column is new (the generator test drops it and finds every other byte unchanged).
- **Demo data (`--demo`).** A-2018 Aspen Clinics (300, SMB, AE-1; Closed Lost 2026-12-01, Budget: 14 days) and A-2019 Bayberry Law (260, SMB, AE-3; Closed Lost 2026-10-16, Timing: 60 days, its rep's window 90), after every existing row. Each has exactly its adoption threshold (60 and 52 daily users), grows (+9, +7) and is above SMB's minimum, so on size and growth each would qualify for the list. The pause holds the alert and keeps it off the list; without the pause the adoption alert would be sent, and that alone would also keep it off the list (`adoption_alert_sent`). Under `--demo` only, the contacts behind D01 (Elm, `user0028`) and D02 (Acme, `user0001`) have department IT, matching their IT titles in the lookup; their team and the base data are unchanged. They send no request, and their domains come last in the plan rotation, so no other domain's plans change. **Results, as expected:** 10 to AEs (D16 now an SMB round-robin new company, AE-2, after D08's AE-1; no other request's AE changes), 1 existing conversation, 1 CSM, 1 Support, 7 RevOps; 8 stated-need alerts (D16's keyed by `unknownco.example`); 6 adoption alerts, with Kestrel, Maple, Aspen and Bayberry held; the warm outbound list still Rowan, Yarrow, Zinnia, Tamarack, Spruce.
- **Checks: 18.** 17 works out the pause from the opportunities file, the mock CRM column and the config: no adoption alert, no place on the list, and a "Closed lost recently: date, reason" line in every message on a paused account. 18 finds every new company from the requests and the data: routed with no account to an AE of the segment its earliest request's size gives, one AE per domain, and an alert keyed by the domain for a need its segment alerts on. 1, 2, 4 and 12 accept a new company's blank account. The re-segmented run now passes 7 checks (17 needs no inbound output).
- **CI:** the inbound smoke test adds R7 (`pat@newco.example`, SCIM): a new company to AE-1 with a stated-need alert keyed by `newco.example`.

## Demo: 10 requests, 100 accounts, easier to read (built locally 2026-12-31, for review; synthetic data only, nothing sent)
Display and `--demo` data only: no rule, threshold or config value changed, and the base data is the same.
- **10 requests.** `demo/v2_requests_10/` has T01 to T10, copies of D01, D03, D04, D05, D06, D09, D12, D13, D15 and D16. `demo_v2.sh` uses them in both modes; `DEMO_REQUESTS=<folder>` picks another folder. `demo/v2_requests/` is unchanged, and the tests still run the demo on all 20.
- **100 accounts.** A-2020 to A-2085 (63 SMB, 21 each for AE-1, AE-2 and AE-3; 3 MM, two for AE-4 and one for AE-6) come after every existing row, with their domains last in the plan rotation, so no ID, row or plan moves. Total: 74 SMB, 16 MM, 4 Enterprise, 5 Strategic, 1 invalid count. No requests, opportunities or adoption alerts.
- **Adoption a bit above the threshold** (daily users, needed): Acme 82 (80), Juniper 64 (60), Larch 151 (140), Nettle 838 (800), Oak 1,046 (1,000), Pine 1,112 (1,000); held: Kestrel 107 (100), Maple 523 (500), Aspen 63 (60), Bayberry 55 (52). The extra people are the last contacts added and the 90-day gains are the same, so each account's older snapshots are higher by the same number of people. Users signed up, and the plan counts shown for those domains, go up with them.
- **Terminal output.** `v2/color.py` and `demo_v2.sh`: bold blue step headings, bold table headers, cyan message labels, green alerts and PASS, amber held or no alert, magenta RevOps, red FAIL, in 256-color codes at least 7:1 against black. (The first set, about 4.5:1 on both black and white, was too dark in a real dark terminal; on a white background these are paler, so use `DEMO_COLOR=0` there.) The script decides once from its own output (`DEMO_COLOR`, then `NO_COLOR`, then whether it is a terminal) and adds color after wrapping; saved files stay plain. Short mode shows the three example messages (Elm, UnknownCo, Maple) as label and value lists; `mock_messages.csv` keeps its content.
- **Results on the demo, as expected:** 5 requests to an AE, 1 existing conversation, 1 CSM, 1 Support, 2 RevOps; 4 stated-need alerts (Elm, Birch, Hazel, UnknownCo, which goes to AE-1 because Violet isn't there to take the first round-robin turn); 6 adoption alerts and 4 held; 11 on the warm outbound list (6 for AE-5, Quince included since its request isn't among the 10, and one each for AE-1, AE-2, AE-3, AE-4 and AE-6); all 18 checks pass. `tests/test_v2_demo.py`.

## New account split and AE numbers (built locally 2026-12-31, later the same day, for review; synthetic data only)
Synthetic data only: no rule, threshold or config value changed. This replaces the account split, AE numbers and IDs in the section above; older entries keep the AE numbers of their day.
- **AEs, base data and `--demo`:** SMB AE-1, 2, 3, 4; MM AE-5, 6, 7; Enterprise AE-8, 9; Strategic AE-10, 11. Still 11, still made up. The map, applied in one pass: old AE-4 is AE-5, old AE-5 is AE-6, old AE-6 is AE-7, and the others keep their number. The old AE-7 (Enterprise) is gone and its one account, Maple (A-2004), goes to AE-9. The new AE-4 covers SMB. Lantern Partners (A-1004) moved from AE-9 to AE-8, because the generator now picks from two Enterprise AEs.
- **100 `--demo` accounts:** 61 SMB, 21 MM, 10 Enterprise, 8 Strategic, a made-up split. Gorse (A-0006) has 120 employees in `--demo` only, so no demo account has an invalid count, and the demo's `_expected.csv` leaves out its `size_invalid` row; the base data keeps -20.
- **A-2020 to A-2085 are now** 49 SMB (the first 49 rows as before; 13 for AE-1, 11 for AE-2, 10 for AE-3, 15 for AE-4, so each SMB AE has 15), 8 MM (A-2069 to A-2076, four each for AE-5 and AE-7), 6 Enterprise (A-2077 to A-2082, three each for AE-8 and AE-9) and 3 Strategic (A-2083 to A-2085, AE-10 and AE-11, with no growth because Strategic has no size minimum on the warm outbound list).
- **Results on the demo, as expected:** the same outcomes as above with the new numbers: T01 Elm AE-8, T03 Birch AE-2, T04 Hazel AE-6, T06 Maple AE-9, T10 UnknownCo AE-1; 4 stated-need alerts, 6 adoption alerts, 4 held; the same 11 accounts on the warm outbound list (6 for AE-6, one each for AE-1, AE-2, AE-3, AE-5 and AE-7); all 18 checks pass.

## New secondary alert and warm outbound rule (built locally 2026-12-31, later the same day, for review; synthetic data only, nothing sent)
**Partly superseded the same evening:** the warm outbound list is gone; see "Three buckets" below.

The user's request and wording, 2026-12-31. Every number and list is a placeholder in `config.yaml`, not verified Wispr policy. v1, inbound routing, stated-need alerts and the exclusions are unchanged. This replaces the adoption alert as the secondary alert, and the growth rule and size minimum of the warm outbound list; the older sections keep the rules of their day.
- **Adoption alert off (`v2.adoption_alert: false`).** Its code is kept and its tests run with it on (`tests/adoption_on.py`). Daily users stay in `account_metrics.csv`; the adoption columns say `off`.
- **Meaningful signal (`signals.py`; `alerts.csv` value `meaningful_signal`).** One alert per account to its current AE, naming every signal with its evidence and dates. Per segment, in `meaningful_signal`:
  - `admin_clicks`: a workspace admin clicked SCIM, Audit logs, MDM or Usage by person in the last 14 days (inclusive), and nobody from the account has sent a Talk to Sales request since that click. Requests are matched by the inbound matcher itself (`inbound.request_dates`). Dates only, so a request on the same day counts as since; each click is judged on its own.
  - `workspaces`: 2 or more workspaces with 3 or more people active in the 14-day window each. Requests don't matter here.
- **Held, not sent** (`signal_alert_held` in review, `signals.csv` says why): an Open opportunity, a Closed Won or the closed lost pause, as adoption was; also no single Sales owner, an invalid count or a duplicate identity (`possible_signal_held`, quoting no counts). A missing count uses the default segment's rules.
- **Files (`--demo` only):** `workspaces.csv`, `workspace_admins.csv`, `click_events.csv`. A signal whose files are missing doesn't run, nor does `admin_clicks` without `--requests` (new on `evaluate-v2` and `growth-list-v2`); the commands say so. That real admin clicks are logged this way is an assumption. One workspace per contact, because usage has no workspace.
- **Warm outbound (`growth.py`).** High-fit: the top `growth_list.high_fit_share` (20%) of the segment's accounts by employee count, valid counts only, rounded up, Strategic included; ties with the last one in are in. Listed when the first user or a decision maker (`warm_outbound.decision_maker_titles`, whole words) signed up in the last 7 days. Newest first, then larger; trigger, date and title shown; 10 per AE. Every earlier exclusion stays, plus an account with a signal alert in the same run. A missing count isn't ranked and is left off. Snapshots stay in the data, but no rule reads them, so `only_one_snapshot` and `no_recent_snapshot` are gone. Proposed weekly; nothing is scheduled.
- **Demo data:** the 100 accounts, 61/21/10/8 split, AEs and 10 requests are the same (made-up fixtures, not market data). New: the workspaces, admins and clicks, two accounts whose people all signed up in the last week (A-2041 Ironvale, A-2071 Silverthorne), and one new decision maker each at Rowan, Fennimore, Thornavale, Ellesquay, Quarry Studios (A-1006) and Pemberwick (A-2021). The new contacts come after every existing one, so no ID moves.
- **Results on the 10-request demo (tested):** 6 signal alerts: Acme AE-1 (2 workspaces), Juniper AE-2 (clicks), Larch AE-7 (3 workspaces), Nettle AE-9 (clicks), Oak AE-10 (4 workspaces), Pine AE-11 (both). 4 held: Kestrel (open opportunity), Maple (Enterprise customer), Aspen and Bayberry (closed lost recently). Hazel's click came before its request, so it has only its stated-need alert. 7 listed: Quarry AE-10, Fennimore AE-2, Ironvale AE-4, Rowan AE-6, Thornavale and Silverthorne AE-7, Ellesquay AE-8. 4 left off: Violet and Xylem (no clear owner), Wren (duplicate identity), Pemberwick (128 employees, not high-fit). With the 20 requests, Juniper has no signal alert: its own request came after its clicks.
- **Checks: 20.** 19 finds the signals again from the files and wants exactly those in one alert or one hold, with the same dates, admins, features, workspaces and people counts; a hold needs a reason the data shows, and an account with one must not be alerted. 20: no high-fit account with a new sign-up is missing from the list or left off for no reason. 5, 6, 7, 9, 13, 16 and 17 follow the new rules. The re-segmented run passes 8.
- **Check 19's first failure was real.** In the tests, `evaluate-v2` ran without `--requests` while the checks had them, so the click signals were missing and the check said so. The test runs were fixed, not the check, and that case is now a test. The same review found two gaps in the check itself, now closed with broken-copy tests: it didn't compare the evidence, and it accepted a hold with no valid reason.
- **Presentation (later the same day; display only, no rule, routing, ranking or fixture changed):** in a terminal, `demo_v2.sh` waits for Enter before each step and between the parts of steps 2 to 4; piped output, CI or a `DEMO_PAUSE` value runs unattended. Step 2 is one line per request (`show outcomes`) and three full-width worked messages instead of a message column; the form table no longer shows the stated need, which isn't a form field. The demo says that the email-first form is a proposal, not built, and that lookups are synthetic. Step 4 shows a mock note for a listed account with a support request in the run (Rowan, T07), read from `support.csv`: context, not an exclusion or an integration.
- **Wording fixed:** the inbound reason and message for a paused account now say "meaningful-signal alert" instead of "adoption alert". Text only.

## Three buckets: clear inbound, high-intent, high-fit (built locally 2026-12-31, evening, for review; synthetic data only, nothing sent)
The user's request, 2026-12-31. Every number is a placeholder in `config.yaml`, not verified Wispr policy.

- **Names.** Clear inbound signals (stated needs), high-intent signals (existing workspaces and users), high-fit signals (new sign-ups). "Warm outbound" and its list are gone.
- **High-fit (`high_fit.py`, `high-fit-alerts-v2`; was `growth.py`, `growth-list-v2`).** A real-time alert for a sign-up on the as-of day: a high-fit contact at any account, or a first user or new workspace at a high-fit account. Enterprise and Strategic alert on contacts only (the deck: contacts first in the upper market, to avoid noise). One alert per account, and none beside another alert in the run. Outputs `high_fit_alerts.csv` and `not_alerted.csv`.
- **Three more high-intent signals (`signals.py`).** `adoption_spread`, `champion_move` (needs the new optional `person_moves.csv`) and `usage_dip`. My placeholders: 14 days and 3 new people; 14 days; 30% (the user's) and 5 people.
- **Small orgs (`v2.small_orgs`).** Talk to Sales requests from SMB companies under 100 employees go to a sales agent or self-serve (`self_serve.csv`), after Support, open opportunities and customers. Later the same day the user extended it to high-fit alerts: a high-fit contact at a small org makes none (`small_org`).
- **Two-field form.** `demo/v2_requests_12/` (now `demo/v2_requests_11/`, see the last dry-run section): email and request type first; the rest is looked up or asked later. A proposal, not built.
- **Demo examples.** Cobbleton (spreading), Castlereigh (a heavy user from Cresswater), Brantmoor (a dip); high-fit today: Fennimore (a new workspace) and Ellesquay (a CIO); Greywether stays quiet (Enterprise, an ordinary user).
- **Checks: 21.** 6, 7, 13 and 20 now cover the high-fit alerts, 19 covers all five signals, and 21 is the small-org rule. Check 19 first failed because the dip alert didn't give its dates; the alert was fixed, not the check.

## Matching the new deck (built locally 2026-12-31, night, for review; synthetic data only, nothing sent)
The user's request and answers, 2026-12-31. The deck shows more of the GTM ops design than this prototype builds.

- **Deck only, not built (the user's decision):** opportunity creation, the Talk to Sales form and its workflow, real-time enrichment, the sales agent. The demo has examples of accounts that came in through Talk to Sales, and says what isn't built.
- **Opportunities, as the deck has them:** only a verified inbound request creates one directly. High-intent and high-fit signals are alerts only; one is created only if the rep accepts. Small orgs still get high-intent alerts.
- **Closed-lost pause per segment.** `closed_lost_pause_days` moved into each segment and `invalid_count_rules` (30 in all). A config that still has the one global value is rejected with a pointer.
- **Custom windows need a manager.** New optional last column `closed_lost_pause_approved` (yes or blank) in `mock_salesforce_accounts.csv`. Without approval the window is ignored, the segment's default applies, and a `pause_window_not_approved` row goes to review. Bayberry's 90 days is approved in the demo. Check 17 covers both.
- **Wording.** "CSM" everywhere; high-intent and high-fit are hyphenated on screen, in saved text and in docs. File, column, config-key and older reason-code names are unchanged.
- **Featured messages:** Elm and Harborline. Maple's expansion is no longer featured; its rule and tests stay.
- **Results unchanged:** the same requests, owners, alerts and holds as before, and still 21 checks.

## One AE moved from Strategic to Enterprise (2026-12-31, night; the user's request)
Replaces the split given in the sections above. Still 11 made-up AEs: SMB AE-1, 2, 3, 4; MM AE-5, 6, 7; Enterprise AE-8, 9, 10; Strategic AE-11.

- **AE-10 is now Enterprise.** Its Strategic accounts go to AE-11: Beacon Partners, Quarry Studios, Oak Global and Meridock Industries. Oak's high-intent alert goes to AE-11. AE-11 now has all 8 Strategic accounts in `--demo`.
- **AE-10's Enterprise accounts:** Lantern Partners (the generator picks from three AEs again), and Norvendale and Pallisport, moved from AE-9 and AE-8. In `--demo`, AE-8 has 3 accounts, AE-9 has 4 and AE-10 has 3.
- **Base data:** only owners changed (AE-10's segment, and Lantern, Beacon and Quarry Studios). No rule, threshold or config value changed.

## Demo changes from the dry run (built locally 2026-12-31, for review; synthetic data only, nothing sent)
The user's request. Replaces what the sections above say about the expansion alert, the 12 requests and the demo's dates.

- **Expansion requests alert.** Every expansion request from a Closed Won account makes a stated-need alert to its AE, labeled as expansion, with the request's own words as the reason; one alert per account per run. The account's other requests still go to the CSM with no alert (**superseded 2027-01-01:** the CSM gets an alert, see "Owner alerts"), and its high-intent and high-fit alerts stay held. Check 16 fails on any other alert there (since 2027-01-01, other than the CSM's), and on an expansion request with no alert.
- **"Other" shows its text** in the outcomes table and in "Also given".
- **11 requests** (`demo/v2_requests_11/`): Northwind is out (the ambiguous-domain rule and its tests stay), T08 is a personal address with no company name or lookup, and UnknownCo, Harborline and Tinfoil are T09 to T11.
- **The demo's today is 2026-12-31**, in a config copy in the run folder (`show set-as-of`). `config.yaml` keeps 2026-12-15, so the base tests and CI don't move. The request dates are 16 days later. Aspen was closed lost 14 days before as-of and Bayberry 60. The older request folders still run on 2026-12-15.
- **High-intent examples.** Pine's admin click is today, and Pine is the alert shown in full, with one next step for its two signals. Aspen and Bayberry are held on `adoption_spread` instead of clicks; their new people and workspaces come after all existing ones, so no ID moves.
- **Results on the demo (tested):** 4 requests to an AE, 1 to the CSM, 3 from small orgs, 1 already with an AE, 1 to Support, 1 to RevOps; stated-need alerts for Elm AE-8, Hazel AE-6, Maple AE-9 and Harborline AE-5; the same 9 high-intent alerts; 4 held; 2 high-fit alerts; 21 checks pass.

## Owner alerts (built locally 2027-01-01, for review)
The user's rule: a Talk to Sales request always alerts whoever already has the account. The assignment doesn't change.

- **Open opportunity:** a `stated_need` alert to the account's one current AE, whatever the request asks for, including Other, unlisted needs and needs its segment doesn't alert on. The request stays in `existing_conversations.csv`: no routing, round robin or new opportunity.
- **Closed Won, not an expansion:** a `customer_request` alert (a new type) to the one current CSM, not the AE. The request stays in `customer_requests.csv`. An expansion request still goes to the AE, so an account with both gets one alert of each type.
- **Support requests, small orgs and RevOps reviews:** no change, no alert.
- **`alerts.csv`:** one row per account and type per run, naming every request in its own words (Other's text, not "Other"), with "open opportunity, expected close <date>" ("overdue close <date>" once it has passed) or "Closed Won <date>, not an expansion request". A request with no words of its own gives its request type or help topic, or "no need given".
- **`mock_messages.csv`:** one message per alerted request, in the same layout. "Why you" says they have the open opportunity, or that they are the CSM.
- **No single current AE or CSM:** nobody is guessed. The request stays in its file, and RevOps gets one `alert_owner_missing` review row per account, which isn't a second outcome.
- **High-fit:** the `--inbound` loader accepts `customer_request` and doesn't count it as a stated-need alert. High-intent and high-fit results are unchanged.
- **Checks: still 21.** 1, 3, 4, 9, 10 and 16 changed; they work out the CSMs, close dates and words from the inputs, and fail when an owner alert or its message is missing or goes to the wrong person.
- **Demo screens:** "Where every request went" shows "CSM alert" and counts alerts to AEs and CSMs; the three "went elsewhere" tables (the CSM, Support and RevOps) have a "Request type" column (blank: "not given"), and the first an "Alert" one. A request on an open opportunity went to its AE, so it counts as "to an AE" and is not in the "went elsewhere" tables (the user's rule, 2027-01-01). Display only: the saved files are unchanged.
- **Results on the 11-request demo (tested):** the same outcomes; 6 alerts: Elm AE-8, Hazel AE-6, Maple AE-9, Harborline AE-5, Kestrel AE-5 and Dunlin CSM-1; 6 mock messages; 9 high-intent alerts, 4 held and 2 high-fit, as before.

## Remaining (for review)
- **Three buckets (2026-12-31) open points:** whether Wispr can link a person's old and new emails; whether a dip needs more than one week of history; industry for high-fit (not in the data); which small-org questions need a sales agent rather than self-serve.
- **Meaningful signals and new sign-ups (2026-12-31) open points:** whether admin clicks are logged like this at all; the feature list, 14 days, 2 workspaces and 3 people; whether the workspace signal should also stop after a request; whether 20% of a segment is the right high-fit share, given that it moves with the accounts in the data; and whether the title words are the right ones ("vice president", SVP, EVP, CEO, CFO, CIO, CISO, COO, CRO and CTO were added later on 2026-12-31, and now match).
- **Deck changes (2026-12-31) open points:** whether 30 days is the right pause and who sets a rep's window; whether a request during the pause should also lift the adoption hold (it doesn't); whether a new company's size should come from the lookup instead of the form; keeping one AE per new domain across runs (no history yet); geography (not in this change).
- **Form and opportunities (2026-12-30) open points:** whether the expansion words and loss reasons match Sales practice; whether an Enterprise customer's non-expansion request should reach anyone besides the CSM (who gets an alert since 2027-01-01); churn (none in the data, so every Closed Won counts as a current customer); a real lookup and plan source (both made up here); whether help topic should change routing beyond expansion (it doesn't).
- **Demo feedback (2026-12-30) open points:** reading the stated need from the form's free text (a next step, not built; the synthetic data has it already matched); the keyword lists (a sales word and a support word together go to RevOps); whether domain routing and round robin are what Sales wants; "already alerted" is per run only until alerts are recorded; the size minimum vs the midpoints.
- **Known limit: no history between runs.** The prototype keeps no record of what it has already sent, so each new run can alert again on the same request (a stated-need alert), the same admin click (until it leaves the 14-day window or somebody from the account asks) or the same workspaces (while they stay active). Within one run there is at most one alert per account and type. Next step: a record of alerts already sent, checked before alerting.
- The evaluator is for complete-coverage synthetic data only (see the coverage assumption). Using it on real exports needs coverage metadata or another check first.
- The placeholders (as-of, 14-day window, 10 dates, the hot rule's 20% shares, the floor of 50, the 1,000 any-size cap, +20%, segment cutoffs, the SMB default for a missing count) and the tier and last-signal choices are prototype assumptions, still to be confirmed or replaced with real definitions.
- `_expected.csv` relabelled (2026-12-26): still "expected … not a result", and `test_every_expected_scenario_is_checked_against_actual_output` now checks every scenario's expected route against the evaluator's actual output. Only the status text in the generated file changed; to revert, restore `EXPECTED_STATUS` in `generate.py`.
- **Next step, not built: a hand-picked flag for high-fit** that lets in a smaller account with a logo worth winning, below the high-fit cutoff. A person would set it; nothing guesses it.
- **Next step, not built: test whether high-fit alerts pay off.** Compare time to convert for accounts AEs contacted after an alert against similar accounts left to self-serve. Until then, "sales speeds it up" is not shown.
- **Segments: built locally on 2026-12-29, for review** (see "Segments" above). Open: the made-up AE split, and the next segment rule (job titles), not built.
- **Alert-rule change: built locally on 2026-12-28, for review** (see "Alert-rule change" below). Open question: whether the 20% shares should differ by segment once real data exists (the config allows it). Whether the floor of 50 and the cap of 1,000 (raised from 200, then 500) are right, and whether routing past an invalid count (decided 2026-12-28) should stay once real data exists.
- **Day 6 draft email: cut from v2 (2026-12-28).** `src/pql_scorer/v2/drafts.py` was moved outside the repo, not deleted (same SHA-256). It was never wired into the CLI or tested. `v2.draft_max_age_days` stays in `config.yaml` and `settings.py`, now unused. With the file gone, ruff passes, so CI's lint step no longer fails on it.
- **Day 5b open points:** whether the need list, the Other rule and "one alert per account per run" match real Sales practice, and whether plans should come into it (the `--demo` data shows them; no rule uses them).
- **Segment questions for review:** whether the SMB default for a missing count is right for real accounts (it hides missing data from the segment, though `size_status` still says `missing`), and the cutoffs themselves.
- Day 5 open points: confirm the synthetic precedence (a unique linked contact routes even on a personal or shared domain), the conservative address subset, and whether historical as-of snapshots are needed (today they're rejected when later rows exist). CI smoke steps for the three v2 commands, and the v2 demo, passed on GitHub on 2026-12-29 (commit 2426011).

## Alert-rule change (built locally 2026-12-28, for review; placeholder values)
**Requirement (given 2026-12-28):** alert thresholds by segment. An account is hot when 20% or more of the org is using Wispr, or, to cut noise, when 20 or more people use it and the org has under 100 employees (first given as "more than 20", corrected to "20 or more" on 2026-12-28).

**Decisions taken with you, 2026-12-28:**
- *Under 100 employees:* only the more-than-20 rule applies, not whichever of the two fires first. **Replaced by the 50 floor** (later 2026-12-28).
- *"Using":* daily, meaning 10+ distinct dates in the 14-day window.
- *The old rule:* the new rule replaces the 15-on-one-team rule.
- *Missing count:* the more-than-20 rule applies. **Replaced by the 50 floor** (a missing count takes its default segment's floor).

**Prototype choices made while building it:**
- An invalid count: first the count rule with the alert held, then never hot, and finally (decided with you, 2026-12-28) only the any-size rule (now the 1,000 cap), with that alert routed.
- A fixed number of daily users is hot at any size: 200 when first requested on 2026-12-28, raised to 500, then to 1,000, the same day. It's built as a cap on every threshold, so one function still gives one threshold per account.
- The floor (2026-12-28, later the same day): "raise the floor from 20 to 50, and raise the upper threshold from 500 to 1000; same 20% rule for other cases". You chose a floor at every size, not only under 100, so no larger org ever needs fewer daily users than a smaller one. It replaced `hot_small_org_under_employees` and `hot_small_org_min_daily_users`; both old keys are now rejected with a "replaced" message.
- The share is per segment in config, all four at 20%. Since 2026-12-29 the floor, cap, growth signal and alerting needs are per segment too (see "Segments").
- Teams no longer matter for hot, and a blank team counts.
- Acme stays at 400 employees and is rebuilt to exactly 80 daily users.
- The hot count and its threshold replace "hot team" as the mock last signal.

**Why it's built this way (for learning).**
- *Exact fractions, rounded up.* 20% of 249 is 49.8. Rounding up means "20% or more" is never met by 49 people, and a config value of 0.2 is read as exactly 1/5, not as a binary float.
- *One function for the threshold.* `settings.hot_threshold` (given a segment's rules by `settings.segment_for`) is used by both the evaluator and the generator's safety net. The generator tests work the threshold out independently, by hand, so a mistake in that one function still fails a test.
- *Fixture IDs kept stable.* Acme's extra contacts are numbered after the other fixtures, so the inbound tests and the CI smoke requests (C-0001, C-0021, C-0030 to C-0033) didn't have to change.

**Superseded.** The 2026-12-26 provisional proposal (options A to E) is replaced by this section. The data point it recorded still holds: neither of v1's deferred branches fires on the synthetic data.
