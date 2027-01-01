"""The high-intent signals from existing workspaces and users: v2's secondary alert (2026-12-31). Synthetic data only;
every value is a placeholder from the account's segment (``meaningful_signal`` in config.yaml), not verified Wispr
policy.
The alert value and the config key are still ``meaningful_signal``; the deck and the demo say "high-intent signals".

* ``admin_clicks``: a workspace admin clicked one of the segment's Enterprise features in the last ``window_days``
  days (inclusive, ending on as-of), and nobody from that account has sent a Talk to Sales request since that click.
  Requests are matched to accounts by the inbound matcher itself (``inbound.request_dates``). There are only dates, no
  times, so a request on the same day as the click counts as since. Each click is judged on its own: one after the
  latest request still counts.
* ``workspaces``: at least ``min_workspaces`` workspaces on the account, each with ``min_active_people`` or more people
  active at least once in the ``active_window_days`` window. Usage has no workspace, so each contact is in one.
* ``adoption_spread``: people are joining on their own past the first workspace: at least ``min_new_people`` signed up
  in the last ``window_days`` days in any other workspace. The first workspace is the one whose earliest member signed
  up first (the lowest workspace ID on a shared day).
* ``champion_move``: a heavy user (active on ``daily_active_min_days`` or more dates in the window) or a workspace admin
  of another account signed up here with a new work email in the last ``window_days`` days. The two contacts are linked
  in ``person_moves.csv``; that Wispr can tell they are the same person is an assumption.
* ``usage_dip``: a workspace's words fell by ``min_drop`` or more, the last ``wow_interval_days`` days against the same
  number before, and at least ``min_active_people`` people were active in the earlier interval. The evidence names the
  people who dropped most. Whether the admin wanted the dip is not in the data, so the AE asks first. One week against
  the week before can be a holiday: a live version needs more history.

No history is kept between runs: the same signal alerts again in every later run while it is still true, unless
something holds the alert. Whether real admin clicks are logged like this is an assumption.

A signal whose files aren't in the data does not run (``not_run`` says why), and neither does ``admin_clicks`` without
the requests: the answer would be a guess. This module finds signals; ``evaluate.py`` decides to send or hold.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from fractions import Fraction
from typing import TYPE_CHECKING

from pql_scorer.v2.settings import SegmentRules, V2Settings

if TYPE_CHECKING:
    from pql_scorer.v2.evaluate import V2Data

ADMIN_CLICKS = "admin_clicks"
WORKSPACES = "workspaces"
ADOPTION_SPREAD = "adoption_spread"
CHAMPION_MOVE = "champion_move"
USAGE_DIP = "usage_dip"
SHOWN_DROPS = 3  # usage_dip names this many people, the largest drops first


@dataclass
class Activity:
    """Each known contact's use, worked out once by the evaluator."""

    days: dict[str, set[date]] = field(default_factory=dict)  # distinct dates in the active window
    prior: Counter = field(default_factory=Counter)  # words in the earlier week-over-week interval
    last: Counter = field(default_factory=Counter)  # words in the trailing one


def not_run(data: V2Data, requests: dict[str, list[date]] | None) -> dict[str, str]:
    """Signal -> why it can't run on this data; empty when all can."""
    out = {}
    if data.workspaces is None:
        out |= dict.fromkeys((WORKSPACES, ADOPTION_SPREAD, USAGE_DIP), "no workspaces.csv")
    if data.moves is None:
        out[CHAMPION_MOVE] = "no person_moves.csv"
    files = {"workspaces.csv": data.workspaces, "workspace_admins.csv": data.admins, "click_events.csv": data.clicks}
    absent = [name for name, value in files.items() if value is None]
    if absent:  # admins are read against the workspaces, so without workspaces.csv there are none
        out[ADMIN_CLICKS] = f"no usable {', '.join(absent)}"
    elif requests is None:
        out[ADMIN_CLICKS] = "no requests given (--requests), so nobody can tell who has already asked"
    return out


