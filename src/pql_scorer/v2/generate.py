"""Synthetic accounts, contacts and fixtures for product signals v2 (Day 3).

Everything here is made up. Company domains use the reserved ``.example`` TLD, and the one
personal-email contact has an obviously fake name. The "Salesforce" file is a local mock CSV:
nothing here talks to a CRM, an enrichment service or email.

**The v2 schema is deliberately simpler than v1's alert data:**

* ``account_id`` (``A-0001``) is the stable key. It never depends on a name or a domain.
* ``contacts.account_id`` is a foreign key set from what the fixture *knows* (the contact belongs
  to that account), never inferred from the email. It is blank for inbound contacts nobody has
  associated yet: a personal email, or a domain claimed by two accounts. Those go to human review.
* Domains and aliases live in ``account_domains.csv`` and are only *clues* for matching a
  blank-account contact. A shared domain or a personal domain is not a match.
* ``team`` is a plain text field on each contact, and so is ``department`` (2026-12-31, display only: no
  rule uses it). There is no department object.
* Ownership is a dated list of assignments: one Sales owner at a time (reassignment is a new row,
  never an automatic swap at contract signature), plus an optional CS owner who supports product value.

**Two kinds of accounts:**

* *Fixtures* (``A-0001`` to ``A-0006``) are built by hand with no randomness, so they are identical
  for every seed. All their dates are relative to ``as_of``. Each demonstrates one expected Day 4/5
  outcome, written to ``_expected.csv``. Those outcomes are expectations written before the engines,
  never results: the evaluator's tests compare them with what the engine actually produces.
* *Filler* (``A-1001`` up) is seeded random data, built so it can never cross a threshold.
* *Hazel* (``A-0007``, added 2026-12-29) is one more hand-built account: MM, AE-6, live for 42
  days and growing, first made for a list that is gone. Its rows come after every other row, so no existing row
  or ID moves; its contact IDs follow the filler's.

* *Demo accounts* (``A-2001`` up, 2026-12-30) only with ``--demo``: made-up accounts for ``demo_v2.sh`` (a
  second adoption alert in each segment, growing accounts on AE-6, an account with no Sales owner, one
  with two, one with a duplicate email, and named contacts for the demo's Talk to Sales requests; A-2016
  and A-2017, two more growing AE-6 accounts, come after those contacts; A-2018 and A-2019, added 2026-12-31, are
  hot, growing SMB accounts in the closed lost pause, after those; A-2020 to A-2085, also 2026-12-31, are 49 SMB,
  8 MM, 6 Enterprise and 3 Strategic accounts that bring the demo to 100, see ``DEMO_MORE_SMB``). Their rows
  come after every base row (``usage.csv`` is sorted by date, so there they interleave), so the base files are
  unchanged without ``--demo``. Since later on 2026-12-31 ``--demo`` also writes workspaces, their admins and click
  events and a person move (the high-intent signals), and some accounts have new sign-ups (the high-fit signals): see
  ``DEMO_MORE_WORKSPACES``, ``DEMO_CLICKS``, ``DEMO_FIRST_USERS``, ``DEMO_DECISION_MAKERS``, ``DEMO_LATE_SIGNUPS`` and
  ``DEMO_PAUSED_SIGNUPS``.
  They add no ``_expected.csv`` rows: no test compares them. ``--demo`` also gives
  Gorse (``A-0006``) 120 employees, so no demo account has an invalid count.

``account_snapshots.csv`` (2026-12-29) has each account's active people once a week, ending on as_of and
going back 90 days, at 90, 83, ..., 6 days, then as-of (91 days until 2026-12-30; Hazel: 42). The as-of
value is the evaluator's active contacts; older values follow a fixed made-up pattern (no random draws): see
``SNAPSHOT_CHANGE``.

Before writing, the generator checks the settings are ones the fixtures support, then measures the
rows it built and confirms every expectation holds. If not, it writes nothing rather than emit a
false expectation. It never writes over an existing file (see ``generate``).

The scorer must never read ``_expected.csv``; it is for tests and for checking by eye.
"""

from __future__ import annotations

import csv
import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from pql_scorer.v2.settings import HOT_SHARE, V2Settings, hot_threshold, segment_for

DEFAULT_SEED = 11
EXPECTED_STATUS = "expected (written before the Day 4/5 engines); not a result: tests/test_v2_evaluate.py compares it"

ACCOUNTS_COLUMNS = ["account_id", "account_name", "employee_count"]  # employee_count is raw text
ACCOUNT_DOMAINS_COLUMNS = ["account_id", "domain", "kind"]  # kind: primary or alias; both only clues
# account_id may be blank. department (2026-12-31) is a plain field on the contact, display only: no rule uses it.
CONTACTS_COLUMNS = ["contact_id", "account_id", "email", "team", "department", "title", "signup_date"]
USAGE_COLUMNS = ["contact_id", "date", "words_dictated"]
OWNERS_COLUMNS = ["owner_id", "role", "segment"]  # role: sales or cs; a Sales owner covers one segment
ASSIGNMENTS_COLUMNS = ["account_id", "owner_id", "role", "start_date", "end_date", "note"]  # end blank = current
CRM_COLUMNS = ["account_id", "size_tier", "last_signal", "last_signal_date", "signed_date"]
SNAPSHOTS_COLUMNS = ["account_id", "snapshot_date", "active_people"]  # weekly; as-of = evaluator's active contacts
EXPECTED_COLUMNS = [
    "scenario",
    "subject",
    "expected_match",
    "expected_route",
    "expected_owner",
    "expected_alerts",
    "expected_crm_update",
    "expected_reason",
    "status",
]
FILES = {
    "accounts.csv": ACCOUNTS_COLUMNS,
    "account_domains.csv": ACCOUNT_DOMAINS_COLUMNS,
    "contacts.csv": CONTACTS_COLUMNS,
    "usage.csv": USAGE_COLUMNS,
    "owners.csv": OWNERS_COLUMNS,
    "owner_assignments.csv": ASSIGNMENTS_COLUMNS,
    "mock_salesforce_accounts.csv": CRM_COLUMNS,
    "account_snapshots.csv": SNAPSHOTS_COLUMNS,
    "_expected.csv": EXPECTED_COLUMNS,
}
# Written with --demo only: mock opportunities (they change routing) and contact plans (display only), 2026-12-30.
# With --demo the mock CRM also has the account owner's closed-lost pause window (2026-12-31; blank: the segment's
# default) and whether a manager approved it (yes or blank; without approval the window is ignored).
CRM_DEMO_COLUMNS = [*CRM_COLUMNS, "closed_lost_pause_days", "closed_lost_pause_approved"]
DEMO_FILES = {
    "mock_salesforce_opportunities.csv": ["account_id", "outcome", "close_date", "loss_reason"],
    "contact_plans.csv": ["contact_id", "plan"],
    # 2026-12-31, for the high-intent signals: one workspace per contact, its admins, and in-product clicks.
    "workspaces.csv": ["contact_id", "account_id", "workspace_id", "workspace_name"],
    "workspace_admins.csv": ["workspace_id", "contact_id"],
    "click_events.csv": ["contact_id", "date", "feature"],
    "person_moves.csv": ["old_contact_id", "new_contact_id"],
}

# Synthetic owners. The AE split across segments is made up (4 SMB, 3 MM, 3 Enterprise and 1 Strategic since
# 2026-12-31; PLAN.md has the map from the old numbers), not a real territory plan: each AE covers exactly one
# segment, and a segment can have several AEs. These labels are data, matched against
# the config's segment labels by the engines; an owner whose label the config doesn't have is a mismatch.
OWNERS = (
    ("AE-1", "sales", "SMB"),
    ("AE-2", "sales", "SMB"),
    ("AE-3", "sales", "SMB"),
    ("AE-4", "sales", "SMB"),
    ("AE-5", "sales", "MM"),
    ("AE-6", "sales", "MM"),
    ("AE-7", "sales", "MM"),
    ("AE-8", "sales", "Enterprise"),
    ("AE-9", "sales", "Enterprise"),
    ("AE-10", "sales", "Enterprise"),
    ("AE-11", "sales", "Strategic"),
    ("CSM-1", "cs", ""),
)
SALES_OWNERS = tuple(o for o, role, _ in OWNERS if role == "sales")
FILLER_OWNER_DRAW = 3  # filler draws one number below this for its AE, as it did when there were three AEs,
# so every other random draw (sizes, contacts, usage) is unchanged by the AE split (no filler draws AE-4)

# The fixture numbers come from the Day 3 brief, adjusted on 2026-12-28 for the placeholder hot rule.
ACME_EMPLOYEES = "400"  # SMB (MM until 2026-12-29): 20% of 400 is 80 daily users, above the floor of 50
ACME_EVERY_DAY_ENGINEERING = 14  # the original Day 3 core: 14 engineering users active every day...
ACME_OTHER_TEAM_USERS = 4  # ...plus 4 daily users on sales, one engineering user on exactly the daily boundary
ACME_BASE_DAILY = ACME_EVERY_DAY_ENGINEERING + 1 + ACME_OTHER_TEAM_USERS  # 19; more are added up to the threshold
BIRCH_EMPLOYEES = "60"
BIRCH_USERS = 5
BIRCH_PRIOR_WORDS = 10_000  # words in the earlier 7-day interval
BIRCH_LAST_WORDS = 12_000  # words in the trailing 7-day interval: up 20%
SHARED_DOMAIN = "northwind.example"  # claimed as an alias by two accounts
PERSONAL_EMAIL = "synthetic.user.0001@gmail.com"

