"""Weekly growth list for product signals v2 (2026-12-29). Synthetic data and local files only.

Growth alone never makes an alert: it puts an account on its current AE's weekly list. Every rule here is a
prototype assumption, not verified Wispr policy; the values are placeholders in ``config.yaml``.

* **Active people now** is the evaluator's active contacts: known contacts active at least once in the
  ``active_window_days`` window ending on as-of (``account_metrics.csv``'s ``active_contacts_window``).
* **Change** is active people now minus active people in the newest snapshot (``account_snapshots.csv``)
  at least ``v2.growth_lookback_days`` (90) days old. With less history, the first snapshot is used.
  ``days_compared`` always says how far back that snapshot is.
* **Listed:** only accounts that grew (change above 0), for the current Sales owner. Ranked by people
  gained, then by account_id, within one AE and one segment (each AE covers one segment), up to that
  segment's ``growth_list.max_accounts`` (20, a placeholder; 5 until 2026-12-29). A missing employee
  count takes the default segment, with a blank share of employees.
* **Owner from another segment:** the account stays on its current AE's list, under its own segment, and
  ``owner_segment_mismatch`` says which segment the AE covers. Nothing is ever reassigned.
* **Left off** (``left_off.csv``, one row per account naming every reason): an invalid employee count, no
  clear Sales owner (none, or more than one), a duplicate contact identity (counts may be inflated), or no
  snapshot before as-of (only one data point). Accounts that didn't grow, or are past the limit, are only
  counted in the printed summary.
* **Adoption alert:** "yes" when the evaluator routes an adoption alert for the account in the same run.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2.settings import SIZE_INVALID, SIZE_OK, V2Settings, segment_for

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


@dataclass
class GrowthResult:
    as_of: date
    listed: list[dict] = field(default_factory=list)  # growth_list.csv rows, in order
    left_off: list[dict] = field(default_factory=list)  # left_off.csv rows
    not_grown: list[str] = field(default_factory=list)  # account_ids with a change of 0 or less
    past_limit: list[str] = field(default_factory=list)  # account_ids that grew but are past max_accounts


def growth_list(data: ev.V2Data, s: V2Settings) -> GrowthResult:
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
        reasons = []
        if size.status == SIZE_INVALID:
            reasons.append(INVALID_COUNT)
        if owner_status != "ok":
            reasons.append(NO_CLEAR_OWNER)
        if m["identity_status"] != "ok":
            reasons.append(DUPLICATE_IDENTITY)
        if not earlier:
            reasons.append(ONLY_ONE_SNAPSHOT)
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
        cutoff = as_of - timedelta(days=s.growth_lookback_days)
        old_enough = [(d, n) for d, n in earlier if d <= cutoff]
        then, before = old_enough[-1] if old_enough else earlier[0]  # newest old-enough one, else the first
        change = now - before
        if change <= 0:
            result.not_grown.append(aid)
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


def write_growth_outputs(result: GrowthResult, out_dir: Path | str, data_dir: Path | str) -> Path:
    """Write both lists to a new folder outside the input folder; never replaces anything."""
    tables = {
        "growth_list.csv": (GROWTH_COLUMNS, result.listed),
        "left_off.csv": (LEFT_OFF_COLUMNS, result.left_off),
    }
    return ev.write_new_folder(Path(out_dir), [Path(data_dir)], tables, ev._open_new)
