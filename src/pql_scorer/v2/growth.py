"""Weekly growth list for product signals v2 (2026-12-29), called the warm outbound list. Synthetic data and
local files only.

Growth alone never makes an alert: it puts an account on its current AE's weekly list. Every rule here is a
prototype assumption, not verified Wispr policy; the values are placeholders in ``config.yaml``.

* **Active people now** is the evaluator's active contacts: known contacts active at least once in the
  ``active_window_days`` window ending on as-of (``account_metrics.csv``'s ``active_contacts_window``).
* **Change** is active people now minus active people in the oldest snapshot (``account_snapshots.csv``)
  at most ``v2.growth_lookback_days`` (90) days old: since 2026-12-30, 90 days is the maximum comparison.
  With less history that is the first snapshot. ``days_compared`` always says how far back it is.
* **Listed:** only accounts that grew (change above 0), for the current Sales owner. Ranked by people
  gained, then by account_id, within one AE and one segment (each AE covers one segment), up to that
  segment's ``growth_list.max_accounts`` (10, a placeholder; 5, then 20 on 2026-12-29, 10 since 2026-12-31).
* **Size filter (2026-12-29, an untested placeholder):** a grown account is listed only if its employee count
  is at least its own segment's ``growth_list.min_share_of_segment_max`` of the segment's max, rounded up
  (0.5: SMB 250, MM 1,250, Enterprise 5,000; Strategic has no minimum), so sales time goes to the larger
  accounts. Under it: left off as ``below_segment_minimum_size``. A missing count can't show its size: left
  off as ``missing_employee_count`` (it is still the default segment everywhere else). Both are applied
  before ranking, and they change nothing outside this list.
* **Owner from another segment:** the account stays on its current AE's list, under its own segment, and
  ``owner_segment_mismatch`` says which segment the AE covers. Nothing is ever reassigned.
* **Left off** (``left_off.csv``, one row per account naming every reason): an invalid employee count, no
  clear Sales owner (none, or more than one), a duplicate contact identity (counts may be inflated), or no
  snapshot before as-of (only one data point), or none within the lookback (``no_recent_snapshot``); and, for
  accounts that grew, an alert in the same run and the size filter above. Accounts with an alert in the same
  run are left off (2026-12-30: the AE already has an alert for it; "same run" because nothing keeps history
  between runs): an adoption alert (``adoption_alert_sent``) and, with ``--inbound``, a stated-need alert in
  that route-inbound-v2 run's ``alerts.csv`` (``stated_need_alert_sent``). A request that made no alert
  (routed with none, Support or review) removes nothing. Without ``--inbound`` stated needs aren't read.
  Accounts with an Open opportunity (``open_opportunity``) or a Closed Won and no Open one
  (``enterprise_customer``) are left off too (2026-12-30; only when the data has the mock opportunities file), and
  so are accounts in the closed lost pause (``closed_lost_recently``, 2026-12-31: the latest Closed Lost is 0 to 30
  days before as-of, or within a rep's window; an inbound request since doesn't change that). Accounts that didn't
  grow, or are past the limit, are only counted in the printed summary.
* **Adoption alert:** the column stays, and is always "no" on the list since 2026-12-30.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2 import inbound as inb
from pql_scorer.v2.settings import SIZE_INVALID, SIZE_MISSING, SIZE_OK, V2Settings, segment_for

GROWTH_COLUMNS = [
    "owner_id",
    "segment",
    "rank",
    "account_id",
    "active_people_now",
    "change",
    "days_compared",
    "share_of_employees",
    "adoption_alert",
    "owner_segment_mismatch",
]
LEFT_OFF_COLUMNS = ["account_id", "owner_id", "segment", "reason"]
OUTPUT_FILES = {"growth_list.csv": GROWTH_COLUMNS, "left_off.csv": LEFT_OFF_COLUMNS}

INVALID_COUNT = "invalid_employee_count"
NO_CLEAR_OWNER = "no_clear_owner"
DUPLICATE_IDENTITY = "duplicate_identity"
ONLY_ONE_SNAPSHOT = "only_one_snapshot"
NO_RECENT_SNAPSHOT = "no_recent_snapshot"  # 2026-12-30: earlier snapshots, but none within the lookback
ADOPTION_ALERT_SENT = "adoption_alert_sent"  # 2026-12-30: an adoption alert for it in this same run
STATED_NEED_ALERT_SENT = "stated_need_alert_sent"  # 2026-12-30: a stated-need alert in the --inbound run


class InboundAlertsError(ValueError):
    """The --inbound folder's alerts.csv is missing or malformed; nothing is written."""


def load_stated_need_alerts(folder: Path | str, data: ev.V2Data) -> set[str]:
    """Account IDs with a stated_need alert in a route-inbound-v2 output folder's ``alerts.csv``. Strict: the
    file must exist with exactly the matcher's columns (or the header from before ``new_company_domain``,
    2026-12-31), every row must have them all, be a stated_need alert and name an account in the data; otherwise
    stop (fail closed) rather than guess. A new company's alert (no account_id, a ``new_company_domain``) has no
    account to leave off the list, so it is skipped."""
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
                if r["alert_type"] != inb.STATED_NEED_ALERT:
                    raise InboundAlertsError(
                        f"{path}:{line}: alert_type {r['alert_type']!r} is not {inb.STATED_NEED_ALERT}; "
                        "nothing written."
                    )
                aid = r["account_id"].strip()
                if not aid and r.get("new_company_domain", "").strip():
                    continue  # a new company: not an account, so never on the warm outbound list
                if not aid:
                    raise InboundAlertsError(f"{path}:{line}: blank account_id; nothing written.")
                if aid not in data.accounts:
                    raise InboundAlertsError(
                        f"{path}:{line}: account_id {aid} is not in accounts.csv; nothing written."
                    )
                accounts.add(aid)
    except UnicodeDecodeError as exc:
        raise InboundAlertsError(f"{path}: not UTF-8 text ({exc}); nothing written.") from exc
    return accounts