def find(
    account_id: str,
    active: set[str],
    rules: SegmentRules,
    data: V2Data,
    s: V2Settings,
    requests: dict[str, list[date]] | None,
    skipped: dict[str, str],
    activity: Activity | None = None,
) -> list[dict]:
    """The account's signals, each with its evidence and dates. ``active``: its contacts active in the window."""
    activity = activity or Activity()
    found = []
    if ADMIN_CLICKS not in skipped:
        start = s.as_of - timedelta(days=rules.click_window_days - 1)
        asked = max((d for d in (requests or {}).get(account_id, []) if d <= s.as_of), default=None)
        features = {f.casefold(): f for f in rules.click_features}
        clicks = sorted(
            {
                (day, cid, features[feature.casefold()])
                for cid, day, feature in data.clicks or []
                if cid in data.admins
                and data.contacts[cid]["account_id"] == account_id
                and feature.casefold() in features
                and start <= day <= s.as_of
                and (asked is None or day > asked)
            }
        )
        if clicks:
            by_admin: dict[str, list[str]] = {}
            for day, cid, feature in clicks:
                by_admin.setdefault(cid, []).append(f"{feature} on {day}")
            who = "; ".join(
                f"admin {data.contacts[cid]['email'].strip() or cid} clicked {', '.join(what)}"
                for cid, what in by_admin.items()
            )
            evidence = f"{who}; no Talk to Sales request since"
            found.append(_row(ADMIN_CLICKS, clicks[0][0], clicks[-1][0], evidence))
    if WORKSPACES not in skipped:
        busy = []
        for space in data.workspaces.values():
            people = len(active & set(space["contacts"])) if space["account_id"] == account_id else 0
            if people >= rules.min_active_people:
                busy.append((space["name"], people))
        if len(busy) >= rules.min_workspaces:
            start = s.as_of - timedelta(days=s.active_window_days - 1)
            names = ", ".join(f"{name} ({n:,} people)" for name, n in sorted(busy, key=lambda b: (-b[1], b[0])))
            evidence = (
                f"{len(busy)} workspaces with {rules.min_active_people}+ people active {start} to {s.as_of}: {names}"
            )
            found.append(_row(WORKSPACES, start, s.as_of, evidence))
    if ADOPTION_SPREAD not in skipped:
        found += _spread(account_id, rules, data, s)
    if CHAMPION_MOVE not in skipped:
        found += _moves(account_id, rules, data, s, activity)
    if USAGE_DIP not in skipped:
        found += _dips(account_id, rules, data, s, activity)
    return found


def _spread(account_id: str, rules: SegmentRules, data: V2Data, s: V2Settings) -> list[dict]:
    spaces = {wid: w for wid, w in data.workspaces.items() if w["account_id"] == account_id}
    if len(spaces) < 2:
        return []
    first = min(spaces, key=lambda wid: (min(data.contacts[c]["signup"] for c in spaces[wid]["contacts"]), wid))
    start = s.as_of - timedelta(days=rules.spread_window_days - 1)
    new = sorted(
        (data.contacts[cid]["signup"], cid, w["name"])
        for wid, w in spaces.items()
        if wid != first
        for cid in w["contacts"]
        if data.contacts[cid]["signup"] >= start
    )
    if len(new) < rules.min_new_people:
        return []
    who = ", ".join(f"{_name(data, cid)} in {name} on {day}" for day, cid, name in new)
    evidence = f"{len(new)} people signed up outside {spaces[first]['name']}, its first workspace: {who}"
    return [_row(ADOPTION_SPREAD, new[0][0], new[-1][0], evidence)]


def _moves(account_id: str, rules: SegmentRules, data: V2Data, s: V2Settings, activity: Activity) -> list[dict]:
    start = s.as_of - timedelta(days=rules.move_window_days - 1)
    movers = []
    for old, new in data.moves:
        contact = data.contacts[new]
        if contact["account_id"] != account_id or contact["signup"] < start:
            continue
        dates = len(activity.days.get(old, ()))
        was = [f"heavy user, active on {dates} dates"] if dates >= s.daily_active_min_days else []
        was += ["workspace admin"] if old in (data.admins or ()) else []
        if was:
            movers.append((contact["signup"], new, data.contacts[old]["account_id"], " and ".join(was)))
    if not movers:
        return []
    movers.sort()
    evidence = ", ".join(
        f"{_name(data, new)} signed up on {day}, moved from {data.accounts[old]['account_name']} ({was})"
        for day, new, old, was in movers
    )
    return [_row(CHAMPION_MOVE, movers[0][0], movers[-1][0], evidence)]


def _dips(account_id: str, rules: SegmentRules, data: V2Data, s: V2Settings, activity: Activity) -> list[dict]:
    dips = []
    start = s.as_of - timedelta(days=s.wow_interval_days - 1)
    for wid, space in data.workspaces.items():
        if space["account_id"] != account_id:
            continue
        people = [c for c in space["contacts"] if activity.prior[c]]
        prior = sum(activity.prior[c] for c in space["contacts"])
        last = sum(activity.last[c] for c in space["contacts"])
        if len(people) >= rules.dip_min_people and Fraction(prior - last, prior) >= rules.min_drop:
            drops = sorted(people, key=lambda c: (Fraction(activity.last[c], activity.prior[c]), c))[:SHOWN_DROPS]
            who = ", ".join(f"{_name(data, c)} {_drop(activity.prior[c], activity.last[c])}" for c in drops)
            week = f"in the week {start} to {s.as_of}"
            text = f"{space['name']} words down {_drop(prior, last)} from {prior:,} to {last:,} {week}"
            dips.append((space["name"], wid, f"{text}, largest drops by person: {who}"))
    if not dips:
        return []
    return [_row(USAGE_DIP, start, s.as_of, ", ".join(text for _, _, text in sorted(dips)))]


def _drop(before: int, after: int) -> str:
    return f"{float(Fraction(before - after, before)):.0%}"


def _name(data: V2Data, cid: str) -> str:
    return data.contacts[cid]["email"].strip() or cid


def _row(signal: str, first: date, last: date, evidence: str) -> dict:
    return {"signal": signal, "first_date": first.isoformat(), "last_date": last.isoformat(), "evidence": evidence}
