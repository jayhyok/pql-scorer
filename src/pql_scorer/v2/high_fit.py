"""High-fit signals for product signals v2: new sign-ups worth a rep's attention now. Synthetic data, local files only.

A real-time alert (2026-12-31, the user's decision). It replaced a list of new sign-ups for AEs to work through: there
is no list, no ranking and no limit per AE. A sign-up alerts on the day it happens, so a run looks only at sign-ups
dated as-of ("today" in the synthetic data). The prototype has dates but no times and is started by hand; a live
version would run on each sign-up. Every value is a placeholder in ``config.yaml``.

* **High-fit account:** in the top ``high_fit.account_share`` (20%) of its segment's accounts by employee count. Only
  valid counts are ranked, the number of accounts is rounded up, and an account the same size as the last one in is in
  too. The deck also names industry; the account data has no industry, so it is not used.
* **High-fit contact:** the title has one of ``high_fit_contact_titles`` as a whole word, ignoring case (key decision
  makers, leadership and department heads).
* **Triggers**, for contacts linked to the account that signed up today: ``high_fit_contact`` at any account,
  ``new_account_user`` (the account's first sign-up of all) and ``new_workspace`` (a workspace whose first member signed
  up today) at a high-fit account. In a segment with ``account_signups: false`` (the upper market) only
  ``high_fit_contact`` alerts, to avoid noise. Another ordinary user in an existing workspace is no trigger.
* **One alert per account per run**, to its current Sales owner, naming every trigger and person.
* **No alert** (``not_alerted.csv``, one row per account with a sign-up trigger today, naming every reason): an
  invalid count, a small org (``v2.small_orgs``: SMB under 100 employees, even for a high-fit contact), no clear Sales
  owner, a duplicate contact identity, an Open opportunity, a Closed Won, the closed lost pause, a high-intent or
  adoption alert in this run, a stated-need alert in the ``--inbound`` run, and ``upper_market_contacts_only`` for a
  new user or workspace that an upper-market segment doesn't alert on.
"""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2 import inbound as inb
from pql_scorer.v2.settings import SIZE_INVALID, SIZE_OK, V2Settings, segment_for

ALERT_COLUMNS = [
    "account_id",
    "account_name",
    "alert",
    "owner_id",
    "segment",
    "employees",
    "high_fit_account",
    "triggers",
    "signup_date",
    "people",
    "reason",
    "owner_segment_mismatch",
]
NOT_ALERTED_COLUMNS = [
    "account_id",
    "account_name",
    "owner_id",
    "segment",
    "triggers",
    "signup_date",
    "people",
    "reason",
]
OUTPUT_FILES = {"high_fit_alerts.csv": ALERT_COLUMNS, "not_alerted.csv": NOT_ALERTED_COLUMNS}

HIGH_FIT_SIGNAL = "high_fit_signal"  # the alert value
HIGH_FIT_CONTACT = "high_fit_contact"  # triggers
NEW_ACCOUNT_USER = "new_account_user"
NEW_WORKSPACE = "new_workspace"
INVALID_COUNT = "invalid_employee_count"  # reasons for no alert
NO_CLEAR_OWNER = "no_clear_owner"
DUPLICATE_IDENTITY = "duplicate_identity"
SIGNAL_ALERT_SENT = "high_intent_alert_sent"
ADOPTION_ALERT_SENT = "adoption_alert_sent"
STATED_NEED_ALERT_SENT = "stated_need_alert_sent"
UPPER_MARKET = "upper_market_contacts_only"
SMALL_ORG = "small_org"


class InboundAlertsError(ValueError):
    """The --inbound folder's alerts.csv is missing or malformed; nothing is written."""


