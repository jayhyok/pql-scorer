"""Product signals v2 evaluator (Day 4): synthetic v2 data in, local mock outputs out.

Nothing here talks to a CRM, an enrichment service or email. The "CRM" output is a new local CSV;
the input files are never modified, and no existing output is replaced.

**Rules (prototype assumptions from the ``v2`` block of config.yaml, not verified Wispr policy):**

* **Known contacts only.** A contact counts toward an account only through its ``account_id``.
  Domains never link a contact to an account here. Unassociated contacts (blank ``account_id``)
  are left out of every account metric and listed for inbound human review; resolving them is Day 5.
* **Segment rules (2026-12-29).** Every rule below comes from the account's segment in ``v2.segments``,
  looked up with ``settings.segment_for`` (the same lookup the inbound matcher uses); no segment name is
  written here. A missing count takes the default segment and all its rules; an invalid count has no
  segment and gets ``v2.invalid_count_rules``.
* **High-intent signals, the secondary alert (``meaningful_signal`` in the files; 2026-12-31, placeholders).** See
  ``signals.py``: an admin clicked an Enterprise feature and nobody has asked for Sales since, several active
  workspaces, sign-ups past the first workspace, a heavy user or admin who moved here, or a usage dip. One alert per
  account names every signal with its evidence and dates, and
  goes to the account's AE. Everything that holds an adoption alert holds it (an open opportunity, a Closed Won, the
  closed lost pause, owner and identity problems), and so does any invalid size. ``signals.csv`` has one row per
  signal, sent or held. It needs the optional workspace, admin and click files, and the requests for ``admin_clicks``.
* **Adoption ("hot" in the code; placeholder rule from 2026-12-28; off by default since 2026-12-31).** It runs only
  with ``v2.adoption_alert: true``. Off, daily users are still counted as context, and the adoption columns of
  ``account_metrics.csv`` say "off". On, count the account's distinct known
  contacts each active on at least ``daily_active_min_days`` (10) distinct dates in the inclusive ``active_window_days``
  (14) days ending on as-of, across every team (a blank team counts). The account is hot when that count
  is at least its segment's ``adoption.share`` of the employee count (20% in every segment in config),
  rounded up, but never less than the segment's ``adoption.floor`` (50, to cut noise) and never more than
  its ``adoption.cap`` (1,000: that many daily users is hot at any size). A missing count takes the
  default segment's floor, since no share can be worked out. The invalid-count cap is the only rule for
  an invalid count, and that alert is routed, not held for the size (decided 2026-12-28); the size still
  goes to review, and owner or identity problems still hold it. See ``settings.hot_threshold``. The rule
  replaced "15+ daily users on one team". At most one adoption alert per account (alert value
  ``adoption``; it was ``hot`` until 2026-12-29), sent to its one current Sales owner; ``alerts.csv`` and
  the reason name the segment. Output text says "adoption" everywhere (review codes ``adoption_alert_held``
  and ``possible_adoption_held``, metrics ``adoption_rule``, ``adoption_threshold`` and ``adoption``, and
  the mock CRM last signal); internal code names still say "hot".
* **Snapshots (2026-12-29).** ``account_snapshots.csv`` holds weekly active people per account, for a
  growth rule that is gone. The loader checks it; an as-of snapshot must equal the account's active
  contacts. The evaluator itself never reads it: growth makes no alert.
* **Signal (no alert).** Words in the trailing ``wow_interval_days`` (7) days up at least the segment's
  ``growth.min_wow_growth`` (20%) on the 7 days before. A zero earlier interval means "no baseline",
  never growth. A signal parks size tier, last signal and date in the mock CRM output.
* **Closed lost pause (2026-12-31, a placeholder).** An account that can be sold to whose latest Closed Lost is 0
  to its segment's ``closed_lost_pause_days`` (30) days before as-of, or within the account owner's own window (the
  mock CRM's optional ``closed_lost_pause_days``; 0 means no pause) once a manager approved it
  (``closed_lost_pause_approved``), has its adoption alert held ("closed lost recently: date,
  reason"). See ``closed_lost_pause``.
* **Owner from another segment (2026-12-29).** Each Sales owner in ``owners.csv`` covers one segment. When
  the account's one current Sales owner covers a different segment (including a label the config no longer
  has), the account gets an ``owner_segment_mismatch`` review item for RevOps. It holds nothing: alerts
  still go to the current owner, and no account is ever reassigned automatically. An invalid count has no
  segment to compare.
* **"Daily" is a proxy.** A qualifying contact is active on 10+ *distinct dates* in 14 days. That is not
  a literal same-day daily-active count, and outputs say "distinct dates", not "daily".
* **Hot and signal together.** Still one alert: the reason adds the rise, and the mock CRM's last
  signal records the hot count and threshold (prototype choice).
* **Review instead of guessing.** No current Sales owner, more than one, or an invalid employee
  count sends the account to review; any adoption alert is held there, not routed. With an invalid size,
  an existing mock CRM tier is kept, not cleared or recomputed.
* **Missing employee count (placeholder default).** A blank count takes the configured default
  segment (``v2.missing_employee_segment``, SMB in the repo config). It is not a review reason on its
  own and holds no alert. ``size_status`` stays ``missing``, ``employees`` and penetration stay blank,
  and the default fills the mock CRM tier only when that tier is blank; an existing tier is kept.
* **One person, one contact.** Two or more contact IDs with the same normalized email (trimmed,
  lowercased) may be one person counted twice. Each such email goes to identity review, and every
  account involved is held: no alert is routed and no CRM signal is parked. Every metric that depends
  on counting people or their usage is written as ``untrusted`` (never a number, yes/no or blank), and
  a held review item quotes no counts, because those counts may be inflated.
* **Ownership is dated.** The Sales owner on as-of comes from ``owner_assignments.csv``. Contract
  signature is never an owner change; a dated reassignment row is.
* **Penetration is a metric only:** distinct known contacts active at least once in the window,
  divided by a positive employee count. A missing or invalid size gives unknown penetration, not 0
  (a missing count's default segment is not an employee number).
  v1's 10%-of-employees rule and v1's other alert types are deferred, not applied.

**Input checks.** The loader rejects, naming the file and line: wrong headers, ragged rows,
duplicate IDs, broken foreign keys, malformed dates or word counts, usage after as-of, usage before
the contact's signup, signups after as-of, duplicate contact-date usage rows, and mock CRM
``last_signal_date`` or ``signed_date`` after as-of (a record can't describe the future). Owner
assignments that start after as-of are valid: they are scheduled and simply don't apply yet.
Rejecting is deliberate: a duplicate or future row could otherwise inflate a metric.

**Coverage assumption (important).** ``usage.csv`` carries no coverage metadata, so this evaluator
*assumes complete coverage*: a missing contact-date row means that contact did nothing that day. That
holds for the synthetic generator, which writes every active day. It is **not** safe for real exports
that may be partial (missed days, sampled users, late-arriving rows): there, absence can't prove zero
activity, so counts and growth could be understated and a zero baseline could be an export gap.

**Output.** Five CSVs in a new folder that this run creates (it must not exist yet) outside the input
folder and its subfolders. Files are created exclusively. The five files are written one at a time,
not as one atomic unit: if a write fails partway, the error names every file already created
(the last may be incomplete) and nothing is deleted.
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path

from pql_scorer.v2 import generate as gen
from pql_scorer.v2 import signals as sig
from pql_scorer.v2.settings import (
    HOT_ANY_SIZE,
    HOT_COUNT_ONLY,
    HOT_FLOOR,
    HOT_SHARE,
    SIZE_INVALID,
    SIZE_MISSING,
    SIZE_OK,
    HotThreshold,
    SizeCheck,
    V2Settings,
    hot_threshold,
    segment_for,
)

INPUT_FILES = {name: columns for name, columns in gen.FILES.items() if name != "_expected.csv"}  # never read
# Other headers that still load (2026-12-31): contacts.csv from before the department column, and the mock CRM with
# an account owner's closed-lost pause window and a manager's approval of it. A column a file doesn't have reads as
# blank.
PAUSE_COLUMN = "closed_lost_pause_days"
PAUSE_APPROVED_COLUMN = "closed_lost_pause_approved"  # yes, or blank: the window is ignored and goes to review
ALSO_ACCEPTED = {
    "contacts.csv": [[c for c in gen.CONTACTS_COLUMNS if c != "department"]],
    "mock_salesforce_accounts.csv": [
        [*gen.CRM_COLUMNS, PAUSE_COLUMN],
        [*gen.CRM_COLUMNS, PAUSE_COLUMN, PAUSE_APPROVED_COLUMN],
    ],
}
UNTRUSTED = "untrusted"  # a metric that may be inflated by duplicate identities: not a confirmed value
IDENTITY_DEPENDENT = (  # metrics columns that depend on counting distinct people or their usage
    "known_contacts",
    "active_contacts_window",
    "daily_contacts_window",
    "penetration",
    "top_team",
    "top_team_qualifying_contacts",
    "prior_words",
    "last_words",
    "wow_growth",
    "adoption",
    "signal",
)

# Optional inputs (2026-12-30, written by generate-v2-data --demo only). Without them nothing changes.
OPPORTUNITIES_FILE = "mock_salesforce_opportunities.csv"
OPPORTUNITY_COLUMNS = ["account_id", "outcome", "close_date", "loss_reason"]
OUTCOMES = ("Open", "Closed Won", "Closed Lost")
PLANS_FILE = "contact_plans.csv"
PLAN_COLUMNS = ["contact_id", "plan"]
# Optional inputs for the high-intent signals (2026-12-31, --demo only). A signal whose files are missing does
# not run. One workspace per contact, because usage.csv doesn't say which workspace it was in.
WORKSPACES_FILE = "workspaces.csv"
WORKSPACE_COLUMNS = ["contact_id", "account_id", "workspace_id", "workspace_name"]
ADMINS_FILE = "workspace_admins.csv"
ADMIN_COLUMNS = ["workspace_id", "contact_id"]
CLICKS_FILE = "click_events.csv"
CLICK_COLUMNS = ["contact_id", "date", "feature"]
MOVES_FILE = "person_moves.csv"  # the same person's contact at an old and at a new company
MOVE_COLUMNS = ["old_contact_id", "new_contact_id"]
# Account status from the opportunities, in this order (2026-12-30, the user's rule; assumptions): any Open
# opportunity is an existing sales conversation; otherwise any Closed Won is an Enterprise customer, handed to a
# CSM (no churn data); otherwise the account can be sold to and every rule works as before.
OPEN_OPPORTUNITY = "open_opportunity"
ENTERPRISE_CUSTOMER = "enterprise_customer"
SELLABLE = "sellable"
STATUS_LABEL = {OPEN_OPPORTUNITY: "open opportunity", ENTERPRISE_CUSTOMER: "Enterprise customer"}
CLOSED_LOST_RECENTLY = "closed_lost_recently"  # 2026-12-31: the closed lost pause (a reason for no high-fit alert)

ADOPTION = "adoption"  # alert values
MEANINGFUL_SIGNAL = "meaningful_signal"
OFF = "off"  # the adoption columns in account_metrics.csv while the adoption alert is off

ALERTS_COLUMNS = ["account_id", "account_name", "alert", "owner_id", "segment", "reason", "as_of"]
REVIEW_COLUMNS = ["queue", "subject", "reason_code", "detail"]
CRM_OUT_COLUMNS = ["account_id", "size_tier", "last_signal", "last_signal_date", "signed_date", "changed"]
METRICS_COLUMNS = [
    "account_id",
    "account_name",
    "size_status",
    "size_tier",
    "employees",
    "sales_owner",
    "owner_status",
    "known_contacts",
    "active_contacts_window",
    "daily_contacts_window",
    "penetration",
    "top_team",
    "top_team_qualifying_contacts",
    "prior_words",
    "last_words",
    "wow_growth",
    "adoption_rule",
    "adoption_threshold",
    "adoption",
    "signal",
    "identity_status",
]
SIGNALS_COLUMNS = [  # signals.csv (2026-12-31): one row per account and signal found
    "account_id",
    "account_name",
    "segment",
    "owner_id",
    "signal",
    "first_date",
    "last_date",
    "evidence",
    "alert",
    "held_because",
]
OUTPUT_FILES = {
    "alerts.csv": ALERTS_COLUMNS,
    "review_queue.csv": REVIEW_COLUMNS,
    "mock_crm_updates.csv": CRM_OUT_COLUMNS,
    "account_metrics.csv": METRICS_COLUMNS,
    "signals.csv": SIGNALS_COLUMNS,
}


class V2DataError(ValueError):
    """A v2 input file is missing, malformed or inconsistent."""


# --- loading ------------------------------------------------------------------------------------


@dataclass
class V2Data:
    accounts: dict[str, dict]  # account_id -> {account_name, employee_count}
    contacts: dict[str, dict]  # contact_id -> {account_id, email, team, department, title, signup}
    usage: list[tuple[str, date, int]]  # (contact_id, date, words), one row per contact per date
    owners: dict[str, str]  # owner_id -> role
    owner_segments: dict[str, str]  # owner_id -> the one segment a Sales owner covers ("" for CS)
    assignments: list[dict]  # {account_id, owner_id, role, start, end}
    crm: dict[str, dict]  # account_id -> {size_tier, last_signal, last_signal_date, signed_date}
    domains: dict[str, list[str]] = field(default_factory=dict)  # normalized domain -> account_ids claiming it
    snapshots: dict[str, list[tuple[date, int]]] = field(default_factory=dict)  # account_id -> weekly, oldest first
    opportunities: dict[str, list[dict]] = field(default_factory=dict)  # account_id -> {outcome, close, loss_reason}
    plans: dict[str, str] | None = None  # contact_id -> plan; None: no plans file (display only)
    pause_windows: dict[str, int] = field(default_factory=dict)  # account_id -> its owner's approved pause, in days
    unapproved_windows: dict[str, int] = field(default_factory=dict)  # the same with no manager approval: ignored
    # The high-intent signal files (2026-12-31); None: that file isn't in the data.
    workspaces: dict[str, dict] | None = None  # workspace_id -> {name, account_id, contacts}
    admins: set[str] | None = None  # contact_ids who are admin of their workspace
    clicks: list[tuple[str, date, str]] | None = None  # (contact_id, date, feature)
    moves: list[tuple[str, str]] | None = None  # (old contact_id, new contact_id)


def account_status(data: V2Data, account_id: str) -> tuple[str, dict | None]:
    """(status, the opportunity behind it): Open first (the soonest expected close), then Closed Won (the
    latest), else SELLABLE with None. With no opportunities file every account is SELLABLE."""
    opps = data.opportunities.get(account_id, [])
    open_ = sorted((o for o in opps if o["outcome"] == "Open"), key=lambda o: o["close"])
    if open_:
        return OPEN_OPPORTUNITY, open_[0]
    won = sorted((o for o in opps if o["outcome"] == "Closed Won"), key=lambda o: o["close"])
    if won:
        return ENTERPRISE_CUSTOMER, won[-1]
    return SELLABLE, None


def last_closed_lost(data: V2Data, account_id: str) -> dict | None:
    """The most recent Closed Lost opportunity, or None."""
    lost = sorted(
        (o for o in data.opportunities.get(account_id, []) if o["outcome"] == "Closed Lost"), key=lambda o: o["close"]
    )
    return lost[-1] if lost else None


def closed_lost_pause(data: V2Data, account_id: str, s: V2Settings) -> dict | None:
    """The latest Closed Lost when it pauses the account (2026-12-31, a placeholder rule), else None. Paused: the
    account can be sold to (an Open opportunity or a Closed Won comes first), and its latest Closed Lost is 0 to N
    days before as-of, where N is the account owner's manager-approved window in the mock CRM
    (``closed_lost_pause_days``) or else its segment's ``closed_lost_pause_days``. A window of 0
    means no pause. The result adds ``window`` and ``until``."""
    if account_status(data, account_id)[0] != SELLABLE:
        return None
    lost = last_closed_lost(data, account_id)
    if lost is None:
        return None
    own = data.pause_windows.get(account_id)
    window = default_pause_days(data, account_id, s) if own is None else own
    if window <= 0 or not 0 <= (s.as_of - lost["close"]).days <= window:
        return None
    return {**lost, "window": window, "own_window": own is not None, "until": lost["close"] + timedelta(days=window)}


def default_pause_days(data: V2Data, account_id: str, s: V2Settings) -> int:
    """The closed-lost pause of the account's segment (a missing count: the default segment's)."""
    return segment_for(data.accounts[account_id]["employee_count"], s)[1].closed_lost_pause_days


def pause_text(pause: dict) -> str:
    """'closed lost recently: 2026-12-01, Budget' (no brackets: it goes inside the held detail's brackets)."""
    return f"closed lost recently: {pause['close'].isoformat()}, {pause['loss_reason']}"


def load_v2_data(data_dir: Path | str, settings: V2Settings) -> V2Data:
    folder = Path(data_dir)
    as_of = settings.as_of
    rows = {name: _read(folder, name, columns, ALSO_ACCEPTED.get(name, ())) for name, columns in INPUT_FILES.items()}

    accounts: dict[str, dict] = {}
    for where, r in rows["accounts.csv"]:
        aid = _required(r["account_id"], where, "account_id")
        if aid in accounts:
            raise V2DataError(f"{where}: duplicate account_id {aid}.")
        accounts[aid] = {"account_name": r["account_name"], "employee_count": r["employee_count"]}

    domains: dict[str, list[str]] = defaultdict(list)
    for where, r in rows["account_domains.csv"]:
        aid = _known(r["account_id"], accounts, where, "account_id")
        if r["kind"] not in ("primary", "alias") or not r["domain"].strip():
            raise V2DataError(f"{where}: expected a domain and kind primary or alias.")
        domain = r["domain"].strip().lower()
        if aid not in domains[domain]:
            domains[domain].append(aid)

    owners: dict[str, str] = {}
    owner_segments: dict[str, str] = {}
    for where, r in rows["owners.csv"]:
        oid = _required(r["owner_id"], where, "owner_id")
        if oid in owners:
            raise V2DataError(f"{where}: duplicate owner_id {oid}.")
        if r["role"] not in ("sales", "cs"):
            raise V2DataError(f"{where}: role must be sales or cs, got {r['role']!r}.")
        segment = r["segment"].strip()
        if r["role"] == "sales" and not segment:
            raise V2DataError(f"{where}: {oid} is a Sales owner with no segment; each AE covers exactly one.")
        if r["role"] == "cs" and segment:
            raise V2DataError(f"{where}: {oid} is a cs owner: segment must be blank, got {segment!r}.")
        owners[oid] = r["role"]
        owner_segments[oid] = segment  # not checked against the config: an unknown label is a mismatch

    assignments = []
    for where, r in rows["owner_assignments.csv"]:
        _known(r["account_id"], accounts, where, "account_id")
        _known(r["owner_id"], owners, where, "owner_id")
        if r["role"] != owners[r["owner_id"]]:
            raise V2DataError(f"{where}: {r['owner_id']} is a {owners[r['owner_id']]} owner, not {r['role']!r}.")
        start = _date(r["start_date"], where, "start_date")
        end = _date(r["end_date"], where, "end_date") if r["end_date"].strip() else None
        if end is not None and end < start:
            raise V2DataError(f"{where}: end_date {end} is before start_date {start}.")
        assignments.append(
            {"account_id": r["account_id"], "owner_id": r["owner_id"], "role": r["role"], "start": start, "end": end}
        )

    crm: dict[str, dict] = {}
    pause_windows: dict[str, int] = {}
    unapproved_windows: dict[str, int] = {}
    for where, r in rows["mock_salesforce_accounts.csv"]:
        aid = _known(r["account_id"], accounts, where, "account_id")
        if aid in crm:
            raise V2DataError(f"{where}: duplicate mock CRM row for {aid}.")
        for column in ("last_signal_date", "signed_date"):
            if r[column].strip() and _date(r[column], where, column) > as_of:
                raise V2DataError(f"{where}: {column} {r[column].strip()} is after as-of {as_of}.")
        crm[aid] = {k: r[k] for k in ("size_tier", "last_signal", "last_signal_date", "signed_date")}
        window = r[PAUSE_COLUMN].strip()  # the account owner's pause (2026-12-31); blank: the segment's default
        if window and not (window.isascii() and window.isdigit()):
            raise V2DataError(f"{where}: {PAUSE_COLUMN} must be blank or a whole number of days, got {window!r}.")
        approved = r[PAUSE_APPROVED_COLUMN].strip()
        if approved not in ("", "yes"):
            raise V2DataError(f"{where}: {PAUSE_APPROVED_COLUMN} must be yes or blank, got {approved!r}.")
        if window:
            (pause_windows if approved else unapproved_windows)[aid] = int(window)

    contacts: dict[str, dict] = {}
    for where, r in rows["contacts.csv"]:
        cid = _required(r["contact_id"], where, "contact_id")
        if cid in contacts:
            raise V2DataError(f"{where}: duplicate contact_id {cid}.")
        if r["account_id"].strip():
            _known(r["account_id"], accounts, where, "account_id")
        signup = _date(r["signup_date"], where, "signup_date")
        if signup > as_of:
            raise V2DataError(f"{where}: signup_date {signup} is after as-of {as_of}.")
        contacts[cid] = {
            "account_id": r["account_id"].strip(),
            "email": r["email"],
            "team": r["team"].strip(),
            "department": r["department"].strip(),  # 2026-12-31: a field on the contact, display only
            "title": r["title"].strip(),  # 2026-12-31: read by the high-fit signals only
            "signup": signup,
        }

    usage = []
    seen: set[tuple[str, date]] = set()
    for where, r in rows["usage.csv"]:
        cid = _known(r["contact_id"], contacts, where, "contact_id")
        day = _date(r["date"], where, "date")
        if day > as_of:
            raise V2DataError(f"{where}: usage dated {day} is after as-of {as_of}.")
        if day < contacts[cid]["signup"]:
            raise V2DataError(f"{where}: usage dated {day} is before {cid} signed up ({contacts[cid]['signup']}).")
        if (cid, day) in seen:
            raise V2DataError(f"{where}: duplicate usage row for {cid} on {day}.")
        seen.add((cid, day))
        words = r["words_dictated"].strip()
        if not (words.isascii() and words.isdigit()):
            raise V2DataError(f"{where}: words_dictated must be a whole number of at least 0, got {words!r}.")
        usage.append((cid, day, int(words)))

    # Snapshots (2026-12-29): an as-of row must equal the evaluator's active contacts,
    # counted the same way (known contacts active at least once in the window).
    window_start = as_of - timedelta(days=settings.active_window_days - 1)
    active_now: dict[str, set[str]] = defaultdict(set)
    for cid, day, _ in usage:
        if contacts[cid]["account_id"] and window_start <= day <= as_of:
            active_now[contacts[cid]["account_id"]].add(cid)
    snapshots: dict[str, list[tuple[date, int]]] = defaultdict(list)
    for where, r in rows["account_snapshots.csv"]:
        aid = _known(r["account_id"], accounts, where, "account_id")
        day = _date(r["snapshot_date"], where, "snapshot_date")
        if day > as_of:
            raise V2DataError(f"{where}: snapshot dated {day} is after as-of {as_of}.")
        if any(d == day for d, _ in snapshots[aid]):
            raise V2DataError(f"{where}: duplicate snapshot for {aid} on {day}.")
        value = r["active_people"].strip()
        if not (value.isascii() and value.isdigit()):
            raise V2DataError(f"{where}: active_people must be a whole number of at least 0, got {value!r}.")
        if day == as_of and int(value) != len(active_now[aid]):
            raise V2DataError(
                f"{where}: {aid} on {as_of}: {value} active people, but {len(active_now[aid])} active contacts "
                f"in the {settings.active_window_days}-day window; an as-of snapshot must equal them."
            )
        snapshots[aid].append((day, int(value)))

    workspaces = _workspaces(folder, accounts, contacts)
    return V2Data(
        accounts,
        contacts,
        usage,
        owners,
        owner_segments,
        assignments,
        crm,
        {d: sorted(a) for d, a in domains.items()},
        {aid: sorted(rows_) for aid, rows_ in snapshots.items()},
        _opportunities(folder, accounts, as_of, settings),
        _plans(folder, contacts, settings),
        pause_windows,
        unapproved_windows,
        workspaces,
        _admins(folder, workspaces),
        _clicks(folder, contacts, as_of),
        _moves(folder, contacts),
    )


def _opportunities(folder: Path, accounts: dict, as_of: date, s: V2Settings) -> dict[str, list[dict]]:
    """The optional mock opportunities file. An Open close_date is the expected close and may be in the future
    or overdue; a Closed Won or Closed Lost after as-of stops the run. loss_reason is required (one of
    v2.loss_reasons) for Closed Lost and blank otherwise."""
    if not (folder / OPPORTUNITIES_FILE).exists():
        return {}
    out: dict[str, list[dict]] = defaultdict(list)
    for where, r in _read(folder, OPPORTUNITIES_FILE, OPPORTUNITY_COLUMNS):
        aid = _known(r["account_id"], accounts, where, "account_id")
        outcome = r["outcome"].strip()
        if outcome not in OUTCOMES:
            raise V2DataError(f"{where}: outcome must be one of {', '.join(OUTCOMES)}, got {r['outcome']!r}.")
        close = _date(r["close_date"], where, "close_date")
        if outcome != "Open" and close > as_of:
            raise V2DataError(f"{where}: a {outcome} close_date {close} is after as-of {as_of}.")
        reason = r["loss_reason"].strip()
        if outcome == "Closed Lost" and reason not in s.loss_reasons:
            raise V2DataError(
                f"{where}: a Closed Lost needs a loss_reason from v2.loss_reasons ({', '.join(s.loss_reasons)}), "
                f"got {r['loss_reason']!r}."
            )
        if outcome != "Closed Lost" and reason:
            raise V2DataError(f"{where}: loss_reason must be blank for {outcome}, got {reason!r}.")
        out[aid].append({"outcome": outcome, "close": close, "loss_reason": reason})
    return dict(out)


def _plans(folder: Path, contacts: dict, s: V2Settings) -> dict[str, str] | None:
    """The optional plans file: exactly one plan (from v2.plan_names) for every contact. Display only."""
    if not (folder / PLANS_FILE).exists():
        return None
    plans: dict[str, str] = {}
    for where, r in _read(folder, PLANS_FILE, PLAN_COLUMNS):
        cid = _known(r["contact_id"], contacts, where, "contact_id")
        if cid in plans:
            raise V2DataError(f"{where}: a second plan for {cid}.")
        if r["plan"] not in s.plan_names:
            raise V2DataError(f"{where}: plan must be one of {', '.join(s.plan_names)}, got {r['plan']!r}.")
        plans[cid] = r["plan"]
    missing = sorted(set(contacts) - set(plans))
    if missing:
        raise V2DataError(f"{folder / PLANS_FILE}: no plan for {len(missing)} contact(s), such as {missing[0]}.")
    return plans


def _workspaces(folder: Path, accounts: dict, contacts: dict) -> dict[str, dict] | None:
    """The optional workspaces file: one row per contact in a workspace. A workspace has one name and one account,
    its contacts belong to that account, and a contact is in one workspace only."""
    if not (folder / WORKSPACES_FILE).exists():
        return None
    out: dict[str, dict] = {}
    placed: set[str] = set()
    for where, r in _read(folder, WORKSPACES_FILE, WORKSPACE_COLUMNS):
        cid = _known(r["contact_id"], contacts, where, "contact_id")
        aid = _known(r["account_id"], accounts, where, "account_id")
        wid = _required(r["workspace_id"], where, "workspace_id")
        name = _required(r["workspace_name"], where, "workspace_name")
        if contacts[cid]["account_id"] != aid:
            linked = contacts[cid]["account_id"] or "no account"
            raise V2DataError(f"{where}: {cid} belongs to {linked}, not {aid}.")
        if cid in placed:
            raise V2DataError(f"{where}: {cid} is already in a workspace; usage can't be split between two.")
        placed.add(cid)
        space = out.setdefault(wid, {"name": name, "account_id": aid, "contacts": []})
        if (space["name"], space["account_id"]) != (name, aid):
            raise V2DataError(f"{where}: workspace {wid} is {space['name']!r} on {space['account_id']} above.")
        space["contacts"].append(cid)
    return out


def _admins(folder: Path, workspaces: dict[str, dict] | None) -> set[str] | None:
    """The optional admins file: each admin is a contact in that workspace. It needs the workspaces file."""
    if not (folder / ADMINS_FILE).exists() or workspaces is None:
        return None
    out: set[str] = set()
    for where, r in _read(folder, ADMINS_FILE, ADMIN_COLUMNS):
        wid = _known(r["workspace_id"], workspaces, where, "workspace_id")
        cid = r["contact_id"].strip()
        if cid not in workspaces[wid]["contacts"]:
            raise V2DataError(f"{where}: contact_id {r['contact_id']!r} is not in workspace {wid}.")
        if cid in out:
            raise V2DataError(f"{where}: a second admin row for {cid}.")
        out.add(cid)
    return out


def _clicks(folder: Path, contacts: dict, as_of: date) -> list[tuple[str, date, str]] | None:
    """The optional click events: any contact, any feature (only an admin's click on a feature in the segment's
    list counts). A click after as-of, or before its contact signed up, stops the run."""
    if not (folder / CLICKS_FILE).exists():
        return None
    out = []
    for where, r in _read(folder, CLICKS_FILE, CLICK_COLUMNS):
        cid = _known(r["contact_id"], contacts, where, "contact_id")
        day = _date(r["date"], where, "date")
        if day > as_of:
            raise V2DataError(f"{where}: a click dated {day} is after as-of {as_of}.")
        if day < contacts[cid]["signup"]:
            raise V2DataError(f"{where}: a click dated {day} is before {cid} signed up ({contacts[cid]['signup']}).")
        out.append((cid, day, _required(r["feature"], where, "feature")))
    return out


def _moves(folder: Path, contacts: dict) -> list[tuple[str, str]] | None:
    """The optional person moves: two contacts that are the same person, at two different accounts. Each new contact
    has one old one."""
    if not (folder / MOVES_FILE).exists():
        return None
    out: list[tuple[str, str]] = []
    for where, r in _read(folder, MOVES_FILE, MOVE_COLUMNS):
        old = _known(r["old_contact_id"], contacts, where, "old_contact_id")
        new = _known(r["new_contact_id"], contacts, where, "new_contact_id")
        accounts = (contacts[old]["account_id"], contacts[new]["account_id"])
        if not all(accounts) or accounts[0] == accounts[1]:
            raise V2DataError(f"{where}: {old} and {new} must belong to two different accounts.")
        if any(new == n for _, n in out):
            raise V2DataError(f"{where}: a second move for {new}.")
        out.append((old, new))
    return out


def _read(folder: Path, name: str, columns: list[str], also: list | tuple = ()) -> list[tuple[str, dict]]:
    """Rows as dicts with every column of ``columns`` (and of each ``also`` header); a column the file's header
    doesn't have reads as blank. The header must be exactly ``columns`` or one of ``also``."""
    path = folder / name
    every = list(dict.fromkeys([*columns, *(c for h in also for c in h)]))
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if header != columns and header not in also:
                others = "".join(f" (or {', '.join(h)})" for h in also)
                raise V2DataError(f"{path}:1: expected columns {', '.join(columns)}{others}; got {header}.")
            out = []
            for line, row in enumerate(reader, start=2):
                if len(row) != len(header):
                    raise V2DataError(f"{path}:{line}: expected {len(header)} fields, got {len(row)}.")
                values = dict.fromkeys(every, "") | dict(zip(header, row, strict=True))
                out.append((f"{path}:{line}", values))
            return out
    except FileNotFoundError as exc:
        raise V2DataError(f"{path} not found.") from exc
    except UnicodeDecodeError as exc:
        raise V2DataError(f"{path} is not UTF-8 text.") from exc


def _required(value: str, where: str, column: str) -> str:
    if not value.strip():
        raise V2DataError(f"{where}: {column} is blank.")
    return value.strip()


def _known(value: str, table: dict, where: str, column: str) -> str:
    if value.strip() not in table:
        raise V2DataError(f"{where}: {column} {value!r} doesn't exist.")
    return value.strip()


def _date(value: str, where: str, column: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise V2DataError(f"{where}: {column} {value!r} is not a date like 2026-12-15.") from exc


# --- evaluation ---------------------------------------------------------------------------------


@dataclass
class V2Result:
    as_of: date
    alerts: list[dict]
    review: list[dict]
    crm: list[dict]
    metrics: list[dict]
    signals: list[dict] = field(default_factory=list)  # signals.csv rows
    not_run: dict[str, str] = field(default_factory=dict)  # signal -> why it did not run


def owner_mismatch(
    owner: str, owner_status: str, size: SizeCheck, owner_segments: dict[str, str], subject: str = "account"
) -> str:
    """Why the one current Sales owner covers another segment than the account's, or "" if they match. Only
    with exactly one owner and a segment to compare (a missing count compares as its default segment; an
    invalid count has none). Shared with the inbound matcher."""
    if owner_status != "ok" or size.status == SIZE_INVALID or not size.band:
        return ""
    covers = owner_segments.get(owner, "")
    if covers == size.band:
        return ""
    what = f"{size.employees} employees" if size.status == SIZE_OK else "no employee count; default segment"
    return f"{subject} is {size.band} ({what}) but its Sales owner {owner} covers {covers}"


def current_sales_owner(assignments: list[dict], account_id: str, as_of: date) -> tuple[str, str]:
    """(owner_id, "ok") for exactly one current Sales owner; otherwise ("", "missing" or "conflict: ...")."""
    current = sorted(
        {
            a["owner_id"]
            for a in assignments
            if a["account_id"] == account_id
            and a["role"] == "sales"
            and a["start"] <= as_of
            and (a["end"] is None or a["end"] >= as_of)
        }
    )
    if not current:
        return "", "missing"
    if len(current) > 1:
        return "", "conflict: " + ", ".join(current)
    return current[0], "ok"


def evaluate_v2(data: V2Data, s: V2Settings, requests: dict[str, list[date]] | None = None) -> V2Result:
    """``requests``: account_id -> the dates of its Talk to Sales requests (``inbound.request_dates``, the inbound
    matcher's own matching), or None when no requests were given: then ``admin_clicks`` does not run, since nobody
    can tell whether the account has already asked."""
    as_of = s.as_of
    window_start = as_of - timedelta(days=s.active_window_days - 1)
    last_start = as_of - timedelta(days=s.wow_interval_days - 1)
    prior_start = as_of - timedelta(days=2 * s.wow_interval_days - 1)

    days: dict[str, set[date]] = defaultdict(set)
    last_words: Counter[str] = Counter()
    prior_words: Counter[str] = Counter()
    activity = sig.Activity(days)
    for cid, day, words in data.usage:
        aid = data.contacts[cid]["account_id"]
        if not aid:
            continue  # unassociated: never part of an account metric
        if window_start <= day <= as_of:
            days[cid].add(day)
        if last_start <= day <= as_of:
            last_words[aid] += words
            activity.last[cid] += words
        elif prior_start <= day < last_start:
            prior_words[aid] += words
            activity.prior[cid] += words

    alerts, review, crm, metrics, signal_rows = [], [], [], [], []
    not_run = sig.not_run(data, requests)
    by_email: dict[str, list[str]] = defaultdict(list)
    for cid, contact in data.contacts.items():
        if contact["email"].strip():
            by_email[contact["email"].strip().lower()].append(cid)
    shared_emails: dict[str, list[str]] = defaultdict(list)  # account_id -> emails it shares with another contact ID
    identity_review = []
    for email, cids in sorted(by_email.items()):
        if len(cids) < 2:
            continue
        cids = sorted(cids)
        involved = sorted({data.contacts[c]["account_id"] or "unassociated" for c in cids})
        for c in cids:
            if data.contacts[c]["account_id"] and email not in shared_emails[data.contacts[c]["account_id"]]:
                shared_emails[data.contacts[c]["account_id"]].append(email)
        identity_review.append(
            {
                "queue": "identity_review",
                "subject": email,
                "reason_code": "duplicate_contact_identity",
                "detail": f"{len(cids)} contact IDs share this email ({', '.join(cids)}; {', '.join(involved)}); "
                "accounts involved are held: no alert routed, no CRM signal parked",
            }
        )

    for aid in sorted(data.accounts):
        account = data.accounts[aid]
        known = [cid for cid, c in data.contacts.items() if c["account_id"] == aid]
        active = [cid for cid in known if days[cid]]
        daily = [cid for cid in known if len(days[cid]) >= s.daily_active_min_days]
        daily_by_team = Counter(data.contacts[cid]["team"] for cid in daily if data.contacts[cid]["team"])
        ranked = sorted(daily_by_team.items(), key=lambda kv: (-kv[1], kv[0]))  # reported, not a rule any more
        prior, last = prior_words[aid], last_words[aid]
        size, rules = segment_for(account["employee_count"], s)  # the one lookup: every rule below is the segment's
        growth = Fraction(last - prior, prior) if prior > 0 else None  # no baseline is not growth
        signal = growth is not None and growth >= Fraction(str(rules.min_wow_growth))
        need = hot_threshold(size, rules)
        hot = s.adoption_alert and need.met(len(daily))  # off by default since 2026-12-31
        found = sig.find(aid, set(active), rules, data, s, requests, not_run, activity)
        penetration = Fraction(len(active), size.employees) if size.status == SIZE_OK else None
        owner, owner_status = current_sales_owner(data.assignments, aid, as_of)

        before = data.crm.get(aid, {"size_tier": "", "last_signal": "", "last_signal_date": "", "signed_date": ""})
        identity_unsure = aid in shared_emails
        if identity_unsure:
            penetration = None  # a contact may be counted twice
        problems = []
        if owner_status == "missing":
            problems.append(("sales_owner_missing", f"no current Sales owner on {as_of}"))
        elif owner_status != "ok":
            problems.append(("sales_owner_conflict", f"more than one current Sales owner on {as_of} ({owner_status})"))
        if size.status == SIZE_INVALID:  # a missing count alone is not a review reason: it takes the default
            kept = f"; existing mock CRM tier {before['size_tier']!r} kept" if before["size_tier"] else ""
            problems.append((f"size_{size.status}", f"employee_count {account['employee_count']!r}: {size.note}{kept}"))
        if identity_unsure:
            emails = ", ".join(shared_emails[aid])
            problems.append(
                ("duplicate_contact_identity", f"contact IDs share an email ({emails}); counts may be inflated")
            )
        # An invalid size holds every alert except an any-size (the 1,000 cap) one, which routes (decided 2026-12-28);
        # the size still goes to review. Owner and identity problems always hold.
        size_waived = hot and need.rule == HOT_ANY_SIZE and size.status == SIZE_INVALID
        waived = "size_invalid" if size_waived else ""
        holding = [(code, detail) for code, detail in problems if code != waived]
        signal_holding = list(problems)  # a meaningful signal is held for an invalid size too
        status, _ = account_status(data, aid)
        if status != SELLABLE:  # 2026-12-30: no adoption alert for an open opportunity or an Enterprise customer
            holding.append((STATUS_LABEL[status], ""))
            signal_holding.append((STATUS_LABEL[status], ""))
        pause = closed_lost_pause(data, aid, s)
        if pause:  # 2026-12-31: closed lost recently; an inbound request doesn't lift this hold
            holding.append((pause_text(pause), ""))
            signal_holding.append((pause_text(pause), ""))
        routed_despite_size = size_waived and not holding
        for code, detail in problems:
            if code == "size_invalid" and routed_despite_size:
                detail += f"; adoption alert routed anyway on the {rules.cap}+ invalid-count cap"
            review.append({"queue": "account_review", "subject": aid, "reason_code": code, "detail": detail})
        if aid in data.unapproved_windows:  # holds nothing: the segment's default is used instead
            review.append(
                {
                    "queue": "account_review",
                    "subject": aid,
                    "reason_code": "pause_window_not_approved",
                    "detail": f"{data.unapproved_windows[aid]}-day closed-lost pause set with no manager approval: "
                    f"ignored, so the default of {rules.closed_lost_pause_days} days applies",
                }
            )
        mismatch = owner_mismatch(owner, owner_status, size, data.owner_segments)
        if mismatch:  # for RevOps; holds nothing, and the account is never reassigned automatically
            review.append(
                {
                    "queue": "account_review",
                    "subject": aid,
                    "reason_code": "owner_segment_mismatch",
                    "detail": f"{mismatch}; alerts still go to {owner}; never reassigned automatically: RevOps decides",
                }
            )

        rise = f"words dictated up {float(growth):.0%} week over week" if signal else ""
        if hot:
            reason = (
                f"{len(daily)} distinct contacts each active on {s.daily_active_min_days}+ distinct dates "
                f"in the {s.active_window_days} days {window_start} to {as_of}: "
                f"{_hot_basis(len(daily), need, size, s)}"
            )
            if rise:
                reason += f"; {rise}"
            if identity_unsure:  # the counts behind "hot" may be inflated: say so, and quote none of them
                codes = ", ".join(code for code, _ in problems)
                detail = (
                    f"possible adoption alert held, not routed ({codes}): raw counts may be inflated by contact IDs "
                    "that share an email, so the hot threshold is unverified until the identities are resolved"
                )
                review.append(
                    {
                        "queue": "account_review",
                        "subject": aid,
                        "reason_code": "possible_adoption_held",
                        "detail": detail,
                    }
                )
            elif holding:
                codes = ", ".join(code for code, _ in holding)
                detail = f"adoption alert held, not routed ({codes}): {reason}"
                review.append(
                    {"queue": "account_review", "subject": aid, "reason_code": "adoption_alert_held", "detail": detail}
                )
            else:
                alerts.append(
                    {
                        "account_id": aid,
                        "account_name": account["account_name"],
                        "alert": ADOPTION,
                        "owner_id": owner,
                        "segment": size.band or "",
                        "reason": reason,
                        "as_of": as_of.isoformat(),
                    }
                )

        if found:  # 2026-12-31: one alert per account, naming every signal
            why = ", ".join(code for code, _ in signal_holding)
            if identity_unsure:  # people may be counted twice: quote no evidence
                names = ", ".join(f["signal"] for f in found)
                code, detail = (
                    "possible_signal_held",
                    f"possible high-intent alert held, not routed ({why}): {names} unverified until the contact "
                    "IDs that share an email are resolved",
                )
            else:
                reason = "; ".join(f"{f['signal']}: {f['evidence']}" for f in found)
                code, detail = "signal_alert_held", f"high-intent alert held, not routed ({why}): {reason}"
            if signal_holding:
                review.append({"queue": "account_review", "subject": aid, "reason_code": code, "detail": detail})
            else:
                alerts.append(
                    {
                        "account_id": aid,
                        "account_name": account["account_name"],
                        "alert": MEANINGFUL_SIGNAL,
                        "owner_id": owner,
                        "segment": size.band or "",
                        "reason": reason,
                        "as_of": as_of.isoformat(),
                    }
                )
            for f in found:
                signal_rows.append(
                    {
                        "account_id": aid,
                        "account_name": account["account_name"],
                        "segment": size.band or "",
                        "owner_id": owner,
                        **f,
                        "evidence": UNTRUSTED if identity_unsure else f["evidence"],
                        "alert": "held" if signal_holding else "sent",
                        "held_because": why,
                    }
                )

        after = dict(before)
        if size.status == SIZE_OK:
            after["size_tier"] = size.band
        elif size.status == SIZE_MISSING and not before["size_tier"] and size.band:
            after["size_tier"] = size.band  # missing count: the configured default fills only a blank tier
        # otherwise (invalid size, or missing with a tier already there): keep whatever tier was there
        if identity_unsure:
            pass  # counts may be inflated: park no signal until a person resolves the identity
        elif found:  # 2026-12-31: the signals, on their latest date (held ones too, as for adoption)
            after.update(
                last_signal="meaningful signal: " + ", ".join(f["signal"] for f in found),
                last_signal_date=max(f["last_date"] for f in found),
            )
        elif hot:  # prototype choice: the hot count is the last signal (the brief doesn't specify Acme's)
            after.update(
                last_signal=(
                    f"adoption: {len(daily)} contacts each active on {s.daily_active_min_days}+ distinct dates "
                    f"in {s.active_window_days} days, {_hot_signal_basis(len(daily), need, size, s)}"
                ),
                last_signal_date=as_of.isoformat(),
            )
        elif signal:
            after.update(last_signal=rise, last_signal_date=as_of.isoformat())
        changed = [k for k in ("size_tier", "last_signal", "last_signal_date") if after[k] != before[k]]
        crm.append({"account_id": aid, **after, "changed": ";".join(changed)})

        metrics.append(
            {  # stored as the text written to account_metrics.csv, so the result and the file agree
                "account_id": aid,
                "account_name": account["account_name"],
                "size_status": size.status,
                "size_tier": size.band or "",
                "employees": "" if size.employees is None or size.status != SIZE_OK else size.employees,
                "sales_owner": owner,
                "owner_status": owner_status,
                "known_contacts": len(known),
                "active_contacts_window": len(active),
                "daily_contacts_window": len(daily),
                "penetration": "" if penetration is None else f"{float(penetration):.4f}",
                "top_team": ranked[0][0] if ranked else "",
                "top_team_qualifying_contacts": ranked[0][1] if ranked else 0,
                "prior_words": prior,
                "last_words": last,
                "wow_growth": "" if growth is None else f"{float(growth):.4f}",
                "adoption_rule": need.rule,
                "adoption_threshold": need.min_daily,
                "adoption": "yes" if hot else "no",
                "signal": "yes" if signal else "no",
                "identity_status": "duplicate email: " + ", ".join(shared_emails[aid]) if identity_unsure else "ok",
            }
        )
        metrics[-1] = {k: str(v) for k, v in metrics[-1].items()}
        if identity_unsure:
            metrics[-1].update(dict.fromkeys(IDENTITY_DEPENDENT, UNTRUSTED))
        if not s.adoption_alert:  # no adoption rule ran; daily_contacts_window stays, as context
            metrics[-1].update(dict.fromkeys(("adoption_rule", "adoption_threshold", "adoption"), OFF))

    for cid in sorted(c for c, contact in data.contacts.items() if not contact["account_id"]):
        domain = data.contacts[cid]["email"].rpartition("@")[2].lower()
        review.append(
            {
                "queue": "inbound_review",
                "subject": cid,
                "reason_code": "unassociated_contact",
                "detail": f"{domain}: no known account; not counted in any account; inbound resolution is Day 5",
            }
        )
    review += identity_review
    return V2Result(as_of, alerts, review, crm, metrics, signal_rows, not_run)


# --- output -------------------------------------------------------------------------------------


def write_v2_outputs(
    result: V2Result, out_dir: Path | str, data_dir: Path | str, requests_path: Path | None = None
) -> Path:
    """Write the five mock outputs into a new folder this call creates. Never replaces or deletes a file.

    The folder must not exist yet and must be outside ``data_dir``, the requests file's folder and their
    subfolders. The files are written one at a time, not atomically as a set: on a failure partway, the error names
    every file already created (the last may be incomplete), and nothing is deleted.
    """
    tables = {
        "alerts.csv": (ALERTS_COLUMNS, result.alerts),
        "review_queue.csv": (REVIEW_COLUMNS, result.review),
        "mock_crm_updates.csv": (CRM_OUT_COLUMNS, result.crm),
        "account_metrics.csv": (METRICS_COLUMNS, result.metrics),
        "signals.csv": (SIGNALS_COLUMNS, result.signals),
    }
    inputs = [Path(data_dir)] + ([Path(requests_path).parent] if requests_path is not None else [])
    return write_new_folder(Path(out_dir), inputs, tables, lambda p: _open_new(p))


def _pct(share: Fraction) -> str:
    return f"{float(share * 100):g}%"  # 1/5 -> "20%", 7/20 -> "35%"


def _hot_basis(n: int, threshold: HotThreshold, size: SizeCheck, s: V2Settings) -> str:
    """Why ``n`` daily users is hot, for the alert reason, naming the segment. Wording is a prototype choice."""
    if threshold.rule == HOT_SHARE:
        return (
            f"{float(Fraction(n, size.employees)):.1%} of {size.employees} employees, "
            f"at or above the {size.band} threshold of {_pct(threshold.share)}"
        )
    if threshold.rule == HOT_ANY_SIZE:
        if size.status == SIZE_INVALID:
            return f"{threshold.min_daily} or more, the invalid-count cap (no segment)"
        return f"{threshold.min_daily} or more, the {size.band} cap"
    if threshold.rule == HOT_COUNT_ONLY:
        return f"{threshold.min_daily} or more, the {size.band} floor, used when the employee count is missing"
    assert threshold.rule == HOT_FLOOR
    return f"{threshold.min_daily} or more, the {size.band} floor ({size.employees} employees)"


def _hot_signal_basis(n: int, threshold: HotThreshold, size: SizeCheck, s: V2Settings) -> str:
    """The same basis, shorter, for the mock CRM's last signal."""
    proxy = "distinct-date proxy, not same-day daily actives"
    if threshold.rule == HOT_SHARE:
        return (
            f"{float(Fraction(n, size.employees)):.1%} of {size.employees} employees "
            f"({size.band} threshold {_pct(threshold.share)}; {proxy})"
        )
    if threshold.rule == HOT_ANY_SIZE:
        where = "the invalid-count cap" if size.status == SIZE_INVALID else f"the {size.band} cap"
        return f"{threshold.min_daily} or more, {where} ({proxy})"
    if threshold.rule == HOT_COUNT_ONLY:
        return f"{threshold.min_daily} or more, the {size.band} floor, with the employee count missing ({proxy})"
    return f"{threshold.min_daily} or more, the {size.band} floor ({proxy})"


def write_new_folder(
    path: Path, input_dirs: list[Path], tables: dict[str, tuple[list[str], list[dict]] | str], open_new
):
    """Create ``path`` (it must not exist, and must be outside every input folder and its subfolders), then
    create each file in it exclusively, in order: a (columns, rows) pair is written as CSV, a string as
    text. Not atomic as a set; on failure, report and delete nothing."""
    out_abs = path.resolve()
    for folder in input_dirs:
        folder_abs = folder.resolve()
        if out_abs == folder_abs or out_abs.is_relative_to(folder_abs):
            raise gen.OutputCollisionError(
                f"{path} is inside the input folder {folder}; write outputs somewhere outside it. Nothing written."
            )
    if path.exists() or path.is_symlink():
        raise gen.OutputCollisionError(
            f"{path} already exists; nothing written. Outputs are never replaced: give a new folder."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.mkdir()  # exclusive: fails if the folder appeared since the check above
    except FileExistsError as exc:
        raise gen.OutputCollisionError(f"{path} appeared before it could be created; nothing written.") from exc
    created: list[Path] = []
    for name, spec in tables.items():
        target = path / name
        try:
            with open_new(target) as f:  # exclusive create: never truncates a file that appeared meanwhile
                created.append(target)
                if isinstance(spec, str):
                    f.write(spec)
                else:
                    writer = csv.DictWriter(f, spec[0], lineterminator="\n")
                    writer.writeheader()
                    writer.writerows(spec[1])
        except FileExistsError as exc:
            raise gen.OutputCollisionError(gen._stopped(path, f"{name} appeared while writing", created)) from exc
        except OSError as exc:
            raise gen.OutputWriteError(
                gen._stopped(path, f"can't write {name}: {exc.strerror or exc}", created)
            ) from exc
    return path


def _open_new(path: Path):
    return path.open("x", newline="")