FILLER_ACCOUNTS = 8
HAZEL_ID = "A-0007"
HAZEL_EMPLOYEES = "2000"  # MM (Enterprise until the cutoffs changed, 2026-12-29)
HAZEL_OWNER = "AE-6"  # an MM AE (the old AE-5, renumbered 2026-12-31)
HAZEL_DAYS_LIVE = 42  # contacts signed up, the AE assignment started and snapshots begin this long ago
HAZEL_USERS = 6  # active every day with the same words: not hot (under any supported floor), no signal

# Snapshots (synthetic, made up): weekly for 91 days. Each account's change over that span, ending on the
# evaluator's active contacts; filler cycles through grew, flat and shrank. Not real history.
SNAPSHOT_EVERY_DAYS = 7
SNAPSHOT_HISTORY_DAYS = 90  # 2026-12-30: 90, 83, ..., 6, then as-of (91 before), so 90 days back is compared
SNAPSHOT_CHANGE = {"A-0001": 30, "A-0002": 2, "A-0003": 0, "A-0004": -2, "A-0005": 1, "A-0006": 1, HAZEL_ID: 4}
FILLER_SNAPSHOT_CHANGE = (1, 0, -1)
FILLER_FIRST = ("Alder", "Beacon", "Bramble", "Cinder", "Copper", "Granite", "Harbor", "Lantern", "Quarry", "Willow")
FILLER_SECOND = ("Labs", "Group", "Partners", "Studios", "Works", "Advisors")
FILLER_TEAMS = ("engineering", "sales", "marketing", "finance", "operations", "support")
FILLER_MAX_CONTACTS = 6  # fewer than any supported hot threshold at any size, so filler is never hot
FILLER_MAX_GROWTH = 0.10  # last interval at most 10% up, below any supported signal threshold
# Synthetic draw ranges for filler employee counts, not segments: fixed on 2026-12-29 at the cutoffs used until
# then, so changing the cutoffs in config never changes a filler count, contact or usage row. A range of None
# draws from its low end up to 8x it. A filler's AE comes from its segment under the config's cutoffs.
FILLER_SIZE_RANGES = ((1, 249), (250, 999), (1000, 9999), (10000, None))

# Fixture dates, as days before as_of, so the fixtures hold for any supported as_of.
SIGNUP_DAYS_BEFORE_HISTORY = 200  # fixture contacts signed up this long before the usage history starts
EARLIEST_DAYS_BEFORE = 700  # the oldest fixture date (Dunlin's owner start) is less than this before as_of

TITLES = {
    "engineering": "Software Engineer",
    "sales": "Account Executive",
    "marketing": "Marketing Manager",
    "finance": "Financial Analyst",
    "operations": "Operations Manager",
    "support": "Support Specialist",
    "legal": "Associate",
    "design": "Designer",
}
DEPARTMENTS = {  # 2026-12-31: each synthetic contact's department, from its team (display only)
    "engineering": "Engineering",
    "sales": "Sales",
    "marketing": "Marketing",
    "finance": "Finance",
    "operations": "Operations",
    "support": "Customer Support",
    "legal": "Legal",
    "design": "Design",
    "it": "IT",
    "security": "Security",
    "procurement": "Procurement",
}


class OutputCollisionError(FileExistsError):
    """The output folder already holds files this run would write."""


class OutputWriteError(OSError):
    """Writing failed partway; the message lists the files this run created."""


class UnsupportedSettingsError(ValueError):
    """The fixtures can't honestly show their expected outcomes under these settings."""


@dataclass
class _Out:
    as_of: date
    history_days: int
    rows: dict[str, list[list]] = field(default_factory=lambda: {name: [] for name in {**FILES, **DEMO_FILES}})
    next_contact: int = 1

    def day(self, days_before: int) -> str:
        return (self.as_of - timedelta(days=days_before)).isoformat()

    def account(self, account_id: str, name: str, employees: str, domains: list[str], signed: int | None = None):
        self.rows["accounts.csv"].append([account_id, name, employees])
        for i, d in enumerate(domains):
            self.rows["account_domains.csv"].append([account_id, d, "primary" if i == 0 else "alias"])
        signed_date = "" if signed is None else self.day(signed)
        self.rows["mock_salesforce_accounts.csv"].append([account_id, "", "", "", signed_date])

    def assign(self, account_id: str, owner: str, role: str, start: int, end: int | None = None, note: str = ""):
        """Assign an owner from ``start`` to ``end`` days before as_of (``end`` None: still current)."""
        end_date = "" if end is None else self.day(end)
        self.rows["owner_assignments.csv"].append([account_id, owner, role, self.day(start), end_date, note])

    def contact(self, account_id: str, email_domain: str, team: str, signup: int | None = None, email: str = "") -> str:
        """Add a contact. ``account_id`` is the known owner account, or "" for an unassociated inbound contact."""
        cid = f"C-{self.next_contact:04d}"
        self.next_contact += 1
        email = email or f"user{cid[2:]}@{email_domain}"
        signup_days = self.history_days + SIGNUP_DAYS_BEFORE_HISTORY if signup is None else signup
        self.rows["contacts.csv"].append(
            [cid, account_id, email, team, DEPARTMENTS.get(team, ""), TITLES.get(team, ""), self.day(signup_days)]
        )
        return cid

    def usage(self, cid: str, offsets: list[int], words: int | list[int]) -> None:
        """One usage row per offset (days before as_of); ``words`` is one number or one per offset."""
        per_day = words if isinstance(words, list) else [words] * len(offsets)
        for offset, w in zip(offsets, per_day, strict=True):
            self.rows["usage.csv"].append([cid, self.day(offset), w])

    def expect(self, *values: str) -> None:
        self.rows["_expected.csv"].append([*values, EXPECTED_STATUS])


@dataclass(frozen=True)
class Summary:
    out_dir: Path
    accounts: int
    contacts: int
    usage_rows: int


def generate(out_dir: Path | str, settings: V2Settings, seed: int = DEFAULT_SEED, demo: bool = False) -> Summary:
    """Write the v2 inputs to ``out_dir``. The same seed and settings always give identical files.

    Nothing is written if the settings are unsupported, or if ``out_dir`` already has any file this
    run would write (even an earlier v2 output): existing files, such as v1's ``data/alerts``, are
    never opened for writing. Use a new folder for each run.
    """
    check_supported(settings)
    out = _Out(settings.as_of, settings.history_days)
    out.rows["owners.csv"] = [list(o) for o in OWNERS]
    _fixtures(out, settings)
    _filler(out, random.Random(seed), settings)  # the only random part; fixtures above never see the seed
    _hazel(out, settings)  # after the filler, so no existing row or ID moves
    hot = {"A-0001"}
    files = dict(FILES)
    if demo:
        hot |= _demo(out, settings)  # after every base row, so no base row or ID moves
        _demo_opportunities(out, settings)  # the only base rows it changes are Birch's (see there)
        _demo_more_accounts(out, settings)  # after every row above, so no existing demo row or ID moves
        _demo_extra_daily(out)
        _demo_new_signups(out)  # after every row above: new contacts get the last IDs
        named, last = _demo_late_signups(out, settings)
        _demo_signals(out, settings, named, last)
        _demo_plans(out, settings)
        _demo_departments(out)  # the only other base cells it changes, with Gorse's count (see there)
        _demo_gorse(out)
        files.update(DEMO_FILES)
        files["mock_salesforce_accounts.csv"] = CRM_DEMO_COLUMNS
        for row in out.rows["mock_salesforce_accounts.csv"]:
            row.extend(DEMO_PAUSE_WINDOWS.get(row[0], ("", "")))
    _verify_expectations(out, settings, hot, acme_extra=DEMO_EXTRA_DAILY["A-0001"] if demo else 0)
    _snapshots(out, settings, set(DEMO_FIRST_USERS) if demo else set())
    out.rows["usage.csv"].sort(key=lambda r: (r[1], r[0]))

    path = Path(out_dir)
    _check_output(path, files)
    path.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    for name, columns in files.items():
        target = path / name
        try:
            # "x" = exclusive create: fails, without truncating anything, if the name exists by now
            # (a file, folder or link) even if it appeared after the check above.
            with _open_new(target) as f:
                created.append(target)
                writer = csv.writer(f, lineterminator="\n")
                writer.writerow(columns)
                writer.writerows(out.rows[name])
        except FileExistsError as exc:
            raise OutputCollisionError(_stopped(path, f"{name} appeared while writing", created)) from exc
        except OSError as exc:
            raise OutputWriteError(_stopped(path, f"can't write {name}: {exc.strerror or exc}", created)) from exc
    return Summary(
        path,
        accounts=len(out.rows["accounts.csv"]),
        contacts=len(out.rows["contacts.csv"]),
        usage_rows=len(out.rows["usage.csv"]),
    )