def load_stated_need_alerts(folder: Path | str, data: ev.V2Data) -> set[str]:
    """Account IDs with a stated_need alert in a route-inbound-v2 output folder's ``alerts.csv``. Strict: the
    file must exist with exactly the matcher's columns (or the header from before ``new_company_domain``,
    2026-12-31), every row must have them all, be one of its two alert types and name an account in the data; otherwise
    stop (fail closed) rather than guess. A customer_request alert (2027-01-01, to a CSM) is accepted and checked too,
    but it isn't a stated-need alert, so its account isn't returned. A new company's alert (no account_id, a
    ``new_company_domain``) has no account to compare, so it is skipped."""
    path = Path(folder) / "alerts.csv"
    if not path.is_file():
        raise InboundAlertsError(f"{path}: missing; nothing written.")
    try:
        with path.open(newline="", encoding="utf-8") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if header not in (inb.ALERT_COLUMNS, inb.ALERT_COLUMNS_BEFORE_NEW_COMPANIES):
                raise InboundAlertsError(
                    f"{path}:1: expected columns {', '.join(inb.ALERT_COLUMNS)}; got {header}; nothing written."
                )
            accounts = set()
            for line, row in enumerate(reader, start=2):
                if len(row) != len(header):
                    raise InboundAlertsError(
                        f"{path}:{line}: expected {len(header)} fields, got {len(row)}; nothing written."
                    )
                r = dict(zip(header, row, strict=True))
                if r["alert_type"] not in (inb.STATED_NEED_ALERT, inb.CUSTOMER_REQUEST_ALERT):
                    raise InboundAlertsError(
                        f"{path}:{line}: alert_type {r['alert_type']!r} is not {inb.STATED_NEED_ALERT} or "
                        f"{inb.CUSTOMER_REQUEST_ALERT}; nothing written."
                    )
                aid = r["account_id"].strip()
                if not aid and r.get("new_company_domain", "").strip():
                    continue  # a new company: not an account, so it has no high-fit alert
                if not aid:
                    raise InboundAlertsError(f"{path}:{line}: blank account_id; nothing written.")
                if aid not in data.accounts:
                    raise InboundAlertsError(
                        f"{path}:{line}: account_id {aid} is not in accounts.csv; nothing written."
                    )
                if r["alert_type"] == inb.STATED_NEED_ALERT:
                    accounts.add(aid)
    except UnicodeDecodeError as exc:
        raise InboundAlertsError(f"{path}: not UTF-8 text ({exc}); nothing written.") from exc
    return accounts


@dataclass(frozen=True)
class HighFit:
    ranked: int  # accounts in the segment with a valid employee count
    places: int  # the top share of them, rounded up
    minimum: int | None  # the size of the last account in; None: nobody to rank


def high_fit(employee_counts: list[str], s: V2Settings) -> dict[str, HighFit]:
    """Segment label -> its high-fit cutoff, from every account's raw employee count. An account is high-fit when its
    valid count is at least its segment's ``minimum``, so accounts the size of the last one in are in too."""
    sizes: dict[str, list[int]] = {g.label: [] for g in s.segments}
    for value in employee_counts:
        size, _ = segment_for(value, s)
        if size.status == SIZE_OK:
            sizes[size.band].append(size.employees)
    out = {}
    for label, counts in sizes.items():
        places = math.ceil(s.rules_for(label).high_fit_share * len(counts))
        ranked = sorted(counts, reverse=True)
        out[label] = HighFit(len(counts), places, ranked[places - 1] if places else None)
    return out


def is_high_fit_contact(title: str, s: V2Settings) -> bool:
    """The title has one of ``high_fit_contact_titles`` as a whole word or phrase, ignoring case."""
    folded = " ".join(title.split()).casefold()
    return any(re.search(rf"(?<!\w){re.escape(word)}(?!\w)", folded) for word in s.high_fit_titles)


def todays_signups(account_id: str, contacts: list[tuple[str, dict]], data: ev.V2Data, s: V2Settings) -> list[dict]:
    """Each trigger today: {trigger, contact_id, workspace}. ``contacts``: the account's own (contact_id, contact)
    pairs. ``new_account_user`` and ``new_workspace`` count only at a high-fit account; the caller decides."""
    today = sorted((cid, c) for cid, c in contacts if c["signup"] == s.as_of)
    if not today:
        return []
    out = [{"trigger": HIGH_FIT_CONTACT, "contact_id": cid} for cid, c in today if is_high_fit_contact(c["title"], s)]
    if min(c["signup"] for _, c in contacts) == s.as_of:
        return [*out, {"trigger": NEW_ACCOUNT_USER, "contact_id": today[0][0]}]
    for _, space in sorted((data.workspaces or {}).items()):
        if space["account_id"] == account_id and min(data.contacts[c]["signup"] for c in space["contacts"]) == s.as_of:
            out.append({"trigger": NEW_WORKSPACE, "contact_id": min(space["contacts"]), "workspace": space["name"]})
    return out


@dataclass
class HighFitResult:
    as_of: date
    alerts: list[dict] = field(default_factory=list)  # high_fit_alerts.csv rows, in account order
    not_alerted: list[dict] = field(default_factory=list)  # not_alerted.csv rows
    quiet: int = 0  # accounts with no trigger today
    not_run: dict[str, str] = field(default_factory=dict)  # high-intent signals that did not run, and why