MISSING_COUNT = "missing_employee_count"  # size filter (2026-12-29): can't tell the account's size
BELOW_MINIMUM = "below_segment_minimum_size"  # size filter: under the segment's minimum


@dataclass
class GrowthResult:
    as_of: date
    listed: list[dict] = field(default_factory=list)  # growth_list.csv rows, in order
    left_off: list[dict] = field(default_factory=list)  # left_off.csv rows
    not_grown: list[str] = field(default_factory=list)  # account_ids with a change of 0 or less
    past_limit: list[str] = field(default_factory=list)  # account_ids that grew but are past max_accounts


def growth_list(data: ev.V2Data, s: V2Settings, stated_need_alerted: set[str] | None = None) -> GrowthResult:
    """``stated_need_alerted``: accounts with a stated-need alert in the same run (from ``--inbound``), or None."""
    as_of = s.as_of
    evaluated = ev.evaluate_v2(data, s)  # the same counts, owners and alerts as evaluate-v2; its outputs unused
    metrics = {m["account_id"]: m for m in evaluated.metrics}
    alerted = {a["account_id"] for a in evaluated.alerts}
    result = GrowthResult(as_of)
    lists: dict[tuple[str, str], list[dict]] = {}
    limits: dict[tuple[str, str], int] = {}

    for aid in sorted(data.accounts):
        m = metrics[aid]
        size, rules = segment_for(data.accounts[aid]["employee_count"], s)
        owner, owner_status = ev.current_sales_owner(data.assignments, aid, as_of)
        earlier = [(d, n) for d, n in data.snapshots.get(aid, []) if d < as_of]
        cutoff = as_of - timedelta(days=s.growth_lookback_days)
        recent = [(d, n) for d, n in earlier if d >= cutoff]
        reasons = []
        if size.status == SIZE_INVALID:
            reasons.append(INVALID_COUNT)
        if owner_status != "ok":
            reasons.append(NO_CLEAR_OWNER)
        if m["identity_status"] != "ok":
            reasons.append(DUPLICATE_IDENTITY)
        if not earlier:
            reasons.append(ONLY_ONE_SNAPSHOT)
        elif not recent:
            reasons.append(NO_RECENT_SNAPSHOT)
        if reasons:
            result.left_off.append(
                {
                    "account_id": aid,
                    "owner_id": owner if owner_status == "ok" else "",
                    "segment": size.band or "",
                    "reason": ";".join(reasons),
                }
            )
            continue

        now = int(m["active_contacts_window"])
        then, before = recent[0]  # the oldest within the lookback
        change = now - before
        if change <= 0:
            result.not_grown.append(aid)
            continue
        minimum = rules.growth_list_min_employees
        status, _ = ev.account_status(data, aid)  # 2026-12-30: an open opportunity or an Enterprise customer
        grown_reasons = [status] if status != ev.SELLABLE else []
        if ev.closed_lost_pause(data, aid, s):  # 2026-12-31: closed lost recently, whatever came in since
            grown_reasons.append(ev.CLOSED_LOST_RECENTLY)
        if aid in alerted:
            grown_reasons.append(ADOPTION_ALERT_SENT)
        if stated_need_alerted and aid in stated_need_alerted:
            grown_reasons.append(STATED_NEED_ALERT_SENT)
        if size.status == SIZE_MISSING:
            grown_reasons.append(MISSING_COUNT)
        elif minimum is not None and size.employees is not None and size.employees < minimum:
            grown_reasons.append(BELOW_MINIMUM)
        if grown_reasons:
            result.left_off.append(
                {"account_id": aid, "owner_id": owner, "segment": size.band or "", "reason": ";".join(grown_reasons)}
            )
            continue
        mismatch = ev.owner_mismatch(owner, owner_status, size, data.owner_segments)
        covers = data.owner_segments.get(owner, "") or "no segment"
        key = (owner, size.band or "")
        limits[key] = rules.growth_list_max or 0
        lists.setdefault(key, []).append(
            {
                "owner_id": owner,
                "segment": size.band or "",
                "rank": "",
                "account_id": aid,
                "active_people_now": str(now),
                "change": str(change),
                "days_compared": str((as_of - then).days),
                "share_of_employees": m["penetration"] if size.status == SIZE_OK else "",
                "adoption_alert": "yes" if aid in alerted else "no",
                "owner_segment_mismatch": f"{owner} covers {covers}" if mismatch else "",
            }
        )

    for key in sorted(lists):
        ranked = sorted(lists[key], key=lambda r: (-int(r["change"]), r["account_id"]))
        for i, row in enumerate(ranked, start=1):
            if i > limits[key]:
                result.past_limit.append(row["account_id"])
            else:
                result.listed.append({**row, "rank": str(i)})
    return result


def write_growth_outputs(
    result: GrowthResult, out_dir: Path | str, data_dir: Path | str, inbound_dir: Path | str | None = None
) -> Path:
    """Write both lists to a new folder outside the input folders; never replaces anything."""
    tables = {
        "growth_list.csv": (GROWTH_COLUMNS, result.listed),
        "left_off.csv": (LEFT_OFF_COLUMNS, result.left_off),
    }
    inputs = [Path(data_dir)] + ([Path(inbound_dir)] if inbound_dir is not None else [])
    return ev.write_new_folder(Path(out_dir), inputs, tables, ev._open_new)