def check_supported(s: V2Settings) -> None:
    """Reject settings the hand-built fixtures can't honestly demonstrate."""
    problems = []
    acme_need = acme_daily_users(s)
    if acme_need < ACME_BASE_DAILY:
        problems.append(
            f"Acme needs only {acme_need} daily users: its fixture already has {ACME_BASE_DAILY}, so it can't sit "
            "exactly on the threshold"
        )
    lowest = _lowest_hot_threshold(s)
    if lowest <= max(FILLER_MAX_CONTACTS, HAZEL_USERS):
        problems.append(
            f"a hot threshold of {lowest} daily users (at or under {FILLER_MAX_CONTACTS}): other fixture and filler "
            "accounts could be hot too"
        )
    growth = (BIRCH_LAST_WORDS - BIRCH_PRIOR_WORDS) / BIRCH_PRIOR_WORDS
    birch_growth = segment_for(BIRCH_EMPLOYEES, s)[1].min_wow_growth
    if birch_growth > growth:
        problems.append(f"Birch's segment signal threshold is above {growth:.0%}: Birch's rise wouldn't be a signal")
    loosest = min(r.min_wow_growth for r in _all_rules(s))
    if loosest <= FILLER_MAX_GROWTH:
        problems.append(
            f"a signal threshold of {FILLER_MAX_GROWTH:.0%} or less in some segment: filler growth could look like "
            "a signal"
        )
    last_half = (s.daily_active_min_days + 1) // 2
    if (
        last_half > s.wow_interval_days
        or s.wow_interval_days + s.daily_active_min_days - last_half > s.active_window_days
    ):
        problems.append(
            f"daily_active_min_days {s.daily_active_min_days} can't be split across two {s.wow_interval_days}-day "
            f"intervals inside the {s.active_window_days}-day window (Acme's boundary users need that)"
        )
    if s.history_days > HAZEL_DAYS_LIVE:
        problems.append(f"{s.history_days} days of usage history: Hazel has been live for only {HAZEL_DAYS_LIVE}")
    if s.daily_active_min_days < 2:
        problems.append("daily_active_min_days below 2: Acme's one-day-short user would have no usage at all")
    if (s.as_of - date.min).days < s.history_days + SIGNUP_DAYS_BEFORE_HISTORY + EARLIEST_DAYS_BEFORE:
        problems.append(f"as_of {s.as_of} is too early for the fixture dates")
    if problems:
        raise UnsupportedSettingsError(
            "These v2 settings aren't supported by the Day 3 fixtures (nothing written):\n"
            + "\n".join(f"  - {p}" for p in problems)
        )


def acme_daily_users(s: V2Settings) -> int:
    """Daily users Acme gets: exactly its hot threshold under these settings (80 = 20% of 400)."""
    return hot_threshold(*segment_for(ACME_EMPLOYEES, s)).min_daily


def _all_rules(s: V2Settings):
    return [g.rules for g in s.segments] + [s.invalid_count_rules]


def _lowest_hot_threshold(s: V2Settings) -> int:
    """The smallest hot threshold any account could have: no threshold is below its segment's floor or (for
    an invalid count) the invalid-count cap; a segment's cap is never below its floor."""
    return min(r.floor if r.floor is not None else r.cap for r in _all_rules(s))


def _ae_for(segment: str, pick: int) -> str:
    """One of the AEs who cover ``segment`` (``pick`` chooses which); any AE if none covers it."""
    covering = [o for o, role, seg in OWNERS if role == "sales" and seg == segment] or list(SALES_OWNERS)
    return covering[pick % len(covering)]


def _check_output(path: Path, files: dict = FILES) -> None:
    """Refuse any collision. Only looks at folder entries; never opens or changes an existing file."""
    if path.exists() and not path.is_dir():
        raise OutputCollisionError(f"{path} exists and is not a folder; nothing written.")
    present = [name for name in files if (path / name).exists() or (path / name).is_symlink()]
    if present:
        raise OutputCollisionError(
            f"{path} already has {', '.join(present)}; nothing written. "
            "v2 never replaces existing files: choose a new folder, or move the old one aside yourself."
        )


def _open_new(path: Path):
    return path.open("x", newline="")


def _stopped(path: Path, why: str, created: list[Path]) -> str:
    """Explain a partial write. Nothing is deleted: removing by name could remove someone else's file."""
    if not created:
        return f"{path}: {why}; nothing written."
    names = ", ".join(p.name for p in created)
    return (
        f"{path}: {why}. This run had already created {names} (the last may be incomplete). "
        "No other file was changed and nothing was deleted: remove those files yourself before rerunning."
    )


def _spread_days(n: int, s: V2Settings) -> list[int]:
    """``n`` distinct active days inside the active window, split as evenly as possible across the two
    week-over-week intervals so they don't look like growth. Offsets count back from as_of.
    ``check_supported`` guarantees they fit."""
    last = (n + 1) // 2
    return list(range(last)) + list(range(s.wow_interval_days, s.wow_interval_days + n - last))


def _spread_words(total: int, rows: int) -> list[int]:
    """Whole-number words per row that add up to exactly ``total``."""
    base, extra = divmod(total, rows)
    return [base + (1 if i < extra else 0) for i in range(rows)]


def _band(employees: str, s: V2Settings) -> str:
    return segment_for(employees, s)[0].band or ""