def high_fit_alerts(
    data: ev.V2Data,
    s: V2Settings,
    stated_need_alerted: set[str] | None = None,
    requests: dict[str, list[date]] | None = None,
) -> HighFitResult:
    """``stated_need_alerted``: accounts with a stated-need alert in the same run (from ``--inbound``), or None.
    ``requests``: account_id -> request dates, as ``evaluate_v2`` takes them, so its alerts are the same here."""
    evaluated = ev.evaluate_v2(data, s, requests)  # the same owners and alerts as evaluate-v2; its outputs unused
    metrics = {m["account_id"]: m for m in evaluated.metrics}
    alerted = {(a["account_id"], a["alert"]) for a in evaluated.alerts}
    fit = high_fit([a["employee_count"] for a in data.accounts.values()], s)
    people: dict[str, list[tuple[str, dict]]] = {aid: [] for aid in data.accounts}
    for cid, contact in data.contacts.items():
        if contact["account_id"]:
            people[contact["account_id"]].append((cid, contact))
    result = HighFitResult(s.as_of, not_run=evaluated.not_run)
    for aid in sorted(data.accounts):
        account = data.accounts[aid]
        size, rules = segment_for(account["employee_count"], s)
        fits = size.status == SIZE_OK and size.employees >= fit[size.band].minimum
        found = [t for t in todays_signups(aid, people[aid], data, s) if fits or t["trigger"] == HIGH_FIT_CONTACT]
        if not found:
            result.quiet += 1
            continue
        loud = [t for t in found if rules.account_signups or t["trigger"] == HIGH_FIT_CONTACT]
        owner, owner_status = ev.current_sales_owner(data.assignments, aid, s.as_of)
        reasons = [] if loud else [UPPER_MARKET]
        if size.status == SIZE_INVALID:
            reasons.append(INVALID_COUNT)
        if inb.is_small(account["employee_count"], s):
            reasons.append(SMALL_ORG)
        if owner_status != "ok":
            reasons.append(NO_CLEAR_OWNER)
        if metrics[aid]["identity_status"] != "ok":
            reasons.append(DUPLICATE_IDENTITY)
        status, _ = ev.account_status(data, aid)
        if status != ev.SELLABLE:
            reasons.append(status)
        if ev.closed_lost_pause(data, aid, s):
            reasons.append(ev.CLOSED_LOST_RECENTLY)
        if (aid, ev.MEANINGFUL_SIGNAL) in alerted:
            reasons.append(SIGNAL_ALERT_SENT)
        if (aid, ev.ADOPTION) in alerted:
            reasons.append(ADOPTION_ALERT_SENT)
        if aid in (stated_need_alerted or ()):
            reasons.append(STATED_NEED_ALERT_SENT)
        shown = loud or found
        row = {
            "account_id": aid,
            "account_name": account["account_name"],
            "owner_id": owner,
            "segment": size.band or "",
            "triggers": ";".join(dict.fromkeys(t["trigger"] for t in shown)),
            "signup_date": s.as_of.isoformat(),
            "people": "; ".join(dict.fromkeys(_person(data, t["contact_id"]) for t in shown)),
        }
        if reasons:
            result.not_alerted.append({**row, "reason": ";".join(reasons)})
            continue
        mismatch = ev.owner_mismatch(owner, owner_status, size, data.owner_segments)
        covers = data.owner_segments.get(owner, "") or "no segment"
        result.alerts.append(
            {
                **row,
                "alert": HIGH_FIT_SIGNAL,
                "employees": str(size.employees) if size.status == SIZE_OK else "",
                "high_fit_account": "yes" if fits else "no",
                "reason": _reason(shown, data, s, size.band or "", fits),
                "owner_segment_mismatch": f"{owner} covers {covers}" if mismatch else "",
            }
        )
    return result


def _person(data: ev.V2Data, cid: str) -> str:
    c = data.contacts[cid]
    return f"{c['email'].strip() or cid}, {c['title'] or 'title not given'}"


def _reason(found: list[dict], data: ev.V2Data, s: V2Settings, segment: str, fits: bool) -> str:
    parts = []
    for t in found:
        who = _person(data, t["contact_id"])
        parts.append(
            {
                HIGH_FIT_CONTACT: f"high-fit contact signed up today: {who}",
                NEW_ACCOUNT_USER: f"the account's first user signed up today: {who}",
                NEW_WORKSPACE: f"new workspace {t.get('workspace')} started today by {who}",
            }[t["trigger"]]
        )
    share = s.rules_for(segment).high_fit_share if fits else None
    where = f"high-fit account: top {float(share):.0%} of {segment} by employees" if fits else "not a high-fit account"
    return "; ".join(parts) + f" ({where})"


def write_high_fit_outputs(
    result: HighFitResult,
    out_dir: Path | str,
    data_dir: Path | str,
    inbound_dir: Path | str | None = None,
    requests_path: Path | str | None = None,
) -> Path:
    """Write both files to a new folder outside the input folders; never replaces anything."""
    tables = {
        "high_fit_alerts.csv": (ALERT_COLUMNS, result.alerts),
        "not_alerted.csv": (NOT_ALERTED_COLUMNS, result.not_alerted),
    }
    inputs = [Path(data_dir)] + ([Path(inbound_dir)] if inbound_dir is not None else [])
    inputs += [Path(requests_path).parent] if requests_path is not None else []
    return ev.write_new_folder(Path(out_dir), inputs, tables, ev._open_new)
