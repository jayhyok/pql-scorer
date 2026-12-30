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

# Without installing or downloading anything, use the existing environment directly:
.venv/bin/pytest -q
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pql-scorer generate-v2-data --out <new folder>   # v2 synthetic data (Day 3)
.venv/bin/pql-scorer evaluate-v2 --data <v2 data> --out <new folder>   # v2 evaluator, local mock outputs (Day 4)
.venv/bin/pql-scorer route-inbound-v2 --data <v2 data> --requests <own folder>/requests.csv --as-of YYYY-MM-DD --out <new folder>   # Day 5 (+5b stated needs)
.venv/bin/pql-scorer growth-list-v2 --data <v2 data> --out <new folder>   # weekly warm outbound list (2026-12-29)
PQL=.venv/bin/pql-scorer PY=.venv/bin/python ./demo_v2.sh   # v2 demo into runs/demo-v2-<time>/, ends with the quality checks
.venv/bin/python -m pql_scorer.v2.checks --data … --config … --evaluate … [--requests … --inbound …] [--growth …]
```

## Versions

- **v1 (kept as built):** `score`/`diff` (usage scoring) and `alerts` (product signals v1, `demo.sh`). Its history is in `PLAN.md`.
- **v2 (in progress):** `src/pql_scorer/v2/`, the `v2` block of `config.yaml`, and `tests/test_v2_*.py`. Day 3 (schema, synthetic data, fixtures, `_expected.csv`), Day 4 (the evaluator: hot alerts, signal parking, review queues, local mock outputs) Day 5 (the inbound matcher: mock owner routing for known contacts, human review for everything else), Day 5b (a `stated_need` alert in the inbound matcher, from a placeholder list in config) segments (2026-12-29: every v2 alert rule belongs to a segment in `v2.segments`) and the weekly warm outbound list (the growth list; 2026-12-29, `growth-list-v2`) are built. Since 2026-12-29 v2 outputs say "adoption" where they said "hot"; internal code names still say hot. The Day 6 draft email is cut from v2; `drafts.py` was moved outside the repo, not deleted. See "Product signals v2" in `PLAN.md` for goals, assumptions and expected outcomes.

## Rules

- **Scoring weights live in `config.yaml`.** Never hard-code weights or thresholds in Python; read them from config.
- **No secrets or real customer data in git.** `.env` and data exports must be in `.gitignore`. Use synthetic data in tests and fixtures.
- **Small steps, straight to main.** Commit small, working, tested changes directly to `main`; open PRs later, when someone needs to review.
- **Plan first.** Explain your plan before writing code, and keep each change small enough to review.
- **Keep v1 working.** Don't change v1 behavior, data folders or the `evidence/` folder to make v2 fit. Put new behavior in a versioned path (`v2/`).
- **Placeholders are labelled as placeholders.** v2's as-of date, 14-day window, 10-date daily rule, thresholds, employee segments (SMB/MM/Enterprise/Strategic) and the SMB default for a missing count are prototype assumptions, not verified facts (the segment cutoffs, SMB 1-499, MM 500-2,499, Enterprise 2,500-9,999 and Strategic 10,000+ since 2026-12-29, match the size options on Wispr's Talk to Sales form so one form answer places an account; they are still an assumption, not Wispr's confirmed segments or territories). Say so in code, config and docs.
- **Expected is not tested.** Day 4/5 outcomes in `_expected.csv` and `PLAN.md` are expectations until an engine produces them and a test compares the two. Never report them as results.
- **Identity before clues.** An `account_id` is the key, and known contacts link only through it, never through a domain. Unassociated (unknown) senders default to human review until an explicit rule exists. That includes a domain matching exactly one account, a domain matching two or more, a personal domain, no match, and too little information. Domain clues can suggest candidates; they never auto-route.
- **v2 decision rules are prototype assumptions, not verified Wispr policy:** the 14-day inclusive window, 10 distinct dates, the segments and every rule in them (adoption: daily users at or above the segment's share of employees, 20% for every segment, never below its floor of 50 or above its cap of 1,000; growth +20%; which listed needs alert), the made-up AE split across segments, the default segment for a missing count (all its rules), and `invalid_count_rules` (the 1,000 cap, +20% growth, every listed need), the employee segment as the mock tier, and the hot count as Acme's mock last signal. The hot rule replaced "15 on one team" on 2026-12-28. Rules not built in v2 (v1's 10%-of-employees and one-team rules, and other v1 alert types) are deferred, never silently applied.
- **Review instead of guessing.** A missing or conflicting Sales owner, a missing or invalid size, or two contact IDs sharing a normalized email goes to review, and a hot alert there is held rather than routed. With a missing or invalid size, an existing mock CRM tier is kept, never cleared. Bad input rows (duplicate contact-dates, future usage or CRM dates, broken keys) stop the run rather than being skipped.
- **Exception for v2 employee counts only (v2 evaluator, `src/pql_scorer/v2/`).** The "missing size" part of "Review instead of guessing" does not apply to a blank v2 `employee_count`. That count takes `v2.missing_employee_segment` (SMB, a placeholder in config), adds no review item and holds no alert. `size_status` stays `missing`, penetration stays blank, and the default fills only a blank mock CRM tier; an existing tier is kept. An invalid v2 count still goes to review with no segment. A second v2-only exception: a hot alert from the 1,000+ any-size rule (the cap) is routed, not held, when an invalid count is the account's only problem; the size still goes to review. Owner and identity problems still hold it. Everything else in that rule, and all v1 behavior, is unchanged.
- **Untrusted is not unknown and not zero.** When contact identity is ambiguous (a shared normalized email), write identity-dependent metrics as `untrusted` and keep possibly inflated counts out of review text.
- **Inbound (Day 5):** only one exact, well-formed address matching exactly one contact row with an account link can route, and only to one unambiguous Sales owner on an explicit as-of date. Everything else is human review. That includes duplicates, blank links, and malformed or incomplete requests. It also includes unknown or unassociated senders on personal, shared, ambiguous, single-account or unmatched domains. A known, unique, well-formed linked contact may still route on such a domain; that is a synthetic prototype assumption, not confirmed policy. The address check is a conservative prototype subset, not RFC validation. A historical as-of fails if any data row is later.
- **Segment rules (v2, 2026-12-29):** every v2 alert rule comes from the account's segment in `v2.segments`, looked up with `settings.segment_for` by both the evaluator and the inbound matcher. Never write a segment name in rule code; change rules and segments in config only. Each AE covers one segment (`owners.csv`; the made-up split since 2026-12-29: SMB AE-1, 2, 3; MM AE-4, 5, 6; Enterprise AE-7, 8, 9; Strategic AE-10, 11), and no default account has a mismatch. If an account's current AE covers another segment, the alert still goes to that AE and an `owner_segment_mismatch` review row goes to RevOps; never reassign automatically.
- **Warm outbound list (the growth list; v2, 2026-12-29):** growing accounts that would likely convert through self-serve eventually; sales help is there to speed that up, and AEs work the list when they have time or need more pipeline. It is weekly, up to 20 accounts per AE, optional to work, and never an alert. **Size filter (2026-12-29):** a growing account is listed only if its employee count is at least its own segment's `growth_list.min_share_of_segment_max` (0.5, an untested placeholder) of the segment's max, rounded up (SMB 250, MM 1,250, Enterprise 5,000; null for Strategic: no minimum), so sales time goes where the estimated contract value should be higher; it follows the cutoffs. Under it: `below_segment_minimum_size` in `left_off.csv`; a missing count: `missing_employee_count` (still SMB everywhere else). The filter touches this list only, never an alert, routing or review result, and quality check 7 checks it. Both parts are untested hypotheses (that these accounts would convert on their own, and that sales speeds it up); never say they convert faster than cold accounts. The command, `growth_list.csv`, config keys and code names keep "growth list". Growth alone never makes an alert; it only puts an account on its current AE's weekly list (`growth_list.csv`), ranked within one AE and segment up to the segment's `growth_list.max_accounts`. Change compares active people now with the newest snapshot at least `v2.growth_lookback_days` old, or the first one, and always shows the days compared. An invalid count, no clear owner, a duplicate identity or no earlier snapshot leaves the account off (`left_off.csv`); never guess. A mismatched AE keeps the account and the row is marked; never reassign. Both values are placeholders.
- **Quality checks (v2, 2026-12-29):** `pql_scorer/v2/checks.py` must stay independent of the rule code (no settings, evaluate, inbound or growth imports): it works out segments, thresholds, owners and mismatches from config and the input CSVs, and fails closed on a missing file, column or value. Check 2 (one alert per type) is per run; the matcher keeps no history between runs.
- **Stated needs (Day 5b, inbound only):** the master need list (`v2.stated_need_list`) is a placeholder. A request that would route and names at least one listed need other than Other routes; the needs its segment alerts on make one `stated_need` alert per account per run, and the other listed needs and any unclear parts are named in its reason (a listed need the segment doesn't alert on routes with no alert, and the reason says so). Only Other or unlisted needs go to `need_unclear` review, naming the Sales owner. A blank need routes with no alert. A sender who goes to review still goes to review, with the need in the detail. Employee count never blocks it. The data has no plan field, so every account is treated as being on the Growth plan.
- **"Daily" in v2 is a distinct-date proxy** (10+ distinct dates in 14 days), not same-day daily actives. Say "distinct dates" in outputs.
- **Complete-coverage assumption.** The v2 evaluator reads a missing usage row as "no activity". That is true of the synthetic data only. Don't present it as safe for partial real exports.
- **v2 outputs go to a new folder outside the input tree**, created by the run. The files aren't written atomically as a set; on failure, report what was created and delete nothing.
- **One Sales owner at a time.** Signature never swaps the owner automatically; reassignment is a person's dated change. CS supports product value and isn't the commercial owner.
- **Never overwrite or delete data you didn't create.** Generators create files exclusively and refuse collisions. On a partial failure, report what was created instead of deleting.
- **No live systems.** The "Salesforce" file is a local mock. No live CRM, enrichment or automated external email.