def _fixtures(out: _Out, s: V2Settings) -> None:
    every_day = list(range(out.history_days))
    window = s.active_window_days
    as_of = s.as_of.isoformat()

    # A-0001 Acme: 400 employees (SMB); exactly its hot threshold in daily users (80 = 20% of 400 under the
    # repo's placeholder rule) -> one adoption alert to AE-1. The core 20 contacts come first, so their IDs
    # (C-0001 to C-0020) stay stable; the rest are added after the other fixtures (see the end).
    acme_need = acme_daily_users(s)
    out.account("A-0001", "Acme", ACME_EMPLOYEES, ["acme.example"])
    out.assign("A-0001", "AE-1", "sales", start=280)
    for _ in range(ACME_EVERY_DAY_ENGINEERING):  # 14 users active every day
        out.usage(out.contact("A-0001", "acme.example", "engineering"), every_day, 1500)
    # One is a daily user by the smallest margin; the next misses by one day (active, but not daily).
    out.usage(out.contact("A-0001", "acme.example", "engineering"), _spread_days(s.daily_active_min_days, s), 1500)
    out.usage(out.contact("A-0001", "acme.example", "engineering"), _spread_days(s.daily_active_min_days - 1, s), 1500)
    for _ in range(ACME_OTHER_TEAM_USERS):  # daily users on another team: teams no longer matter for hot
        out.usage(out.contact("A-0001", "acme.example", "sales"), every_day, 800)
    out.expect(
        "acme_adoption",
        "A-0001",
        "known: contacts carry account_id A-0001",
        "sales_owner",
        "AE-1",
        "adoption (exactly one)" if s.adoption_alert else "none (the adoption alert is off in config)",
        f"size_tier={_band(ACME_EMPLOYEES, s)}; last_signal and date not specified by the brief",
        f"{acme_need} distinct daily users: {_acme_basis(acme_need, s)} "
        f"(each active on {s.daily_active_min_days}+ distinct dates in the {window} days to {as_of})",
    )

    # A-0002 Birch: 60 employees; words up exactly 20% week over week from a nonzero baseline -> CRM update, no alert.
    # The Sales owner was reassigned by a person before signature; signature changes no owner; CS supports.
    out.account("A-0002", "Birch", BIRCH_EMPLOYEES, ["birch.example"], signed=43)
    out.assign("A-0002", "AE-3", "sales", start=340, end=76, note="reassigned by a person (placeholder reason)")
    out.assign("A-0002", "AE-2", "sales", start=75)
    out.assign("A-0002", "CSM-1", "cs", start=36, note="supports product value; not the commercial owner")
    birch = [out.contact("A-0002", "birch.example", "operations") for _ in range(BIRCH_USERS)]
    interval = s.wow_interval_days
    last_offsets = list(range(interval))
    prior_offsets = list(range(interval, out.history_days))  # the earlier interval, plus any older history
    last_words = _spread_words(BIRCH_LAST_WORDS, BIRCH_USERS * interval)
    prior_words = _spread_words(BIRCH_PRIOR_WORDS, BIRCH_USERS * interval)
    for i, cid in enumerate(birch):
        out.usage(cid, last_offsets, last_words[i * interval : (i + 1) * interval])
        older = prior_words[i * interval : (i + 1) * interval]
        out.usage(cid, prior_offsets, (older * (len(prior_offsets) // interval + 1))[: len(prior_offsets)])
    growth = (BIRCH_LAST_WORDS - BIRCH_PRIOR_WORDS) / BIRCH_PRIOR_WORDS
    out.expect(
        "birch_wow_signal",
        "A-0002",
        "known: contacts carry account_id A-0002",
        "crm_update_only",
        "",
        "none",
        f"size_tier={_band('60', s)}; last_signal=words dictated up {growth:.0%} week over week; "
        f"last_signal_date={as_of}",
        f"words dictated {BIRCH_PRIOR_WORDS:,} -> {BIRCH_LAST_WORDS:,} over two trailing {interval}-day intervals; "
        "a signal, below every alert threshold",
    )

    # A-0003 Dunlin and A-0004 Elm both list northwind.example as an alias. Their own contacts are known;
    # the inbound northwind.example contacts are not associated with either (blank account_id).
    out.account("A-0003", "Dunlin Holdings", "1200", ["dunlin.example", SHARED_DOMAIN], signed=560)
    out.assign("A-0003", "AE-5", "sales", start=650)  # MM AE (the old AE-4, renumbered 2026-12-31)
    out.assign("A-0003", "CSM-1", "cs", start=530, note="supports product value; not the commercial owner")
    out.account("A-0004", "Elm Partners", "3000", ["elm.example", SHARED_DOMAIN])
    out.assign("A-0004", "AE-8", "sales", start=310)  # Enterprise AE (AE-1 until the AE split, 2026-12-29)
    for account_id, domain, team in (("A-0003", "dunlin.example", "legal"), ("A-0004", "elm.example", "finance")):
        for _ in range(2):
            out.usage(out.contact(account_id, domain, team), every_day, 600)
    for _ in range(3):
        out.usage(out.contact("", SHARED_DOMAIN, "finance"), every_day, 700)
    out.expect(
        "shared_domain",
        SHARED_DOMAIN,
        "uncertain: blank account_id; northwind.example matches A-0003 and A-0004",
        "human_review",
        "",
        "none routed to an owner",
        "none",
        "domain is a clue claimed by two accounts; a person decides the match",
    )

    # A personal-email inbound contact: blank account_id and no account match at all.
    out.usage(out.contact("", "", "", email=PERSONAL_EMAIL), every_day, 900)
    out.expect(
        "personal_domain",
        "gmail.com",
        "uncertain: blank account_id; personal email domain",
        "human_review",
        "",
        "none routed to an owner",
        "none",
        "personal domains never identify a company; a person decides",
    )

    # A-0005 Fir (size missing): takes the configured default segment, no review.
    # A-0006 Gorse (size invalid): no segment is guessed; data review.
    out.account("A-0005", "Fir Studio", "", ["fir.example"])
    out.assign("A-0005", "AE-3", "sales", start=250)
    out.account("A-0006", "Gorse Labs", "-20", ["gorse.example"])
    out.assign("A-0006", "AE-2", "sales", start=250)
    for account_id, domain in (("A-0005", "fir.example"), ("A-0006", "gorse.example")):
        for _ in range(2):
            out.usage(out.contact(account_id, domain, "design"), every_day, 500)
    out.expect(
        "size_missing",
        "A-0005",
        "known: contacts carry account_id A-0005",
        "no_review",
        "",
        "none",
        f"size_tier={s.missing_employee_segment}; size_status stays missing; penetration blank",
        f"employee_count is blank; the configured default segment {s.missing_employee_segment} "
        "(placeholder) applies, with no review",
    )
    out.expect(
        "size_invalid",
        "A-0006",
        "known: contacts carry account_id A-0006",
        "data_review",
        "",
        "none",
        "size_tier left blank; flagged for data review",
        "employee_count -20 is not a valid size; no segment guessed",
    )

    # Acme's remaining daily users, up to exactly its threshold (61 more under the repo config), all on
    # engineering and active every day. Added last so the other fixtures' contact IDs don't move.
    for _ in range(acme_need - ACME_BASE_DAILY):
        out.usage(out.contact("A-0001", "acme.example", "engineering"), every_day, 1500)


def _acme_basis(need: int, s: V2Settings) -> str:
    size, rules = segment_for(ACME_EMPLOYEES, s)
    rule = hot_threshold(size, rules)
    if rule.rule == HOT_SHARE:
        return (
            f"{need / size.employees:.1%} of {size.employees} employees "
            f"({size.band} threshold {float(rule.share * 100):g}%)"
        )
    return f"{need} or more, the {size.band} {'floor' if need == rules.floor else 'cap'}"


def _filler(out: _Out, rng: random.Random, s: V2Settings) -> None:
    """Quiet accounts: at most 6 contacts each and words at most 10% up, so nothing fires."""
    names = [(a, b) for a in FILLER_FIRST for b in FILLER_SECOND]
    rng.shuffle(names)
    interval = s.wow_interval_days
    for i, (first, second) in enumerate(names[:FILLER_ACCOUNTS]):
        account_id = f"A-{1001 + i}"
        domain = f"{first}-{second}".lower() + ".example"
        low, high = rng.choice(FILLER_SIZE_RANGES)
        employees = str(rng.randint(low, high if high is not None else low * 8))
        out.account(account_id, f"{first} {second}", employees, [domain])
        segment = segment_for(employees, s)[0].band or ""
        out.assign(account_id, _ae_for(segment, rng.randrange(FILLER_OWNER_DRAW)), "sales", start=345)
        growth = rng.uniform(0.85, 1 + FILLER_MAX_GROWTH)
        for _ in range(rng.randint(1, FILLER_MAX_CONTACTS)):
            signup = out.history_days + rng.randint(60, 400)
            cid = out.contact(account_id, domain, rng.choice(FILLER_TEAMS), signup=signup)
            weekdays = set(rng.sample(range(interval), rng.randint(1, interval)))  # same pattern every interval
            baseline = rng.randint(200, 2500)
            offsets = [o for o in range(out.history_days) if o % interval in weekdays]
            out.usage(cid, offsets, [int(baseline * growth) if o < interval else baseline for o in offsets])


def _hazel(out: _Out, s: V2Settings) -> None:
    """A-0007 Hazel: a newer MM account, live for 42 days, growing, on AE-6. Never hot, no signal."""
    out.account(HAZEL_ID, "Hazel Systems", HAZEL_EMPLOYEES, ["hazel.example"])
    out.assign(HAZEL_ID, HAZEL_OWNER, "sales", start=HAZEL_DAYS_LIVE)
    for _ in range(HAZEL_USERS):
        cid = out.contact(HAZEL_ID, "hazel.example", "engineering", signup=HAZEL_DAYS_LIVE)
        out.usage(cid, list(range(out.history_days)), 700)


# --- demo accounts (2026-12-30, ``--demo`` only): made up for demo_v2.sh ----------------------------------------
# (id, name, employees, domain, Sales owners, daily users "hot" or active people, 90-day gain). Owners cover the
# account's segment under the repo cutoffs, except Violet (none: round robin) and Xylem (two: a conflict).
DEMO_ACCOUNTS = (
    ("A-2001", "Juniper Labs", "300", "juniper.example", ("AE-2",), "hot", 10),  # SMB
    ("A-2002", "Kestrel Health", "500", "kestrel.example", ("AE-5",), "hot", 12),  # MM
    ("A-2003", "Larch Logistics", "700", "larch.example", ("AE-7",), "hot", 15),  # MM
    ("A-2004", "Maple Finance", "2500", "maple.example", ("AE-9",), "hot", 20),  # Enterprise
    ("A-2005", "Nettle Retail", "4000", "nettle.example", ("AE-9",), "hot", 25),  # Enterprise
    ("A-2006", "Oak Global", "12000", "oak.example", ("AE-11",), "hot", 40),  # Strategic, at the cap
    ("A-2007", "Pine Systems", "20000", "pine.example", ("AE-11",), "hot", 30),  # Strategic, at the cap
    ("A-2008", "Quince Media", "1400", "quince.example", ("AE-6",), 14, 8),  # MM, growing
    ("A-2009", "Rowan Bank", "1800", "rowan.example", ("AE-6",), 20, 12),
    ("A-2010", "Spruce Energy", "2200", "spruce.example", ("AE-6",), 9, 3),
    ("A-2011", "Tamarack Travel", "1300", "tamarack.example", ("AE-6",), 15, 5),
    ("A-2012", "Umber Studio", "600", "umber.example", ("AE-6",), 8, 4),  # MM, under the list's minimum
    ("A-2013", "Violet Dental", "150", "violet.example", (), 5, 2),  # SMB, no Sales owner
    ("A-2014", "Wren Legal", "80", "wren.example", ("AE-3",), 4, 1),  # SMB, a duplicate email
    ("A-2015", "Xylem Labs", "900", "xylem.example", ("AE-5", "AE-7"), 6, 1),  # MM, two Sales owners
)
# Added 2026-12-30, after every row above so no existing ID moves: two more growing MM accounts on AE-6, with
# no alert and no request, so AE-6 keeps five once stated-need alerts leave Hazel and Quince off. Both gain
# fewer people than Rowan (+12), which stays first.
DEMO_LATE_ACCOUNTS = (
    ("A-2016", "Yarrow Foods", "1600", "yarrow.example", ("AE-6",), 11, 7),
    ("A-2017", "Zinnia Software", "1350", "zinnia.example", ("AE-6",), 10, 6),
)
# Added 2026-12-31, after every row above: two SMB accounts, each with exactly its adoption threshold in daily users
# and recently closed lost, so the closed lost pause holds both alerts. Both are owned (no round-robin turn), grow,
# and are at least SMB's size minimum (250), the size limit of a list that is gone. Neither sends an inbound request.
DEMO_PAUSED_ACCOUNTS = (
    ("A-2018", "Aspen Clinics", "300", "aspen.example", ("AE-1",), "hot", 9),  # lost 14 days ago: the default 30
    ("A-2019", "Bayberry Law", "260", "bayberry.example", ("AE-3",), "hot", 7),  # lost 60 days ago: a rep's 90
)
GORSE_ID = "A-0006"
DEMO_GORSE_EMPLOYEES = "120"  # --demo only (2026-12-31): SMB, so the demo has no invalid count; the base data keeps -20
DEMO_PAUSE_WINDOWS = {"A-2019": ("90", "yes")}  # the account owner's pause in days, and a manager's approval
# --demo only (2026-12-31): the department of the requesters behind D01 (Elm) and D02 (Acme), who have IT titles in
# the lookup; their team, and every other cell of their rows, stays as in the base data.
DEMO_DEPARTMENTS = {"user0028@elm.example": "IT", "user0001@acme.example": "IT"}
# Added 2026-12-31, after every row above so no existing row or ID moves: 66 more made-up accounts, which bring the
# demo to 100 (61 SMB, 21 MM, 10 Enterprise, 8 Strategic, with Gorse as SMB: see DEMO_GORSE_EMPLOYEES). 49 SMB, 8 MM,
# 6 Enterprise and 3 Strategic; the split is made up. They have no request, no opportunity and far too few people for
# an adoption alert. New sign-ups are in DEMO_FIRST_USERS, DEMO_DECISION_MAKERS and DEMO_LATE_SIGNUPS; the 90-day
# changes only shape the snapshots. (name, employees, domain, active people, 90-day change, AE)
DEMO_MORE_FIRST_ID = 2020
DEMO_MORE_SMB = (  # 13 for AE-1, 11 for AE-2, 10 for AE-3, 15 for AE-4: each SMB AE then has 15 accounts
    ("Tolvane Architects", "412", "tolvane.example", 17, 6, "AE-1"),
    ("Pemberwick Dental", "128", "pemberwick.example", 5, 0, "AE-2"),
    ("Osterlund Freight", "207", "osterlund.example", 9, 3, "AE-4"),
    ("Quillmark Editorial", "116", "quillmark.example", 11, 0, "AE-1"),
    ("Harrowgate Insurance Brokers", "334", "harrowgate-ib.example", 8, -2, "AE-4"),
    ("Mirefield Veterinary", "143", "mirefield.example", 4, -1, "AE-3"),
    ("Calloway Tidemark", "189", "callowaytidemark.example", 7, 2, "AE-1"),
    ("Fennimore Robotics", "365", "fennimore.example", 21, 8, "AE-2"),
    ("Lowmoor Accounting", "104", "lowmoor.example", 6, 0, "AE-4"),
    ("Sandrel Biologics", "231", "sandrel.example", 13, 4, "AE-4"),
    ("Wickham Orchard Realty", "152", "wickhamorchard.example", 3, 0, "AE-2"),
    ("Dovetree Learning", "287", "dovetree.example", 12, 5, "AE-3"),
    ("Brackwell Tax Advisers", "119", "brackwell.example", 8, -3, "AE-1"),
    ("Novaquay Marine", "246", "novaquay.example", 6, 0, "AE-4"),
    ("Pellworth Staffing", "173", "pellworth.example", 14, 1, "AE-3"),
    ("Ravensholt Interiors", "137", "ravensholt.example", 4, 0, "AE-1"),
    ("Stellmark Payments", "298", "stellmark.example", 16, 0, "AE-2"),
    ("Greyfen Hospitality", "221", "greyfen.example", 5, -2, "AE-4"),
    ("Tarnbrook Translation", "108", "tarnbrook.example", 15, 5, "AE-1"),
    ("Ashcombe Legal Aid", "164", "ashcombe.example", 9, 0, "AE-2"),
    ("Vellacourt Fashion", "192", "vellacourt.example", 7, -1, "AE-3"),
    ("Ironvale Fabrication", "478", "ironvale.example", 10, -4, "AE-4"),
    ("Meadowlark Pediatrics", "134", "meadowlarkpeds.example", 6, 2, "AE-4"),
    ("Cobbleton Games", "112", "cobbleton.example", 18, 0, "AE-3"),
    ("Rushmere Logistics", "239", "rushmere.example", 5, 0, "AE-1"),
    ("Aldenbrook Wealth", "156", "aldenbrook.example", 8, 3, "AE-2"),
    ("Sorrelhurst Clinics", "271", "sorrelhurst.example", 9, 0, "AE-4"),
    ("Kitteridge Print", "123", "kitteridge.example", 3, -1, "AE-1"),
    ("Lumenridge Solar", "214", "lumenridge.example", 12, 0, "AE-2"),
    ("Thackley Engineering", "183", "thackley.example", 7, 1, "AE-3"),
    ("Bellwarren Events", "101", "bellwarren.example", 10, -2, "AE-1"),
    ("Orrinfield Foods", "322", "orrinfield.example", 6, -1, "AE-4"),
    ("Skerrymoor Fisheries", "147", "skerrymoor.example", 4, 0, "AE-3"),
    ("Halvorsen Pike Consulting", "168", "halvorsenpike.example", 19, 7, "AE-4"),
    ("Penhallow Hotels", "243", "penhallow.example", 5, 0, "AE-2"),
    ("Verdanest Landscaping", "131", "verdanest.example", 3, 1, "AE-4"),
    ("Cresswater Analytics", "196", "cresswater.example", 22, 0, "AE-1"),
    ("Dunmarrow Security", "225", "dunmarrow.example", 8, -3, "AE-2"),
    ("Elstead Charter Schools", "391", "elstead.example", 14, 0, "AE-3"),
    ("Fairlock Property", "115", "fairlock.example", 5, 2, "AE-1"),
    ("Glenmorrow Optics", "178", "glenmorrow.example", 6, 0, "AE-4"),
    ("Haverling Recruiting", "149", "haverling.example", 13, -5, "AE-3"),
    ("Inkerby Publishing", "106", "inkerby.example", 9, 0, "AE-1"),
    ("Jesmere Therapeutics", "262", "jesmere.example", 11, -1, "AE-2"),
    ("Kelbourne Audio", "122", "kelbourne.example", 7, 3, "AE-4"),
    ("Larkhollow Farms", "209", "larkhollow.example", 3, 0, "AE-4"),
    ("Marchwood Tiling", "138", "marchwood-tiling.example", 4, 0, "AE-2"),
    ("Netherby Software", "185", "netherby.example", 20, 6, "AE-3"),
    ("Oxenford Couriers", "233", "oxenford.example", 6, -2, "AE-1"),
)
DEMO_MORE_MM = (
    ("Marrowby Health Network", "1480", "marrowby.example", 23, 9, "AE-5"),
    ("Castlereigh Components", "815", "castlereigh.example", 13, 0, "AE-5"),
    ("Silverthorne Utilities", "2130", "silverthorne-utilities.example", 18, 7, "AE-7"),
    ("Hollinscombe Packaging", "690", "hollinscombe.example", 16, 4, "AE-7"),  # growing, under the size minimum
    ("Wyndlestone Credit Union", "1120", "wyndlestone.example", 9, 0, "AE-5"),
    ("Farrowmere Diagnostics", "1730", "farrowmere.example", 21, -2, "AE-7"),
    ("Stanwickle Outdoor", "545", "stanwickle.example", 12, 0, "AE-5"),
    ("Thornavale Hospitals", "2360", "thornavale.example", 27, 0, "AE-7"),
)
DEMO_MORE_ENTERPRISE = (
    ("Calderwick Insurance", "3350", "calderwick.example", 31, 0, "AE-8"),
    ("Brantmoor Grocers", "6820", "brantmoor.example", 24, -3, "AE-9"),
    ("Ellesquay Airlines", "8940", "ellesquay.example", 42, 0, "AE-8"),
    ("Norvendale Energy", "2875", "norvendale.example", 19, 5, "AE-10"),  # growing, under the size minimum
    ("Pallisport Shipping", "5460", "pallisport.example", 28, -1, "AE-10"),
    ("Greywether Telecom", "7615", "greywether.example", 36, 0, "AE-9"),
)
DEMO_MORE_STRATEGIC = (  # no growth: Strategic has no size minimum, so any gain would put them on the list
    ("Aurelstone Bank", "14500", "aurelstone.example", 47, 0, "AE-11"),
    ("Meridock Industries", "38200", "meridock.example", 39, -4, "AE-11"),
    ("Vastermark Pharma", "22750", "vastermark.example", 55, 0, "AE-11"),
)
# (id, name, employees, domain, AE, active people, 90-day change)
DEMO_MORE_ACCOUNTS = tuple(
    (f"A-{DEMO_MORE_FIRST_ID + i}", name, employees, domain, owner, users, change)
    for i, (name, employees, domain, users, change, owner) in enumerate(
        DEMO_MORE_SMB + DEMO_MORE_MM + DEMO_MORE_ENTERPRISE + DEMO_MORE_STRATEGIC
    )
)
DEMO_MORE_SEED = 2020  # their usage pattern is varied by its own fixed draw, whatever --seed is
# Daily users past the exact threshold (2026-12-31, --demo only), so the demo's adoption examples sit a bit above it.
# These contacts are the last ones added, so no existing contact ID moves; the 90-day gains stay as they were. The
# base data keeps Acme exactly on its threshold.
DEMO_EXTRA_DAILY = {
    "A-0001": 2,  # Acme: 82, needs 80
    "A-2001": 4,  # Juniper: 64, needs 60
    "A-2002": 7,  # Kestrel: 107, needs 100 (held)
    "A-2003": 11,  # Larch: 151, needs 140
    "A-2004": 23,  # Maple: 523, needs 500 (held)
    "A-2005": 38,  # Nettle: 838, needs 800
    "A-2006": 46,  # Oak: 1,046, needs 1,000
    "A-2007": 112,  # Pine: 1,112, needs 1,000
    "A-2018": 3,  # Aspen: 63, needs 60 (held)
    "A-2019": 3,  # Bayberry: 55, needs 52 (held)
}
# New sign-ups (2026-12-31, --demo only), on accounts that were quiet until then. The high-fit signals alert on the
# day of a sign-up, so of these only Ellesquay's (today) alerts; the earlier ones would have alerted on their own day.
# First users: everyone on these accounts signed up in the last few days (days before as-of: the first person's).
DEMO_FIRST_USERS = {
    "A-2041": 4,  # Ironvale (SMB, AE-4)
    "A-2071": 5,  # Silverthorne (MM, AE-7)
}
# High-fit contacts: one more contact each, added after every other contact. (account, email, team, title, days ago)
DEMO_DECISION_MAKERS = (
    ("A-2009", "nina.patel@rowan.example", "engineering", "VP of Engineering", 2),  # Rowan (MM, AE-6)
    ("A-2027", "leo.grant@fennimore.example", "operations", "Director of Operations", 3),  # Fennimore (SMB, AE-2)
    ("A-2076", "ruth.adler@thornavale.example", "it", "Head of IT", 1),  # Thornavale (MM, AE-7)
    ("A-2079", "marco.silva@ellesquay.example", "it", "Chief Information Officer", 0),  # Ellesquay (Enterprise, AE-8)
    ("A-1006", "ivy.stone@quarry-studios.example", "procurement", "Procurement Lead", 6),  # Quarry (Strategic, AE-11)
    ("A-2021", "paul.reyes@pemberwick.example", "operations", "Director of Clinics", 2),  # Pemberwick: 128 employees,
    # not a high-fit account, but a high-fit contact
)
# More sign-ups (2026-12-31, later, --demo only), each with a workspace name: (account, email, team, title, days ago,
# workspace). Added after every contact above. "" is the account's main workspace.
DEMO_LATE_SIGNUPS = (
    # Today: a new workspace at a high-fit SMB account alerts; the same at an Enterprise account doesn't.
    ("A-2027", "kai.moreno@fennimore.example", "engineering", "Robotics Engineer", 0, "Field Trials"),  # Fennimore
    ("A-2082", "rosa.lind@greywether.example", "support", "Support Specialist", 0, "Service Desk"),  # Greywether
    # Today, a high-fit contact at Cinder Studios (18 employees): no alert, to protect AE time
    ("A-1001", "dale.whitlock@cinder-studios.example", "operations", "Head of Operations", 0, ""),
    # Adoption spreading past the first workspace: Cobbleton (SMB, 112 employees, AE-3)
    ("A-2043", "tess.arden@cobbleton.example", "design", "Designer", 9, "Art"),
    ("A-2043", "noah.finch@cobbleton.example", "design", "Animator", 6, "Art"),
    ("A-2043", "iris.vale@cobbleton.example", "operations", "Playtest Lead", 4, "Playtesting"),
    ("A-2043", "omid.rahn@cobbleton.example", "marketing", "Community Manager", 2, "Playtesting"),
    # A heavy user who left Cresswater and signed up at Castlereigh (MM, AE-5) with a new work email
    ("A-2070", "lena.ortiz@castlereigh.example", "operations", "Operations Analyst", 3, ""),
)
# Aspen and Bayberry, both held (closed lost recently): people spreading past the first workspace (2026-12-31). Added
# after every other contact, and their workspaces numbered after every other one, so no ID moves. No new workspace has
# 3 active people, so only adoption_spread fires, and nobody signed up today.
DEMO_PAUSED_SIGNUPS = (
    ("A-2018", "nora.quill@aspen.example", "operations", "Clinic Coordinator", 9, "Billing"),
    ("A-2018", "felix.dorn@aspen.example", "operations", "Billing Specialist", 7, "Billing"),
    ("A-2018", "ruth.avery@aspen.example", "support", "Patient Services Specialist", 5, "Front Desk"),
    ("A-2018", "milo.hart@aspen.example", "support", "Scheduling Specialist", 2, "Front Desk"),
    ("A-2019", "june.abbott@bayberry.example", "operations", "Paralegal", 8, "Litigation"),
    ("A-2019", "theo.lang@bayberry.example", "operations", "Legal Assistant", 6, "Litigation"),
    ("A-2019", "vera.moss@bayberry.example", "operations", "Records Clerk", 3, "Records"),
)
DEMO_MOVER = ("A-2056", "lena.ortiz@cresswater.example", "operations", "Operations Analyst")  # the old contact
DEMO_MOVE_TO = "lena.ortiz@castlereigh.example"
DEMO_MOVER_DAYS = list(range(4, 14))  # 10 dates at the old company, the last one the day before the new sign-up
# Brantmoor (Enterprise, AE-9): its people's words this week are cut to these shares in turn, so the workspace dips
DEMO_DIP = ("A-2078", (0.2, 0.9, 0.6, 0.97, 0.7))
# Workspaces (2026-12-31, --demo only). Every contact with an account is in its account's main workspace, except the
# named number of active people here, who are in one more workspace each. (account: ((name, people), ...))
DEMO_MORE_WORKSPACES = {
    "A-0001": (("Sales", 12),),  # Acme: 2 workspaces
    "A-2003": (("Warehouse", 40), ("Dispatch", 18)),  # Larch: 3
    "A-2006": (("Europe", 260), ("Asia Pacific", 145), ("Legal", 22)),  # Oak: 4
    "A-2007": (("Field Engineering", 230),),  # Pine: 2, and an admin's clicks
    "A-2002": (("Clinics", 25),),  # Kestrel: held, an open opportunity
    "A-2004": (("Treasury", 60),),  # Maple: held, an Enterprise customer
    "A-2058": (("Trial", 2),),  # Elstead: one short of 3 active people, so no signal
}
MAIN_WORKSPACE = "Main"
# Clicks (2026-12-31, --demo only): (account, admin or member, feature, days ago). Days ago are from as-of. Each
# requests folder has fixed dates: demo/v2_requests_11 for the demo's 2026-12-31, the older ones for config.yaml's.
DEMO_CLICKS = (
    ("A-2001", "admin", "SCIM", 5),  # Juniper: a signal
    ("A-2001", "admin", "Audit logs", 4),
    ("A-2005", "admin", "MDM", 6),  # Nettle: a signal
    ("A-2005", "admin", "Usage by person", 3),
    ("A-2007", "admin", "SCIM", 0),  # Pine: a signal today, with its two workspaces
    ("A-0007", "admin", "SCIM", 6),  # Hazel: before its request, so only its stated-need alert
    ("A-2074", "member", "SCIM", 4),  # Farrowmere: not an admin, so no signal
    ("A-2077", "admin", "MDM", 14),  # Calderwick: one day outside the 14-day window, so no signal
    ("A-2081", "admin", "Custom dictionary", 2),  # Pallisport: not an Enterprise feature, so no signal
)
DEMO_SNAPSHOT_CHANGE = {
    aid: gain for aid, *_, gain in DEMO_ACCOUNTS + DEMO_LATE_ACCOUNTS + DEMO_PAUSED_ACCOUNTS + DEMO_MORE_ACCOUNTS
}
DEMO_HOT_DAYS = [0, 1, 2, 3, 4, 7, 8, 9, 10, 11]  # 10 distinct dates, 5 in each week: no week-over-week rise
# Named contacts the demo requests come from (signed up, no usage): account, email, team.
DEMO_CONTACTS = (
    ("A-0003", "dana.kim@dunlin.example", "it"),
    ("A-0007", "omar.haddad@hazel.example", "finance"),
    ("A-2002", "priya.shah@kestrel.example", "it"),
    ("A-2006", "li.wei@oak.example", "security"),
    ("A-2013", "sam.rivera@violet.example", "operations"),
    ("A-2004", "ana.costa@maple.example", "procurement"),
    ("A-2001", "ben.okafor@juniper.example", "finance"),
    ("A-2008", "eva.novak@quince.example", "it"),
    ("A-2009", "tom.baker@rowan.example", "engineering"),
    ("A-2010", "mia.chen@spruce.example", "marketing"),
    ("A-2014", "alex.moore@wren.example", "it"),
    ("A-2014", "Alex.Moore@wren.example", "legal"),  # the same address once normalized: a duplicate identity
    ("A-2015", "jo.park@xylem.example", "it"),
)


def _demo(out: _Out, s: V2Settings) -> set[str]:
    """Add the demo accounts; returns the ones built to be hot (their threshold under ``s``)."""
    hot = set()
    for aid, name, employees, domain, owners, users, _gain in DEMO_ACCOUNTS:
        _demo_account(out, s, hot, aid, name, employees, domain, owners, users)
    for aid, email, team in DEMO_CONTACTS:
        out.contact(aid, "", team, signup=60, email=email)
    for aid, name, employees, domain, owners, users, _gain in DEMO_LATE_ACCOUNTS + DEMO_PAUSED_ACCOUNTS:
        _demo_account(out, s, hot, aid, name, employees, domain, owners, users)
    return hot


def _demo_more_accounts(out: _Out, s: V2Settings) -> None:
    """The 66 quiet accounts (DEMO_MORE_ACCOUNTS). Each person uses the product on the same one to four weekdays
    every week, with their own volume, so nobody is a daily user and no account shows a week-over-week rise. An
    account's newest people signed up as its snapshots grew."""
    rng = random.Random(DEMO_MORE_SEED)
    interval = s.wow_interval_days
    for aid, name, employees, domain, owner, users, change in DEMO_MORE_ACCOUNTS:
        out.account(aid, name, employees, [domain])
        out.assign(aid, owner, "sales", start=rng.randint(100, 330))
        level = rng.uniform(0.85, 1 + FILLER_MAX_GROWTH)
        joined = max(change, 0)  # this many joined in the last 90 days, evenly spread
        for i in range(users):
            k = i - (users - joined) + 1  # 1, 2, ... for the people who joined in that time
            days_ago = SNAPSHOT_HISTORY_DAYS * (joined - k) // joined if k > 0 else rng.randint(95, 420)
            signup = out.history_days + max(days_ago - out.history_days, 0)
            cid = out.contact(aid, domain, rng.choice(FILLER_TEAMS), signup=signup)
            weekdays = set(rng.sample(range(interval), rng.randint(1, 4)))
            offsets = [o for o in range(out.history_days) if o % interval in weekdays]
            words = rng.randint(150, 2200)
            out.usage(cid, offsets, [int(words * level) if o < interval else words for o in offsets])


def _demo_extra_daily(out: _Out) -> None:
    """DEMO_EXTRA_DAILY's daily users, on each account's primary domain."""
    domains = {aid: domain for aid, domain, kind in out.rows["account_domains.csv"] if kind == "primary"}
    for aid, extra in DEMO_EXTRA_DAILY.items():
        for _ in range(extra):
            out.usage(out.contact(aid, domains[aid], "engineering", signup=120), DEMO_HOT_DAYS, 400)


def _demo_new_signups(out: _Out) -> None:
    """DEMO_FIRST_USERS: the account's own contacts keep their IDs, but sign up one after another from that day, with
    usage from then on only. DEMO_DECISION_MAKERS: one new contact each, used once a day since signing up."""
    signup_column = CONTACTS_COLUMNS.index("signup_date")
    title_column = CONTACTS_COLUMNS.index("title")
    moved = set()
    for aid, first in DEMO_FIRST_USERS.items():
        rows = [row for row in out.rows["contacts.csv"] if row[1] == aid]
        for i, row in enumerate(rows):
            days_ago = first - i * (first + 1) // len(rows)  # from the first person's day up to as-of
            row[signup_column] = out.day(days_ago)
            moved.add(row[0])
    out.rows["usage.csv"] = [row for row in out.rows["usage.csv"] if row[0] not in moved]
    signup = {row[0]: (out.as_of - date.fromisoformat(row[signup_column])).days for row in out.rows["contacts.csv"]}
    for n, cid in enumerate(sorted(moved)):
        out.usage(cid, list(range(signup[cid] + 1)), 210 + 13 * n)
    for n, (aid, email, team, title, days_ago) in enumerate(DEMO_DECISION_MAKERS):
        cid = out.contact(aid, "", team, signup=days_ago, email=email)
        out.rows["contacts.csv"][-1][title_column] = title
        out.usage(cid, list(range(days_ago)), 25 + n)  # few words: no week-over-week rise


def _demo_late_signups(out: _Out, s: V2Settings) -> tuple[dict[str, str], dict[str, str]]:
    """DEMO_LATE_SIGNUPS, the mover's old contact, DEMO_PAUSED_SIGNUPS and the usage dip. Returns contact_id -> its
    named workspace, twice: the late sign-ups, and the paused accounts', whose workspaces are numbered last."""
    title = CONTACTS_COLUMNS.index("title")
    aid, shares = DEMO_DIP
    mine = [row[0] for row in out.rows["contacts.csv"] if row[1] == aid]
    kept = {cid: shares[i % len(shares)] for i, cid in enumerate(mine)}
    week = out.day(s.wow_interval_days - 1)
    for row in out.rows["usage.csv"]:
        if row[0] in kept and row[1] >= week:
            row[2] = int(row[2] * kept[row[0]])
    spaces: dict[str, str] = {}
    ids: dict[str, str] = {}
    for n, (aid, email, team, role, days_ago, workspace) in enumerate(DEMO_LATE_SIGNUPS):
        cid = ids[email] = out.contact(aid, "", team, signup=days_ago, email=email)
        out.rows["contacts.csv"][-1][title] = role
        out.usage(cid, list(range(days_ago)), 30 + n)  # few words: no week-over-week rise
        if workspace:
            spaces[cid] = workspace
    aid, email, team, role = DEMO_MOVER
    old = out.contact(aid, "", team, signup=200, email=email)
    out.rows["contacts.csv"][-1][title] = role
    out.usage(old, DEMO_MOVER_DAYS, 60)
    out.rows["person_moves.csv"].append([old, ids[DEMO_MOVE_TO]])
    last: dict[str, str] = {}
    for n, (aid, email, team, role, days_ago, workspace) in enumerate(DEMO_PAUSED_SIGNUPS):
        cid = out.contact(aid, "", team, signup=days_ago, email=email)
        out.rows["contacts.csv"][-1][title] = role
        out.usage(cid, list(range(days_ago)), 30 + n)
        last[cid] = workspace
    return spaces, last


def _demo_signals(out: _Out, s: V2Settings, named: dict[str, str], last: dict[str, str]) -> None:
    """The workspaces, their admins and the click events. A workspace's admin is its first contact. ``named`` and
    ``last``: contacts in a workspace of their own choice (``_demo_late_signups``); ``last`` is numbered after every
    other workspace."""
    window_start = out.day(s.active_window_days - 1)
    active = {cid for cid, day, _ in out.rows["usage.csv"] if day >= window_start}
    members: dict[str, list[str]] = defaultdict(list)
    for cid, aid, *_ in out.rows["contacts.csv"]:
        if aid:  # an unassociated contact is in no known account's workspace
            members[aid].append(cid)
    admins, plain = {}, {}
    placed: dict[str, tuple[str, str]] = {}
    number = 0

    def place(name: str, cids: list[str]) -> None:
        nonlocal number
        if not cids:
            return
        number += 1
        wid = f"W-{number:04d}"
        placed.update({cid: (wid, name) for cid in cids})
        out.rows["workspace_admins.csv"].append([wid, cids[0]])

    for aid, *_ in out.rows["accounts.csv"]:
        late: dict[str, list[str]] = {}
        for cid in members[aid]:
            if cid in named:
                late.setdefault(named[cid], []).append(cid)
        left = [cid for cid in members[aid] if cid not in named and cid not in last]
        spaces = [(MAIN_WORKSPACE, left)]
        for name, people in DEMO_MORE_WORKSPACES.get(aid, ()):
            chosen = [cid for cid in left if cid in active][-people:]
            left[:] = [cid for cid in left if cid not in set(chosen)]
            spaces.append((name, chosen))
        spaces += late.items()
        for name, cids in spaces:
            place(name, cids)
        admins[aid], plain[aid] = left[0], left[-1]
    at_the_end: dict[tuple[str, str], list[str]] = defaultdict(list)
    for cid, aid, *_ in out.rows["contacts.csv"]:
        if cid in last:
            at_the_end[aid, last[cid]].append(cid)
    for (_, name), cids in at_the_end.items():
        place(name, cids)
    for cid, aid, *_ in out.rows["contacts.csv"]:
        if aid:
            wid, name = placed[cid]
            out.rows["workspaces.csv"].append([cid, aid, wid, name])
    for aid, who, feature, days_ago in DEMO_CLICKS:
        cid = admins[aid] if who == "admin" else plain[aid]
        out.rows["click_events.csv"].append([cid, out.day(days_ago), feature])


# Mock opportunities for the demo (2026-12-30, the user's list), synthetic. Fixed dates, or a number of days before
# as-of for the two paused accounts (2026-12-31), so they stay paused on any as-of. An Open close_date is the expected
# close. Dunlin's Closed Won is on its existing signed_date; Maple's signed_date is set to its Closed Won.
DEMO_OPPORTUNITIES = (
    ("A-2002", "Open", "2027-01-29", ""),  # Kestrel: an existing sales conversation
    ("A-0003", "Closed Won", "signed_date", ""),  # Dunlin: an Enterprise customer
    ("A-2004", "Closed Won", "2026-03-16", ""),  # Maple: an Enterprise customer; D09 and T06 are the expansion example
    ("A-0004", "Closed Lost", "2026-08-14", "Budget"),  # Elm: still sold to
    ("A-2006", "Closed Lost", "2025-11-03", "Timing"),  # Oak: two, so the latest is picked
    ("A-2006", "Closed Lost", "2026-06-22", "Chose a competitor"),
    ("A-2018", "Closed Lost", 14, "Budget"),  # Aspen: 14 days before as-of, paused (default 30 days)
    ("A-2019", "Closed Lost", 60, "Timing"),  # Bayberry: 60 days before, paused (its owner's approved 90 days)
)
MAPLE_ID, BIRCH_ID, CSM_ID = "A-2004", "A-0002", "CSM-1"  # CSM-1: the made-up CSM
# Plans by email domain (display only). A Closed Won account's primary domain is all Enterprise; no other domain
# has any. A mixed domain has its plan on every fourth contact (the first included) and Free on the rest.
DEMO_DOMAIN_PLANS = {
    "birch.example": ("Growth Full",),
    "elm.example": ("Pro", "Free"),
    "violet.example": ("Growth Limited", "Free"),
}
PLAN_KINDS = (("Growth Full",), ("Growth Limited", "Free"), ("Pro", "Free"))  # the other domains, in turn
ENTERPRISE_PLAN = "Enterprise"


def _demo_opportunities(out: _Out, s: V2Settings) -> None:
    """The mock opportunities, plus the two mock CRM changes they need: Maple gets a signed_date on its Closed
    Won and CSM-1 as its CSM from that day; Birch (a base row, changed in --demo only)
    loses its signed_date and its CSM-1 assignment, so it is a self-serve Growth account with no opportunity."""
    crm = {row[0]: row for row in out.rows["mock_salesforce_accounts.csv"]}
    for aid, outcome, close, reason in DEMO_OPPORTUNITIES:
        if isinstance(close, int):
            close = out.day(close)
        close = crm[aid][4] if close == "signed_date" else close
        if outcome != "Open" and date.fromisoformat(close) > s.as_of:
            raise UnsupportedSettingsError(f"the demo's {outcome} for {aid} on {close} is after as-of {s.as_of}.")
        if reason and reason not in s.loss_reasons:
            raise UnsupportedSettingsError(f"the demo's loss reason {reason!r} is not in v2.loss_reasons.")
        out.rows["mock_salesforce_opportunities.csv"].append([aid, outcome, close, reason])
    won = next(c for a, o, c, _ in DEMO_OPPORTUNITIES if a == MAPLE_ID and o == "Closed Won")
    crm[MAPLE_ID][4] = won
    out.assign(MAPLE_ID, CSM_ID, "cs", start=(s.as_of - date.fromisoformat(won)).days, note="CSM")
    crm[BIRCH_ID][4] = ""
    out.rows["owner_assignments.csv"] = [
        row for row in out.rows["owner_assignments.csv"] if not (row[0] == BIRCH_ID and row[1] == CSM_ID)
    ]


def _demo_departments(out: _Out) -> None:
    """Set DEMO_DEPARTMENTS on those contacts' rows (--demo only); nothing else in the row changes."""
    column = CONTACTS_COLUMNS.index("department")
    found = set()
    for row in out.rows["contacts.csv"]:
        if row[2] in DEMO_DEPARTMENTS:
            row[column] = DEMO_DEPARTMENTS[row[2]]
            found.add(row[2])
    if found != set(DEMO_DEPARTMENTS):
        raise AssertionError(f"demo department contacts missing: {sorted(set(DEMO_DEPARTMENTS) - found)}")


def _demo_gorse(out: _Out) -> None:
    """Give Gorse a valid count (--demo only). Its size_invalid expectation is about the base data's -20, so the
    demo's ``_expected.csv`` leaves that row out rather than state something false."""
    next(row for row in out.rows["accounts.csv"] if row[0] == GORSE_ID)[2] = DEMO_GORSE_EMPLOYEES
    out.rows["_expected.csv"] = [row for row in out.rows["_expected.csv"] if row[0] != "size_invalid"]


def _demo_plans(out: _Out, s: V2Settings) -> None:
    """One plan per contact, set by its email domain (see DEMO_DOMAIN_PLANS)."""
    domains = {row[0]: row[1] for row in out.rows["account_domains.csv"] if row[2] == "primary"}
    enterprise = {domains[a] for a, o, *_ in DEMO_OPPORTUNITIES if o == "Closed Won"}
    by_domain: dict[str, list[str]] = defaultdict(list)
    for cid, _aid, email, *_ in out.rows["contacts.csv"]:
        by_domain[email.lower().rpartition("@")[2]].append(cid)
    late = [
        domain for _, _, _, domain, *_ in DEMO_PAUSED_ACCOUNTS + DEMO_MORE_ACCOUNTS
    ]  # last, so no earlier domain's plan moves
    rest = sorted(d for d in by_domain if d not in enterprise and d not in DEMO_DOMAIN_PLANS and d not in late)
    rest += late
    kinds = {d: (ENTERPRISE_PLAN,) for d in enterprise} | dict(DEMO_DOMAIN_PLANS)
    kinds |= {d: PLAN_KINDS[i % len(PLAN_KINDS)] for i, d in enumerate(rest)}
    unknown = sorted({p for kind in kinds.values() for p in kind} - set(s.plan_names))
    if unknown:
        raise UnsupportedSettingsError(f"the demo's plans {unknown} are not in v2.plan_names.")
    plan = {}
    for domain, cids in by_domain.items():
        paid, *free = kinds[domain]
        for i, cid in enumerate(cids):
            plan[cid] = paid if i % 4 == 0 or not free else free[0]
    out.rows["contact_plans.csv"] = [[cid, plan[cid]] for cid, *_ in out.rows["contacts.csv"]]


def _demo_account(out: _Out, s: V2Settings, hot: set[str], aid, name, employees, domain, owners, users) -> None:
    """One demo account: its owners, and either its adoption threshold in daily users ("hot", added
    to ``hot``) or ``users`` people active on two dates, one in each week (not daily, no rise)."""
    out.account(aid, name, employees, [domain])
    for owner in owners:
        out.assign(aid, owner, "sales", start=120)
    if users == "hot":
        hot.add(aid)
        for _ in range(hot_threshold(*segment_for(employees, s)).min_daily):
            out.usage(out.contact(aid, domain, "engineering", signup=120), DEMO_HOT_DAYS, 400)
    else:
        for _ in range(users):
            out.usage(out.contact(aid, domain, "operations", signup=120), [1, 8], 300)


def _snapshots(out: _Out, s: V2Settings, demo_new: set[str] | frozenset[str] = frozenset()) -> None:
    """Weekly active people per account, oldest first, ending on as_of with the evaluator's active contacts
    (known contacts active at least once in the window). Older values move in a straight line, rounded down,
    from ``now - change`` to now; a gain is never more than ``now``, so no value is below zero."""
    window_start = (s.as_of - timedelta(days=s.active_window_days - 1)).isoformat()
    account_of = {cid: aid for cid, aid, *_ in out.rows["contacts.csv"]}
    active: dict[str, set[str]] = defaultdict(set)
    for cid, day, _ in out.rows["usage.csv"]:
        if account_of[cid] and window_start <= day <= s.as_of.isoformat():
            active[account_of[cid]].add(cid)
    for account_id, *_ in out.rows["accounts.csv"]:
        now = len(active[account_id])
        change = SNAPSHOT_CHANGE.get(account_id, DEMO_SNAPSHOT_CHANGE.get(account_id))
        if change is None:  # filler: A-1001 up
            change = FILLER_SNAPSHOT_CHANGE[(int(account_id[2:]) - 1001) % len(FILLER_SNAPSHOT_CHANGE)]
        change = min(change, now)
        span = HAZEL_DAYS_LIVE if account_id == HAZEL_ID else SNAPSHOT_HISTORY_DAYS
        brand_new = account_id in demo_new  # nobody was there before this week
        for offset in [*range(span, 0, -SNAPSHOT_EVERY_DAYS), 0]:
            value = now - change + change * (span - offset) // span
            if brand_new and offset:
                value = 0
            out.rows["account_snapshots.csv"].append([account_id, out.day(offset), value])


def _verify_expectations(
    out: _Out, s: V2Settings, expected_hot: set[str] = frozenset({"A-0001"}), acme_extra: int = 0
) -> None:
    """Measure the rows just built and confirm the expectations: only Acme is hot, with exactly its
    threshold in daily users (plus ``acme_extra``, --demo only), and only Birch shows the week-over-week
    signal. A safety net under ``check_supported``, not the Day 4 engine: it reads the fixture's own rows, not
    the written files."""
    group_of = {}
    for cid, account_id, email, team, *_ in out.rows["contacts.csv"]:
        group_of[cid] = (account_id or "inbound:" + email.rpartition("@")[2], team)
    window_start = s.as_of - timedelta(days=s.active_window_days - 1)
    last_start = s.as_of - timedelta(days=s.wow_interval_days - 1)
    prior_start = s.as_of - timedelta(days=2 * s.wow_interval_days - 1)
    days: dict[str, set[date]] = defaultdict(set)
    last: Counter[str] = Counter()
    prior: Counter[str] = Counter()
    for cid, day_text, words in out.rows["usage.csv"]:
        day, group = date.fromisoformat(day_text), group_of[cid][0]
        if window_start <= day <= s.as_of:
            days[cid].add(day)
        if last_start <= day <= s.as_of:
            last[group] += words
        elif prior_start <= day < last_start:
            prior[group] += words
    daily: dict[str, Counter[str]] = defaultdict(Counter)
    for cid, active in days.items():
        if len(active) >= s.daily_active_min_days:
            group, team = group_of[cid]
            daily[group][team] += 1

    problems = []
    employees = {account_id: count for account_id, _, count in out.rows["accounts.csv"]}
    for group in sorted({g for g, _ in group_of.values()}):
        if group in employees:
            size, rules = segment_for(employees[group], s)
            hot = hot_threshold(size, rules).met(sum(daily[group].values()))
            bar = rules.min_wow_growth
        else:
            hot = False  # unassociated contacts belong to no account, so they're never hot
            bar = min(r.min_wow_growth for r in _all_rules(s))  # nor a signal, under any segment's rule
        signal = prior[group] > 0 and (last[group] - prior[group]) / prior[group] >= bar
        if hot != (group in expected_hot) or signal != (group == "A-0002"):
            problems.append(f"{group}: hot {hot}, signal {signal}")
    acme = sum(daily["A-0001"].values())
    if acme != acme_daily_users(s) + acme_extra:
        problems.append(f"A-0001: {acme} daily users, not its threshold of {acme_daily_users(s)} plus {acme_extra}")
    if problems:
        raise UnsupportedSettingsError(
            "The generated fixtures don't match their expected outcomes under these settings (nothing written):\n"
            + "\n".join(f"  - {p}" for p in problems)
        )
