"""Quality checks on the v2 output files (2026-12-29). Synthetic data and local files only.

    python -m pql_scorer.v2.checks --data <v2 data> --config config.yaml --evaluate <evaluate-v2 out>
        [--requests <requests.csv> --inbound <route-inbound-v2 out>] [--high-fit <high-fit-alerts-v2 out>] [--as-of D]
        [--require-needs]

Prints PASS or FAIL for each check, naming every account or request that failed, and exits 1 if any fails.
It deliberately uses none of the rule code (no ``settings``, ``evaluate``, ``inbound`` or ``high_fit``
imports): segments, thresholds, current owners and mismatches are worked out again here from the config
file and the input CSVs, so a bug in the rules can't hide itself. Daily-user counts are read from
``account_metrics.csv``.

Check 1 accepts a blank segment only for an account whose employee count is invalid (so it has no segment;
the rules still route its alert) and that is in review for its size (``size_invalid``). Any other blank
segment fails.

Fail closed: a missing file, a missing header or column, an unreadable number or a missing config key is a
FAIL naming it, never a pass and never a crash. Checks that need an output that wasn't given are listed as
not applicable.

Checks 10-14 (2026-12-30, from the demo feedback) cover the mock messages, "Other" by its free text (the
keyword lists are read from the config and matched here again), domain routes, the high-fit signals
leaving out accounts with an alert in the same run (high-intent, adoption, and stated need with ``--inbound``),
and (only with ``--require-needs``, as in the demo) a stated need on every request. Check 1 accepts a round-
robin AE (one who covers the account's segment) for an account with no current Sales owner, when the
config's ``round_robin_unowned`` is on; check 3 counts Support as an outcome; check 4 accepts a domain only
the alert's account claims, when ``route_unique_domain`` is on.

Checks 15-16 (2026-12-30, later) and the extended check 10 cover the form, lookup, plan and opportunity context:
check 10 also wants every context field in the message and one ``request_context.csv`` row per request; check 15
adds up each request's plans on its email domain from ``contact_plans.csv`` and ``contacts.csv``; check 16 works
out each account's status from ``mock_salesforce_opportunities.csv`` (an Open one first, then a Closed Won) and
the expansion rule from the config, and finds open-opportunity and Enterprise-customer accounts where they must
not be. Since 2026-12-31 a Closed Won account's expansion requests must each be in its one stated-need alert, labeled
as expansion; any other alert on such an account still fails. Without those optional data files there are no plans
to add up and no statuses to check. Check 3 also counts existing conversations and customer requests as outcomes.

Checks 17-18 (2026-12-31) cover the closed lost pause and new companies. Check 17 works out each account's pause
from the opportunities file, the mock CRM's optional manager-approved window and the segment's default (an Open
or a Closed Won comes first; a window of 0 is no pause): a paused account has no high-intent, high-fit or
adoption alert, and every mock message on it says it was closed lost recently, with the date and reason. Check 18
finds every request from a domain no account claims (well formed, not personal, no contact has the address): when
its need routes, it goes to an AE who covers the segment of the earliest such request's company size (blank: the
default segment), every request from one domain goes to the same AE, the routed row has no account, and any
stated-need alert for it names the domain. Checks 1, 4, 9 and 12 accept a new company's blank account.

Checks 19-20 (2026-12-31, later) cover the new rules, and 5, 6, 7, 13, 16 and 17 changed with them. Check 19 finds
each account's meaningful signals again from ``workspaces.csv``, ``workspace_admins.csv``, ``click_events.csv``, the
usage and the requests (matched to accounts here), and wants exactly those, with their dates, in one alert or one hold
and in ``signals.csv``. The evidence is worked out here too: each clicking admin's email, feature and date, and each
busy workspace's name and people. A missing or an extra piece fails. A hold needs a reason found here (no one clear
Sales owner, an invalid size, a duplicate identity, an open opportunity, an Enterprise customer or the closed lost
pause), it must name each one, and an account with any of them must not be alerted. Without ``--requests`` it expects no
admin_clicks, since the evaluator can't run that signal: run evaluate-v2 and the checks with the same requests.
Checks 6, 7 and 20 (rewritten later that day, when real-time high-fit alerts replaced the warm outbound list) work out
each segment's high-fit cutoff and each account's sign-ups on the as-of day: every alert is about today, says exactly
those triggers and people, and no such sign-up is missing or left out without a reason found here. Check 21 works out
which Talk to Sales requests come from small orgs (``v2.small_orgs``). The adoption parts of 5 and 9 follow the config's
``adoption_alert``.

Owner alerts (2027-01-01) changed 1, 3, 4, 9, 10 and 16. Every request in ``existing_conversations.csv`` has to be in
its account's one stated-need alert, to the one current AE, and every request in ``customer_requests.csv`` in its
account's one customer_request alert, to the one current CSM; each needs one mock message to that same person. The
owners, the opportunity's close date and the request's own words are worked out here. With no single owner there must be
no alert and no message, but an ``alert_owner_missing`` review row (not a second outcome in check 3); with one, no such
row.

Check 2 is per run: one run's files. The matcher keeps no history between runs, so separate runs (say, one
a day) are checked separately; a request repeated a month later alerts again in that later run.
"""

from __future__ import annotations

import argparse
import csv
import math
import re
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path

import yaml

CHECKS = {
    # 1: blank segment only for an invalid count in review; round robin only with no current Sales owner
    1: "every alert has its one current Sales owner (or a round-robin AE from its segment; for a customer request, its "
    "one current CSM), a segment and a reason",
    2: "no account has two alerts of the same type in one run",
    3: "every request has exactly one outcome: routed, Support, an existing conversation, the CSM, "
    "self-serve or the sales agent, or RevOps review",
    4: "every stated-need or customer-request alert comes from a known contact of its account, a domain only that "
    "account claims, or a new company",
    5: "no adoption alert was sent while the config has it off, or below its segment's threshold",
    6: "every high-fit alert is about a sign-up today, one alert per account, to its one current Sales owner",
    7: "every high-fit alert names exactly today's triggers and people: a high-fit contact, or a new user or workspace "
    "at a high-fit account in a segment that alerts on them",
    8: "every account whose AE covers another segment is in review",
    9: "every expected alert is present: also the AE's for each request on an open opportunity and the CSM's for each "
    "customer request, or a RevOps row when there is no single owner to alert",
    10: "every request routed to an AE, or alerted to its account's AE or CSM, has one mock message (email and Slack, "
    "not sent) to that person, with its need, requester and account; no other request has one",
    11: "every request whose only need is Other goes where its text points: sales-facing to an AE, support to "
    "Support, unclear to RevOps",
    12: "every routed request goes to its known contact's account, the one account that claims its domain, or (a new "
    "company) no account",
    13: "no account has a high-fit alert beside another alert this run",
    14: "every request names a stated need",
    15: "every request's plans on its email domain add up to the users signed up on that domain",
    16: "no account with an open opportunity is routed, and its one alert, to its AE, says so; an Enterprise customer "
    "is routed only for an expansion request, with an alert labeled as expansion; its other requests alert the CSM; "
    "each alert is in the request's words",
    17: "no account closed lost recently has a high-intent, high-fit or adoption alert, and every mock "
    "message on one says so, with the date and reason; every pause window with no manager approval is in review",
    18: "every new company (a domain no account claims) goes to an AE of the segment its earliest request's company "
    "size gives, the same AE for every request from that domain, with no account",
    19: "every high-intent signal in the data is in its account's one alert, or held for a reason the data shows, with "
    "its dates and evidence; no alert or hold names a signal or evidence the data doesn't show",
    20: "every high-fit sign-up today has an alert, or no alert for a reason the data shows",
    21: "every Talk to Sales request from an org under the small-org limit went to self-serve or the sales agent, not "
    "a rep, and no other request did",
}
# checks that need an optional output (or flag)
NEEDS = {3: "requests", 4: "inbound", 7: "high_fit", 10: "inbound", 11: "inbound", 12: "inbound", 13: "high_fit"}
NEEDS[6] = "high_fit"
NEEDS[21] = "inbound"
NEEDS[14] = "require_needs"
NEEDS[15] = NEEDS[16] = "inbound"
NEEDS[18] = "inbound"
NEEDS[20] = "high_fit"
CONTEXT_FIELDS = [  # request_context.csv: what the message must also say, when not blank
    "request_type",
    "role",
    "company_size",
    "number_of_users",
    "help_topic",
    "anything_else",
    "job_title",
    "department",
    "industry",
    "country",
    "linkedin_url",
    "company_website",
]
PAUSE_COLUMN = "closed_lost_pause_days"  # optional in mock_salesforce_accounts.csv (2026-12-31)
PAUSE_APPROVED_COLUMN = "closed_lost_pause_approved"  # optional too: yes, or the window doesn't count
MESSAGE_LABELS = [
    "Why you:",
    "Need:",
    "Requester:",
    "Form answers:",
    "Company:",
    "Usage:",
    "Plans on this domain:",
    "Last closed lost:",
]
_WORKSPACE_FACT = re.compile(r"(?:^|, )([^,]+) \(([0-9][0-9,]*) people\)")
_CLICK_FACT = re.compile(r"admin (\S+) clicked ([^;]+)")
_SPREAD_FACT = re.compile(r"(\S+@\S+) in ([^,;]+) on (\d{4}-\d\d-\d\d)")
_MOVE_FACT = re.compile(r"(\S+@\S+) signed up on (\d{4}-\d\d-\d\d), moved from ([^,;()]+) \(")
_DIP_FACT = re.compile(r"([^,;:]+) words down (\d+)% from ([\d,]+) to ([\d,]+)")
SIGNALS = ("admin_clicks", "workspaces", "adoption_spread", "champion_move", "usage_dip")
_PLAN_PART = re.compile(r"(.+) - ([0-9][0-9,]*) users?")
HELD = {"adoption_alert_held", "possible_adoption_held"}
SIGNAL = "meaningful_signal"
SIGNAL_HELD = {"signal_alert_held", "possible_signal_held"}
MISMATCH = "owner_segment_mismatch"
CUSTOMER = "customer_request"  # the CSM's alert (2027-01-01)
NO_OWNER = "alert_owner_missing"
NOT_OUTCOMES = {MISMATCH, NO_OWNER}  # review rows about an account, beside each request's own outcome


class InputProblem(Exception):
    """A missing or unreadable input: the run fails closed."""


def _table(folder: Path, name: str, columns: list[str]) -> list[dict]:
    path = folder / name
    if not path.is_file():
        raise InputProblem(f"{path}: missing")
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header:
            raise InputProblem(f"{path}: no header")
        absent = [c for c in columns if c not in header]
        if absent:
            raise InputProblem(f"{path}: missing column(s) {', '.join(absent)}")
        return [dict(zip(header, row, strict=False)) for row in reader]


def _whole(value: str, what: str) -> int:
    text = value.strip()
    if not (text.isascii() and text.isdigit()):
        raise InputProblem(f"{what}: {value!r} is not a whole number")
    return int(text)


class Config:
    """The few config values the checks need, read straight from the YAML (not through settings.py)."""

    def __init__(self, path: Path):
        if not path.is_file():
            raise InputProblem(f"{path}: missing")
        try:
            v2 = yaml.safe_load(path.read_text())["v2"]
            self.as_of = date.fromisoformat(str(v2["as_of"]))
            self.segments = []
            for g in v2["segments"]:
                a, m = g["adoption"], _signal_rules(g["meaningful_signal"])
                self.segments.append(
                    {
                        "label": g["label"],
                        "min": int(g["min"]),
                        "max": None if g["max"] is None else int(g["max"]),
                        "share": Fraction(str(a["share"])),
                        "floor": int(a["floor"]),
                        "cap": int(a["cap"]),
                        "needs": set(g["stated_need_alerts"]),
                        "high_fit": Fraction(str(g["high_fit"]["account_share"])),
                        "any_signup": _flag(g["high_fit"], "account_signups"),
                        "pause": _whole(str(g["closed_lost_pause_days"]), "closed_lost_pause_days"),
                        **m,
                    }
                )
            self.default = v2["missing_employee_segment"]
            self.invalid_cap = int(v2["invalid_count_rules"]["adoption"]["cap"])
            self.invalid_signals = _signal_rules(v2["invalid_count_rules"]["meaningful_signal"])
            self.adoption_on = _flag(v2, "adoption_alert")
            self.active_days = _whole(str(v2["active_window_days"]), "active_window_days")
            self.daily_days = _whole(str(v2["daily_active_min_days"]), "daily_active_min_days")
            self.week_days = _whole(str(v2["wow_interval_days"]), "wow_interval_days")
            self.titles = [" ".join(str(w).split()).casefold() for w in v2["high_fit_contact_titles"]]
            small = v2["small_orgs"] or {"segment": "", "under_employees": 0}
            self.small_segment, self.small_under = small["segment"], int(small["under_employees"])
            self.invalid_needs = set(v2["invalid_count_rules"]["stated_need_alerts"])
            self.need_list = {n.casefold(): n for n in v2["stated_need_list"]}
            self.other = v2["stated_need_other"]
            self.route_unique_domain = _flag(v2, "route_unique_domain")
            self.round_robin = _flag(v2, "round_robin_unowned")
            words = v2["other_need_keywords"]
            self.sales_words = [" ".join(str(w).split()).casefold() for w in words["sales"]]
            self.support_words = [" ".join(str(w).split()).casefold() for w in words["support"]]
            self.expansion_topics = {str(x) for x in v2["expansion_help_topics"]}
            self.expansion_words = [" ".join(str(w).split()).casefold() for w in v2["expansion_keywords"]]
            self.plan_names = [str(x) for x in v2["plan_names"]]
            self.invalid_pause = _whole(
                str(v2["invalid_count_rules"]["closed_lost_pause_days"]), "closed_lost_pause_days"
            )
            self.route_new_company = _flag(v2, "route_new_company")
            self.personal = {str(d).strip().lower() for d in yaml.safe_load(path.read_text())["personal_domains"]}
        except (KeyError, TypeError, ValueError) as exc:
            raise InputProblem(f"{path}: can't read v2 setting {exc}") from exc
        self.by_label = {g["label"]: g for g in self.segments}
        if self.default not in self.by_label:
            raise InputProblem(f"{path}: missing_employee_segment {self.default!r} is not a segment")

    def segment(self, employee_count: str) -> dict | None:
        """The account's segment worked out here; None for an invalid count."""
        text = employee_count.strip()
        if not text:
            return self.by_label[self.default]
        if not (text.isascii() and text.isdigit()) or int(text) < 1:
            return None
        n = int(text)
        return next((g for g in self.segments if g["min"] <= n and (g["max"] is None or n <= g["max"])), None)

    def pause_days(self, employee_count: str) -> int:
        g = self.segment(employee_count)
        return self.invalid_pause if g is None else g["pause"]

    def threshold(self, employee_count: str) -> int:
        g = self.segment(employee_count)
        text = employee_count.strip()
        if g is None:
            return self.invalid_cap
        if not text:
            return g["floor"]
        return min(max(math.ceil(g["share"] * int(text)), g["floor"]), g["cap"])

    def size_segment(self, company_size: str) -> dict | None:
        """The segment a form company_size option gives, worked out here: its low end ("51-99" -> 51); blank: the
        default segment."""
        low = company_size.strip().rstrip("+").partition("-")[0]
        return self.segment(low)

    def small(self, employees: str) -> bool:
        """A valid count in the small-org segment, under its limit."""
        g = self.segment(employees)
        return (
            bool(employees.strip())
            and g is not None
            and g["label"] == self.small_segment
            and (int(employees) < self.small_under)
        )

    def small_option(self, company_size: str) -> bool:
        """The same for a form option, by its high end ("51-99" -> 99)."""
        low, _, high = company_size.strip().rstrip("+").partition("-")
        return self.small(high or low)

    def alert_needs(self, employee_count: str) -> set[str]:
        g = self.segment(employee_count)
        return self.invalid_needs if g is None else g["needs"]


def _signal_rules(raw: dict) -> dict:
    clicks, spaces = raw["admin_clicks"], raw["workspaces"]
    return {
        "click_days": int(clicks["window_days"]),
        "features": {str(f).casefold(): str(f) for f in clicks["features"]},
        "min_workspaces": int(spaces["min_workspaces"]),
        "min_people": int(spaces["min_active_people"]),
        "spread_days": int(raw["adoption_spread"]["window_days"]),
        "spread_people": int(raw["adoption_spread"]["min_new_people"]),
        "move_days": int(raw["champion_move"]["window_days"]),
        "drop": Fraction(str(raw["usage_dip"]["min_drop"])),
        "dip_people": int(raw["usage_dip"]["min_active_people"]),
    }


def _flag(v2: dict, key: str) -> bool:
    value = v2[key]
    if not isinstance(value, bool):
        raise ValueError(f"{key}: {value!r} is not true or false")
    return value


def _other_kind(text: str, cfg: Config) -> str:
    """ "sales", "support" or "unclear" for the free text behind Other, worked out here from the keyword lists:
    whole words or phrases, ignoring case; one list only decides."""
    folded = " ".join(text.split()).casefold()

    def hit(words: list[str]) -> bool:
        return any(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", folded) for w in words)

    sales, support = hit(cfg.sales_words), hit(cfg.support_words)
    return "sales" if sales and not support else "support" if support and not sales else "unclear"


def _whole_word(words: list[str], text: str) -> str:
    folded = " ".join(text.split()).casefold()
    return next((w for w in words if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", folded)), "")


def _ids(row: dict) -> list[str]:
    return [x for x in row["request_id"].split(";") if x]


def _optional(folder: Path, name: str, columns: list[str]) -> list[dict] | None:
    """An optional data file (written with --demo only): None when it isn't there."""
    return _table(folder, name, columns) if (folder / name).exists() else None


_LABEL = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
_ADDRESS = re.compile(rf"[a-z0-9_%+-]+(\.[a-z0-9_%+-]+)*@{_LABEL}(\.{_LABEL})*\.[a-z]{{2,}}")  # written here again


def _new_companies(requests: dict, contacts: dict, claims: dict, cfg: Config, as_of: date) -> dict[str, list[dict]]:
    """New-company domain -> its requests that should reach an AE, earliest first (received date, then request ID),
    worked out here: a well-formed address no contact has, received on or before as-of, on a domain that isn't
    personal and that no account claims, with a need that routes (not Other with support or unclear text, not
    only unlisted needs)."""
    known = {c["email"].strip().lower() for c in contacts.values()}
    out: dict[str, list[dict]] = defaultdict(list)
    for rid, req in requests.items():
        email = req["email"].strip().lower()
        try:
            received = date.fromisoformat(req.get("received_date", "").strip())
        except ValueError:
            continue
        if not rid or received > as_of or not _ADDRESS.fullmatch(email) or email in known:
            continue
        domain = email.rpartition("@")[2]
        if domain in cfg.personal or claims.get(domain) or cfg.small_option(req.get("company_size", "")):
            continue
        parts = [p.strip() for p in req["stated_need"].split(";") if p.strip()]
        listed = {cfg.need_list.get(p.casefold()) for p in parts} - {None, cfg.other}
        if parts and not listed:
            only_other = {p.casefold() for p in parts} == {cfg.other.casefold()}
            if not (only_other and _other_kind(req.get("other_text", ""), cfg) == "sales"):
                continue  # Support, or RevOps for an unclear need
        out[domain].append(req)
    return {d: sorted(reqs, key=lambda r: (r["received_date"].strip(), r["request_id"])) for d, reqs in out.items()}


def _size_text(req: dict) -> str:
    return req.get("company_size", "").strip() or "blank"


def _requests_by_account(
    requests: dict, contacts: dict, claims: dict, cfg: Config, as_of: date
) -> dict[str, list[str]]:
    """account -> the dates of its requests, worked out here: the sender is its known contact (one contact row with
    that address, linked to it), or no contact at all on a domain only it claims (not personal)."""
    rows: dict[str, list[str]] = defaultdict(list)
    for c in contacts.values():
        rows[c["email"].strip().lower()].append(c["account_id"].strip())
    out: dict[str, list[str]] = defaultdict(list)
    for rid, req in requests.items():
        email, received = req["email"].strip().lower(), req["received_date"].strip()
        try:
            if not rid or not _ADDRESS.fullmatch(email) or date.fromisoformat(received) > as_of:
                continue
        except ValueError:
            continue
        domain = email.rpartition("@")[2]
        if email in rows:
            linked = rows[email][0] if len(rows[email]) == 1 else ""
        else:
            sure = cfg.route_unique_domain and domain not in cfg.personal and len(claims.get(domain, ())) == 1
            linked = next(iter(claims[domain])) if sure else ""
        if linked:
            out[linked].append(received)
    return out


def _signals(
    data: Path, accounts: dict, contacts: dict, cfg: Config, as_of: date, asked: dict[str, list[str]] | None
) -> tuple[dict[str, dict[str, tuple[str, str]]], dict[str, dict[str, set[tuple]]]]:
    """(account -> {signal: (first date, last date)}, account -> {signal: its evidence}), worked out here. The evidence
    is (workspace, people) or (admin, feature, date). A signal whose files are missing isn't there, nor is admin_clicks
    when ``asked`` is None (no requests)."""
    out: dict[str, dict[str, tuple[str, str]]] = defaultdict(dict)
    facts: dict[str, dict[str, set[tuple]]] = defaultdict(lambda: defaultdict(set))
    spaces = _optional(data, "workspaces.csv", ["contact_id", "account_id", "workspace_id", "workspace_name"])
    if spaces is None:
        return out, facts
    rules = {aid: cfg.segment(a["employee_count"]) or cfg.invalid_signals for aid, a in accounts.items()}
    start = (as_of - timedelta(days=cfg.active_days - 1)).isoformat()
    until = as_of.isoformat()
    usage = [u for u in _table(data, "usage.csv", ["contact_id", "date", "words_dictated"]) if u["date"] <= until]
    used = {u["contact_id"] for u in usage if start <= u["date"]}
    people = Counter((s["account_id"], s["workspace_id"]) for s in spaces if s["contact_id"] in used)
    names = {s["workspace_id"]: s["workspace_name"].strip() for s in spaces}
    for aid, rule in rules.items():
        busy = {(names[w], n) for (a, w), n in people.items() if a == aid and n >= rule["min_people"]}
        if len(busy) >= rule["min_workspaces"]:
            out[aid]["workspaces"] = (start, until)
            facts[aid]["workspaces"] = busy

    def since(days: int) -> str:
        return (as_of - timedelta(days=days - 1)).isoformat()

    # adoption_spread and usage_dip, per workspace
    members: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for s in spaces:
        members[s["account_id"]][s["workspace_id"]].append(s["contact_id"])
    week, before = since(cfg.week_days), since(2 * cfg.week_days)
    this, prior = Counter(), Counter()
    for u in usage:
        if u["date"] >= before:
            (this if u["date"] >= week else prior)[u["contact_id"]] += int(u["words_dictated"])
    for aid, own in members.items():
        rule = rules[aid]
        first = min(own, key=lambda w: (min(contacts[c]["signup_date"] for c in own[w]), w))
        joined = {
            (contacts[c]["email"].strip(), names[w], contacts[c]["signup_date"])
            for w, cids in own.items()
            if w != first
            for c in cids
            if contacts[c]["signup_date"] >= since(rule["spread_days"])
        }
        if len(joined) >= rule["spread_people"]:
            out[aid]["adoption_spread"] = (min(d for *_, d in joined), max(d for *_, d in joined))
            facts[aid]["adoption_spread"] = joined
        for w, cids in own.items():
            then, now = sum(prior[c] for c in cids), sum(this[c] for c in cids)
            if sum(prior[c] > 0 for c in cids) >= rule["dip_people"] and Fraction(then - now, then) >= rule["drop"]:
                out[aid]["usage_dip"] = (week, until)
                facts[aid]["usage_dip"].add((names[w], then, now))
    # champion_move
    bosses = {a["contact_id"] for a in _optional(data, "workspace_admins.csv", ["contact_id"]) or []}
    dates = Counter(c for c, _ in {(u["contact_id"], u["date"]) for u in usage if u["date"] >= start})
    account_names = {aid: a.get("account_name", "") for aid, a in accounts.items()}
    for m in _optional(data, "person_moves.csv", ["old_contact_id", "new_contact_id"]) or []:
        old, new = contacts[m["old_contact_id"]], contacts[m["new_contact_id"]]
        aid = new["account_id"]
        heavy = dates[m["old_contact_id"]] >= cfg.daily_days or m["old_contact_id"] in bosses
        if heavy and new["signup_date"] >= since(rules[aid]["move_days"]):
            facts[aid]["champion_move"].add(
                (new["email"].strip(), new["signup_date"], account_names[old["account_id"]])
            )
            got = sorted(d for _, d, _ in facts[aid]["champion_move"])
            out[aid]["champion_move"] = (got[0], got[-1])
    admins = _optional(data, "workspace_admins.csv", ["contact_id"])
    clicks = _optional(data, "click_events.csv", ["contact_id", "date", "feature"])
    if admins is None or clicks is None or asked is None:
        return out, facts
    who = {a["contact_id"] for a in admins}
    days: dict[str, list[str]] = defaultdict(list)
    for c in clicks:
        aid = contacts[c["contact_id"]]["account_id"] if c["contact_id"] in contacts else ""
        if (
            aid not in rules
            or c["contact_id"] not in who
            or c["feature"].strip().casefold() not in rules[aid]["features"]
        ):
            continue
        oldest = (as_of - timedelta(days=rules[aid]["click_days"] - 1)).isoformat()
        if oldest <= c["date"] <= until and all(c["date"] > d for d in asked.get(aid, [])):
            days[aid].append(c["date"])
            admin = contacts[c["contact_id"]]["email"].strip() or c["contact_id"]
            facts[aid]["admin_clicks"].add((admin, rules[aid]["features"][c["feature"].strip().casefold()], c["date"]))
    for aid, dates in days.items():
        out[aid]["admin_clicks"] = (min(dates), max(dates))
    return out, facts


def _evidence(text: str) -> dict[str, set[tuple]]:
    """The evidence an alert, hold or signals.csv text gives, read back in the same form as ``_signals``' facts."""
    out: dict[str, set[tuple]] = {name: set() for name in SIGNALS}
    out["adoption_spread"] = set(_SPREAD_FACT.findall(text))
    out["champion_move"] = {(who, day, was.strip()) for who, day, was in _MOVE_FACT.findall(text)}
    for name, _, then, now in _DIP_FACT.findall(text):
        out["usage_dip"].add((name.strip(), int(then.replace(",", "")), int(now.replace(",", ""))))
    for admin, clicked in _CLICK_FACT.findall(text):
        for part in clicked.split(", "):
            feature, _, day = part.strip().rpartition(" on ")
            out["admin_clicks"].add((admin, feature, day))
    for part in text.split("; "):  # "...workspaces with 3+ people active <dates>: Main (71 people), Sales (12 people)"
        if " workspaces with " in part:
            for name, n in _WORKSPACE_FACT.findall(part.rpartition(": ")[2]):
                out["workspaces"].add((name, int(n.replace(",", ""))))
    return out


def _todays_signups(data: Path, contacts: dict, cfg: Config, as_of: date) -> dict[str, set[tuple[str, str]]]:
    """account -> its sign-up triggers on the as-of day, worked out here: {(trigger, the person's email)}."""
    today = as_of.isoformat()
    people: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for cid, c in contacts.items():
        if c["account_id"].strip():
            people[c["account_id"].strip()].append((c["signup_date"].strip(), cid))
    spaces: dict[tuple[str, str], list[str]] = defaultdict(list)
    for s in _optional(data, "workspaces.csv", ["contact_id", "account_id", "workspace_id"]) or []:
        spaces[(s["account_id"], s["workspace_id"])].append(s["contact_id"])
    out: dict[str, set[tuple[str, str]]] = defaultdict(set)

    def who(cid: str) -> str:
        return contacts[cid]["email"].strip() or cid

    for aid, rows in people.items():
        new = sorted(cid for day, cid in rows if day == today)
        out[aid] |= {("high_fit_contact", who(c)) for c in new if _whole_word(cfg.titles, contacts[c]["title"])}
        if new and min(day for day, _ in rows) == today:
            out[aid].add(("new_account_user", who(new[0])))
        elif new:
            for (account, _), cids in spaces.items():
                if account == aid and all(contacts[c]["signup_date"].strip() == today for c in cids):
                    out[aid].add(("new_workspace", who(min(cids))))
    return {aid: found for aid, found in out.items() if found}


def _facts_text(facts: set[tuple]) -> str:
    return ", ".join(" / ".join(str(x) for x in fact) for fact in sorted(facts))


def _shows(found: bool) -> str:
    return "shows it" if found else "doesn't show it"


def run_checks(args: argparse.Namespace) -> tuple[dict[int, list[str]], list[int]]:
    """({check: failures}, checks not applicable). Raises InputProblem on a missing or unreadable input."""
    cfg = Config(args.config)
    as_of = args.as_of or cfg.as_of
    data, ev = args.data, args.evaluate
    accounts = {
        a["account_id"]: a for a in _table(data, "accounts.csv", ["account_id", "account_name", "employee_count"])
    }
    contact_columns = ["contact_id", "account_id", "email", "title", "signup_date"]
    contacts = {c["contact_id"]: c for c in _table(data, "contacts.csv", contact_columns)}
    owner_segment = {o["owner_id"]: o["segment"] for o in _table(data, "owners.csv", ["owner_id", "segment"])}
    current: dict[str, set[str]] = defaultdict(set)
    current_csm: dict[str, set[str]] = defaultdict(set)
    for a in _table(data, "owner_assignments.csv", ["account_id", "owner_id", "role", "start_date", "end_date"]):
        start = date.fromisoformat(a["start_date"])
        end = date.fromisoformat(a["end_date"]) if a["end_date"].strip() else None
        if a["role"] in ("sales", "cs") and start <= as_of and (end is None or end >= as_of):
            (current if a["role"] == "sales" else current_csm)[a["account_id"]].add(a["owner_id"])

    opportunities = _optional(data, "mock_salesforce_opportunities.csv", ["account_id", "outcome", "close_date"])
    plans_rows = _optional(data, "contact_plans.csv", ["contact_id", "plan"])
    status: dict[str, str] = {}  # worked out here: "open" first, then "won"; others are absent
    for o in opportunities or []:
        if o["outcome"] == "Open":
            status[o["account_id"]] = "open"
        elif o["outcome"] == "Closed Won":
            status.setdefault(o["account_id"], "won")
        elif o["outcome"] != "Closed Lost":
            raise InputProblem(f"mock_salesforce_opportunities.csv: outcome {o['outcome']!r}")
    deal: dict[str, str] = {}  # the date behind the status: the soonest open close, or the latest Closed Won
    for aid, state in status.items():
        outcome, pick = ("Open", min) if state == "open" else ("Closed Won", max)
        deal[aid] = pick(o["close_date"] for o in opportunities if (o["account_id"], o["outcome"]) == (aid, outcome))
    last_lost: dict[str, str] = {}
    for o in sorted(opportunities or [], key=lambda o: o.get("close_date", "")):
        if o["outcome"] == "Closed Lost":
            last_lost[o["account_id"]] = f"{o['close_date']}, {o.get('loss_reason', '').strip()}"
    # 17. the closed lost pause, worked out here: account -> "date, reason" while paused
    windows: dict[str, int] = {}
    unapproved: set[str] = set()
    for c in _table(data, "mock_salesforce_accounts.csv", ["account_id"]):
        text = c.get(PAUSE_COLUMN, "").strip()
        if not text:
            continue
        days = _whole(text, f"mock_salesforce_accounts.csv {c['account_id']} {PAUSE_COLUMN}")
        if c.get(PAUSE_APPROVED_COLUMN, "").strip() == "yes":
            windows[c["account_id"]] = days
        else:  # no manager approval: the segment's default, and a review row
            unapproved.add(c["account_id"])
    paused: dict[str, str] = {}
    for aid, text in last_lost.items():
        window = windows.get(aid, cfg.pause_days(accounts[aid]["employee_count"]))
        days = (as_of - date.fromisoformat(text.partition(",")[0])).days
        if aid not in status and window > 0 and 0 <= days <= window:
            paused[aid] = text

    alerts = _table(ev, "alerts.csv", ["account_id", "alert", "owner_id", "segment", "reason"])
    review = _table(ev, "review_queue.csv", ["subject", "reason_code"])
    metrics = {m["account_id"]: m for m in _table(ev, "account_metrics.csv", ["account_id", "daily_contacts_window"])}
    daily: dict[str, int | None] = {}  # None: untrusted (duplicate identity)
    for aid, m in metrics.items():
        value = m["daily_contacts_window"]
        daily[aid] = None if value == "untrusted" else _whole(value, f"account_metrics.csv {aid} daily_contacts_window")

    requests: dict[str, dict] = {}
    routed: list[dict] = []
    in_review: list[dict] = []
    need_alerts: list[dict] = []
    if args.requests:
        wanted = ["request_id", "received_date", "email", "stated_need"]
        for r in _table(args.requests.parent, args.requests.name, wanted):
            requests.setdefault(r["request_id"].strip(), r)  # a replayed row is the same request
    if args.inbound:
        routed = _table(args.inbound, "routed.csv", ["request_id", "email", "contact_id", "account_id", "owner_id"])
        in_review = _table(args.inbound, "inbound_review.csv", ["request_id", "reason_code", "candidate_accounts"])
        need_alerts = _table(
            args.inbound,
            "alerts.csv",
            ["alert_type", "account_id", "owner_id", "segment", "stated_needs", "request_ids", "reason"],
        )
        support = _table(args.inbound, "support.csv", ["request_id"])
        owned_columns = ["request_id", "email", "contact_id", "account_id"]
        existing = _table(args.inbound, "existing_conversations.csv", [*owned_columns, "owner_id"])
        customer = _table(args.inbound, "customer_requests.csv", [*owned_columns, "cs_owner_id"])
        context = _table(
            args.inbound,
            "request_context.csv",
            ["request_id", "email", "account_id", "plans_on_domain", "last_closed_lost", *CONTEXT_FIELDS],
        )
        messages = _table(
            args.inbound, "mock_messages.csv", ["request_id", "owner_id", "account_id", "channels", "sent", "message"]
        )
    else:
        support, messages, existing, customer, context = [], [], [], [], []
    claims: dict[str, set[str]] = defaultdict(set)  # normalized domain -> accounts claiming it
    for d in _table(data, "account_domains.csv", ["account_id", "domain"]):
        claims[d["domain"].strip().lower()].add(d["account_id"])
    fit_rows: list[dict] = []
    not_alerted: set[str] = set()
    if args.high_fit:
        wanted = ["account_id", "alert", "owner_id", "segment", "high_fit_account", "triggers", "signup_date", "people"]
        fit_rows = _table(args.high_fit, "high_fit_alerts.csv", [*wanted, "reason"])
        not_alerted = {r["account_id"] for r in _table(args.high_fit, "not_alerted.csv", ["account_id", "reason"])}
    self_serve: list[dict] = []
    if args.inbound:
        self_serve = _table(args.inbound, "self_serve.csv", ["request_id", "account_id", "handled_by"])

    fails: dict[int, list[str]] = defaultdict(list)
    new_companies = _new_companies(requests, contacts, claims, cfg, as_of)  # 18: domain -> its requests, in order
    size_review = {r["subject"] for r in review if r["reason_code"] == "size_invalid"}
    every_alert = [(a["account_id"], a["alert"], a) for a in alerts] + [
        (a["account_id"], a["alert_type"], a) for a in need_alerts
    ]

    # 1. one current owner, a segment, a reason (a new company's alert, with no account, is check 18's)
    for aid, kind, a in every_alert:
        if not aid and a.get("new_company_domain", "").strip():
            if not a["reason"].strip():
                fails[1].append(f"new company {a['new_company_domain']} ({kind}): no reason")
            continue
        to_csm = kind == CUSTOMER
        role = "CSM" if to_csm else "Sales owner"
        owners = sorted((current_csm if to_csm else current).get(aid, set()))
        g_here = cfg.segment(accounts[aid]["employee_count"]) if aid in accounts else None
        # A mock round-robin AE (2026-12-30), but never on an open opportunity: that alert is for the AE who has it.
        if not owners and cfg.round_robin and kind == "stated_need" and status.get(aid) != "open":
            covers = owner_segment.get(a["owner_id"], "")
            if g_here is None or covers != g_here["label"]:
                fails[1].append(
                    f"{aid} ({kind}): no current Sales owner; round-robin AE {a['owner_id'] or 'nobody'} covers "
                    f"{covers or 'no segment'}, not {g_here['label'] if g_here else 'a segment'}"
                )
        elif len(owners) != 1:
            fails[1].append(f"{aid} ({kind}): {len(owners)} current {role}s on {as_of}, not one")
        elif a["owner_id"] != owners[0]:
            fails[1].append(f"{aid} ({kind}): sent to {a['owner_id'] or 'nobody'}; its current {role} is {owners[0]}")
        if aid not in accounts:
            fails[1].append(f"{aid} ({kind}): not an account in accounts.csv")
        else:
            g = cfg.segment(accounts[aid]["employee_count"])
            if not a["segment"].strip():
                # The one allowed blank: an invalid count has no segment, and the rules still route its alert,
                # but only while the account is in review for its size.
                if g is not None:
                    fails[1].append(f"{aid} ({kind}): no segment")
                elif aid not in size_review:
                    fails[1].append(f"{aid} ({kind}): no segment, and not in review for its size (size_invalid)")
            elif g is None or a["segment"] != g["label"]:
                fails[1].append(f"{aid} ({kind}): segment {a['segment']!r}, expected {g['label'] if g else 'none'}")
        if not a["reason"].strip():
            fails[1].append(f"{aid} ({kind}): no reason")

    # 2. one alert of each type per account, per run
    keys = Counter((aid or "new company " + a.get("new_company_domain", ""), kind) for aid, kind, a in every_alert)
    for (aid, kind), n in sorted(keys.items()):
        if n > 1:
            fails[2].append(f"{aid}: {n} {kind} alerts in one run")

    # 3. exactly one outcome per request
    if args.requests or args.inbound:
        routed_n = Counter(r["request_id"] for r in routed)
        review_n = Counter(r["request_id"] for r in in_review if r["reason_code"] not in NOT_OUTCOMES)
        support_n = Counter(r["request_id"] for r in support + existing + customer + self_serve)  # 2026-12-30: one each
        for rid in sorted(set(requests) | set(routed_n) | set(review_n) | set(support_n)):
            r, v, sup = routed_n[rid], review_n[rid], support_n[rid]
            if rid not in requests:
                fails[3].append(f"{rid}: an outcome for a request that isn't in the requests file")
            elif sup and (r or v or sup > 1):
                fails[3].append(
                    f"{rid}: sent to Support, self-serve, an existing conversation or the CSM, and also "
                    f"{'routed' if r else 'in review' if v else 'one of those again'}"
                )
            elif sup:
                continue
            elif r and v:
                fails[3].append(f"{rid}: routed and in review")
            elif r > 1:
                fails[3].append(f"{rid}: routed {r} times")
            elif v > 1:
                fails[3].append(f"{rid}: in review {v} times")
            elif not r and not v:
                fails[3].append(f"{rid}: no outcome (neither routed nor in review)")

    def identity_problem(r: dict, aid: str) -> str:
        """Why routed row ``r`` isn't from a known contact of ``aid`` nor a domain only ``aid`` claims; "" if fine."""
        email = r["email"].strip().lower()
        if not aid and not r["contact_id"].strip():  # 2026-12-31: a new company, checked in full by check 18
            domain = email.rpartition("@")[2]
            if not cfg.route_new_company:
                return "no account (new-company routing is off in the config)"
            if domain not in new_companies:
                return f"no account, but {domain} is not a new company's domain"
            return ""
        if r["contact_id"].strip():
            c = contacts.get(r["contact_id"])
            if c is None or c["account_id"] != aid:
                return f"contact {r['contact_id']} is not a known contact of {aid}"
            if c["email"].strip().lower() != email:
                return f"sender isn't {r['contact_id']}'s address"
            return ""
        domain = email.rpartition("@")[2]
        owners_of = sorted(claims.get(domain, set()))
        if any(c["email"].strip().lower() == email for c in contacts.values()):
            return f"no contact named, but {email} is a contact's address"
        if not cfg.route_unique_domain:
            return f"no known contact (domain routing is off in the config); domain {domain}"
        if domain in cfg.personal:
            return f"no known contact, and {domain} is a personal mail domain"
        if owners_of != [aid]:
            claimed = ", ".join(owners_of) or "no account"
            return f"no known contact, and domain {domain} is claimed by {claimed}, not {aid} alone"
        return ""

    # 4. every request behind an alert: a known contact of that account, or a domain only it claims
    routed_by_id = {r["request_id"]: r for r in routed}
    with_ae = {**{r["request_id"]: r for r in existing}, **routed_by_id}
    with_csm = {r["request_id"]: r for r in customer}
    for a in need_alerts:
        for rid in [x for x in a["request_ids"].split(";") if x]:
            r = (with_csm if a["alert_type"] == CUSTOMER else with_ae).get(rid)
            if r is None:
                never = (
                    "not a customer request" if a["alert_type"] == CUSTOMER else "never routed, nor already with an AE"
                )
                fails[4].append(f"{rid} (alert on {a['account_id']}): {never}")
            elif why := identity_problem(r, a["account_id"]):
                fails[4].append(f"{rid} (alert on {a['account_id']}): {why}")

    # 12. every routed request: its known contact's account, or the one account claiming its domain
    for r in routed:
        if why := identity_problem(r, r["account_id"]):
            fails[12].append(f"{r['request_id']} (routed to {r['account_id']}): {why}")

    # 5. adoption alerts at or above the threshold
    alerted = {a["account_id"] for a in alerts if a["alert"] == "adoption"}
    signal_alerted = {a["account_id"] for a in alerts if a["alert"] == SIGNAL}
    for aid in sorted(alerted):
        if not cfg.adoption_on:
            fails[5].append(f"{aid}: an adoption alert, but adoption_alert is off in the config")
        if aid not in accounts or aid not in daily:
            fails[5].append(f"{aid}: no account or metrics row to check the threshold against")
            continue
        need, n = cfg.threshold(accounts[aid]["employee_count"]), daily[aid]
        if n is None or n < need:
            fails[5].append(f"{aid}: {'untrusted' if n is None else n} daily users, below its threshold {need}")

    for aid, kind, _ in every_alert:
        if kind not in ("adoption", SIGNAL, "stated_need", CUSTOMER):
            fails[1].append(f"{aid}: alert type {kind!r}")

    # 6. high-fit alerts: today's sign-ups only, one per account, to its one current owner
    for aid, n in Counter(r["account_id"] for r in fit_rows).items():
        if n > 1:
            fails[6].append(f"{aid}: {n} high-fit alerts in one run")
    for r in fit_rows:
        aid, owners = r["account_id"], sorted(current.get(r["account_id"], set()))
        if r["alert"] != "high_fit_signal":
            fails[6].append(f"{aid}: alert type {r['alert']!r}")
        if r["signup_date"] != as_of.isoformat():
            fails[6].append(f"{aid}: about a sign-up on {r['signup_date']}, not today ({as_of})")
        if owners != [r["owner_id"]]:
            fails[6].append(f"{aid}: sent to {r['owner_id'] or 'nobody'}; its current Sales owners: {owners}")
        if not r["reason"].strip():
            fails[6].append(f"{aid}: no reason")

    # 7. what each high-fit alert says
    # High-fit and new sign-ups, worked out here (2026-12-31): each segment's cutoff is the size of the last account in
    # its top share of valid counts, rounded up.
    ranked: dict[str, list[int]] = defaultdict(list)
    for account in accounts.values():
        text = account["employee_count"].strip()
        g = cfg.segment(text)
        if text and g is not None:
            ranked[g["label"]].append(int(text))
    cutoffs = {
        label: sorted(sizes, reverse=True)[math.ceil(cfg.by_label[label]["high_fit"] * len(sizes)) - 1]
        for label, sizes in ranked.items()
    }
    signups = _todays_signups(data, contacts, cfg, as_of) if args.high_fit else {}
    wanted_fit: dict[str, set[tuple[str, str]]] = {}  # what should alert today, before any reason not to
    seen_fit: dict[str, set[tuple[str, str]]] = {}  # with the upper market's quiet sign-ups too
    fits: dict[str, bool] = {}
    for aid, found in signups.items():
        text = accounts[aid]["employee_count"].strip()
        g = cfg.segment(text)
        fits[aid] = bool(text) and g is not None and int(text) >= cutoffs[g["label"]]
        seen = {t for t in found if fits[aid] or t[0] == "high_fit_contact"}
        loud = {t for t in seen if t[0] == "high_fit_contact" or (g is not None and g["any_signup"])}
        if seen:
            seen_fit[aid] = seen
        if loud:
            wanted_fit[aid] = loud
    for r in fit_rows:
        aid, want = r["account_id"], wanted_fit.get(r["account_id"], set())
        if not want:
            fails[7].append(f"{aid}: nothing in today's sign-ups makes a high-fit alert")
            continue
        if set(r["triggers"].split(";")) != {t for t, _ in want}:
            fails[7].append(f"{aid}: triggers {r['triggers']}, expected {sorted({t for t, _ in want})}")
        got = {p.partition(",")[0].strip() for p in r["people"].split("; ")}
        if got != {who for _, who in want}:
            fails[7].append(f"{aid}: names {sorted(got)}, expected {sorted({who for _, who in want})}")
        if r["high_fit_account"] != ("yes" if fits[aid] else "no"):
            fails[7].append(f"{aid}: high_fit_account {r['high_fit_account']!r}, expected {fits[aid]}")
        g = cfg.segment(accounts[aid]["employee_count"])
        if r["segment"] != (g["label"] if g else ""):
            fails[7].append(f"{aid}: segment {r['segment']!r}, expected {g['label'] if g else 'none'}")

    # 8. every account whose one current AE covers another segment is in review (and, for routed requests,
    # in inbound review)
    flagged = {r["subject"] for r in review if r["reason_code"] == MISMATCH}
    inbound_flagged = {r["candidate_accounts"] for r in in_review if r["reason_code"] == MISMATCH}
    routed_accounts = {r["account_id"] for r in routed}
    for aid, account in sorted(accounts.items()):
        g, owners = cfg.segment(account["employee_count"]), sorted(current.get(aid, set()))
        if g is None or len(owners) != 1 or owner_segment.get(owners[0]) == g["label"]:
            continue
        why = f"{aid} is {g['label']} but {owners[0]} covers {owner_segment.get(owners[0]) or 'no segment'}"
        if aid not in flagged:
            fails[8].append(f"{why}: no owner_segment_mismatch row in review_queue.csv")
        if aid in routed_accounts and aid not in inbound_flagged:
            fails[8].append(f"{why}: no owner_segment_mismatch row in inbound_review.csv")

    # 9. completeness: every expected alert is there (or held in review), so empty files can't pass
    held = {r["subject"] for r in review if r["reason_code"] in HELD}
    for aid, account in sorted(accounts.items()):
        need = cfg.threshold(account["employee_count"])
        n = daily.get(aid)
        if cfg.adoption_on and n is not None and n >= need and aid not in alerted and aid not in held:
            fails[9].append(f"{aid}: {n} daily users, at or above its threshold {need}, but no adoption alert or hold")
    alert_ids: dict[str, set[str]] = defaultdict(set)  # account -> the requests in its stated-need alert
    csm_ids: dict[str, set[str]] = defaultdict(set)  # and in its customer_request one
    for a in need_alerts:
        (csm_ids if a["alert_type"] == CUSTOMER else alert_ids)[a["account_id"]] |= set(a["request_ids"].split(";"))
    for r in routed:
        req, aid = requests.get(r["request_id"]), r["account_id"]
        if req is None or aid not in accounts or status.get(aid) == "won":  # an Enterprise customer: check 16
            continue
        parts = [p.strip() for p in req["stated_need"].split(";") if p.strip()]
        listed = {cfg.need_list.get(p.casefold()) for p in parts} - {None, cfg.other}
        wanted = sorted(listed & cfg.alert_needs(accounts[aid]["employee_count"]))
        if wanted and r["request_id"] not in alert_ids[aid]:
            fails[9].append(f"{r['request_id']} on {aid}: asked for {', '.join(wanted)}, but no stated-need alert")
    # Owner alerts: whoever already has the account hears about every request on it, or RevOps does.
    nobody = {(r["candidate_accounts"], x) for r in in_review if r["reason_code"] == NO_OWNER for x in _ids(r)}
    tell: dict[str, tuple[str, dict]] = {}  # request -> (the one person to tell, its row), for check 10
    for rows, ids, owners_of, who in (
        (existing, alert_ids, current, "AE"),
        (customer, csm_ids, current_csm, "CSM"),
    ):
        for x in rows:
            rid, aid = x["request_id"], x["account_id"]
            owners = sorted(owners_of.get(aid, set()))
            if len(owners) == 1:
                tell[rid] = (owners[0], x)
                if rid not in ids[aid]:
                    fails[9].append(f"{rid} on {aid}: no alert to its {who}, {owners[0]}")
                if (aid, rid) in nobody:
                    fails[9].append(f"{rid} on {aid}: an {NO_OWNER} row, but {owners[0]} is its one current {who}")
            elif (aid, rid) not in nobody:
                fails[9].append(f"{rid} on {aid}: {len(owners)} current {who}s and no {NO_OWNER} row for RevOps")
            nobody.discard((aid, rid))
    for aid, rid in sorted(nobody):
        fails[9].append(f"{rid} on {aid}: an {NO_OWNER} row, but the request isn't with the account's AE or CSM")

    # 10. one mock message per routed request and per owner alert's request, never sent, with everything they need; one
    # context row each
    context_by_id: dict[str, dict] = {}
    for c in context:
        if c["request_id"] in context_by_id:
            fails[10].append(f"{c['request_id']}: two rows in request_context.csv")
        context_by_id[c["request_id"]] = c
    if args.inbound:
        for rid in sorted(set(requests) - set(context_by_id)):
            fails[10].append(f"{rid}: no row in request_context.csv")
        for rid, c in sorted(context_by_id.items()):
            aid = c["account_id"].strip()
            want = last_lost.get(aid, "none") if aid else "not available"
            if c["last_closed_lost"] != want:
                fails[10].append(f"{rid}: last closed lost {c['last_closed_lost']!r}, expected {want!r}")
    by_request = defaultdict(list)
    for m in messages:
        by_request[m["request_id"]].append(m)
    routed_ids = {r["request_id"] for r in routed}
    for rid in sorted(set(by_request) - routed_ids - set(tell)):
        fails[10].append(f"{rid}: a mock message, but the request was not routed, and no owner was to be alerted")
    for r in routed + [{**x, "owner_id": owner} for owner, x in tell.values()]:
        rid, got = r["request_id"], by_request.get(r["request_id"], [])
        if len(got) != 1:
            fails[10].append(f"{rid}: {len(got) or 'no'} mock message{'s' if len(got) > 1 else ''}, not one")
            continue
        m, req = got[0], requests.get(rid, {})
        if (m["owner_id"], m["account_id"]) != (r["owner_id"], r["account_id"]):
            fails[10].append(f"{rid}: message for {m['owner_id']} on {m['account_id']}, not {r['owner_id']}")
        if m["channels"] != "email; Slack" or m["sent"] != "no":
            fails[10].append(f"{rid}: channels {m['channels']!r}, sent {m['sent']!r}; expected email; Slack, not sent")
        text = m["message"]
        wanted = [
            "Mock, not sent",
            r["owner_id"],
            r["email"].strip().lower(),
            *MESSAGE_LABELS,
            "signed up",
            "active in",
        ]
        wanted += [req.get("requester_name", "").strip()]
        row = context_by_id.get(rid, {})
        wanted += [row.get(k, "").strip() for k in [*CONTEXT_FIELDS, "plans_on_domain", "last_closed_lost"]]
        missing = [w for w in wanted if w and w not in text]
        if missing:
            fails[10].append(f"{rid}: the message doesn't say {', '.join(repr(w) for w in missing)}")

    # 11. "Other" alone, by its free text
    in_support = {r["request_id"] for r in support}
    unclear_review = {r["request_id"] for r in in_review if r["reason_code"] == "need_unclear"}
    for rid, req in sorted(requests.items()):
        parts = [p.strip().casefold() for p in req["stated_need"].split(";") if p.strip()]
        if rid in {r["request_id"] for r in self_serve}:
            continue  # a small org: check 21 covers it
        if not parts or set(parts) != {cfg.other.casefold()}:
            if rid in in_support:
                fails[11].append(f"{rid}: sent to Support, but its need isn't Other alone")
            continue
        kind = _other_kind(req.get("other_text", ""), cfg)
        if kind == "support" and rid not in in_support:
            fails[11].append(f"{rid}: Other with support text, not sent to Support")
        elif kind == "sales" and (rid in in_support or rid in unclear_review):
            fails[11].append(
                f"{rid}: Other with sales-facing text, sent to {'Support' if rid in in_support else 'RevOps'}"
            )
        elif kind == "unclear" and (rid in in_support or rid in routed_ids):
            fails[11].append(f"{rid}: Other with unclear text, {'sent to Support' if rid in in_support else 'routed'}")

    # 13. one alert at a time: no high-fit alert beside a high-intent, adoption or stated-need one
    need_alerted = {a["account_id"] for a in need_alerts if a["alert_type"] == "stated_need"}
    for row in fit_rows:
        for name, others in (("adoption", alerted), ("high-intent", signal_alerted), ("stated-need", need_alerted)):
            if row["account_id"] in others:
                fails[13].append(f"{row['account_id']}: a high-fit alert beside a {name} alert")

    # 14. every request names a need (the demo's requests; only with --require-needs)
    if args.require_needs:
        for rid, req in sorted(requests.items()):
            if not req["stated_need"].strip():
                fails[14].append(f"{rid}: no stated need")

    # 15. each request's plans on its email domain add up to the users signed up there, plan by plan
    plan_of = {p["contact_id"]: p["plan"] for p in plans_rows or []}
    if plans_rows is not None:
        for p in plans_rows:
            if p["plan"] not in cfg.plan_names:
                fails[15].append(f"{p['contact_id']}: plan {p['plan']!r} is not in the config's plan_names")
        for cid in sorted(set(contacts) - set(plan_of)):
            fails[15].append(f"{cid}: no plan in contact_plans.csv")
    for rid, c in sorted(context_by_id.items()):
        email, shown = c["email"].strip().lower(), c["plans_on_domain"]
        domain = email.rpartition("@")[2]
        if email.count("@") != 1 or domain in cfg.personal or plans_rows is None:
            if shown != "not available":
                fails[15].append(f"{rid}: plans {shown!r}, expected 'not available' ({domain or email})")
            continue
        on_domain = [cid for cid, x in contacts.items() if x["email"].strip().lower().rpartition("@")[2] == domain]
        want = Counter(plan_of.get(cid, "?") for cid in on_domain)
        if not on_domain:
            if shown != "none":
                fails[15].append(f"{rid}: plans {shown!r}, but nobody is signed up on {domain}")
            continue
        got: Counter = Counter()
        for part in shown.split(", "):
            match = _PLAN_PART.fullmatch(part)
            if match is None:
                fails[15].append(f"{rid}: can't read plan part {part!r}")
                break
            got[match.group(1)] += int(match.group(2).replace(",", ""))
        else:
            if got != want:
                fails[15].append(
                    f"{rid}: plans on {domain} add up to {sum(got.values())} ({dict(got)}), "
                    f"but {len(on_domain)} users are signed up there ({dict(want)})"
                )

    # 16. open opportunities and Enterprise customers, worked out here from the opportunities file
    def expansion(req: dict) -> bool:
        if req.get("help_topic", "").strip() in cfg.expansion_topics:
            return True
        texts = ("stated_need", "other_text", "anything_else", "details")  # details: the newer files' anything_else
        return any(_whole_word(cfg.expansion_words, req.get(k) or "") for k in texts)

    def own_words(req: dict) -> list[str]:
        """What an alert has to repeat, worked out here: each need but Other, and each free text. With none of those,
        the request type or the help topic."""
        said = [p for p in req["stated_need"].split(";") if p.strip().casefold() != cfg.other.casefold()]
        said += [req.get(k) or "" for k in ("other_text", "anything_else", "details")]
        said += [req.get("help_topic") or ""] if (req.get("help_topic") or "").strip() in cfg.expansion_topics else []
        said = [" ".join(x.split()) for x in said if x.strip()]
        picked = (req.get("request_type") or "").strip() or (req.get("help_topic") or "").strip()
        return said or ([picked] if picked else [])

    def missing_words(aid: str, a: dict, rid: str) -> None:
        for words in own_words(requests.get(rid, {"stated_need": ""})):
            if words not in a["reason"]:
                fails[16].append(f"{aid}: the alert doesn't give {rid}'s words, {words!r}")

    def deal_text(aid: str) -> str:
        """How an alert, or "Why you" in a message, has to describe the account's opportunity."""
        if status[aid] == "won":
            return f"Closed Won {deal[aid]}, not an expansion request"
        return f"{'overdue' if deal[aid] < as_of.isoformat() else 'expected'} close {deal[aid]}"

    for r in routed:
        aid, rid = r["account_id"], r["request_id"]
        if status.get(aid) == "open":
            fails[16].append(f"{rid}: routed on {aid}, which has an open opportunity")
        elif status.get(aid) == "won" and not expansion(requests.get(rid, {})):
            fails[16].append(f"{rid}: routed on Enterprise customer {aid}, but it isn't an expansion request")
        elif status.get(aid) == "won" and rid not in alert_ids[aid]:
            fails[16].append(f"{rid}: an expansion request with no stated-need alert on {aid}")
    on_file = {"open": {x["request_id"] for x in existing}, "won": {x["request_id"] for x in customer}}
    for m in messages:
        aid, rid = m["account_id"], m["request_id"]
        if aid not in status or (status[aid] == "won" and expansion(requests.get(rid, {}))):
            continue
        why = next((line for line in m["message"].split("\n") if line.startswith("Why you:")), "")
        says = "you have the open opportunity" if status[aid] == "open" else f"you are {aid}'s CSM"
        if rid not in on_file[status[aid]]:
            what = "has an open opportunity" if status[aid] == "open" else "is an Enterprise customer"
            fails[16].append(f"{rid}: a mock message on {aid}, which {what}, but the request isn't on file there")
        elif says not in why or deal_text(aid) not in why or "round robin" in why:
            fails[16].append(f"{rid}: the message on {aid} doesn't say {says!r} ({deal_text(aid)}): {why!r}")
    for aid, kind, a in every_alert:
        if status.get(aid) == "won" and kind == "stated_need":  # allowed (2026-12-31), for expansion requests only
            if not a["reason"].startswith("expansion request"):
                fails[16].append(f"{aid}: a stated-need alert on an Enterprise customer, not labeled as expansion")
            for rid in a["request_ids"].split(";"):
                req = requests.get(rid)
                if req is None or not expansion(req):
                    fails[16].append(f"{aid}: an alert for {rid or 'no request'}, which isn't an expansion request")
                    continue
                missing_words(aid, a, rid)
        elif (status.get(aid), kind) in (("open", "stated_need"), ("won", CUSTOMER)):  # an owner alert (2027-01-01)
            says = f"{'open opportunity, ' if status[aid] == 'open' else ''}{deal_text(aid)}"
            if says not in a["reason"]:
                fails[16].append(f"{aid}: the {kind} alert doesn't say {says!r}")
            for rid in a["request_ids"].split(";"):
                if rid not in on_file[status[aid]]:
                    fails[16].append(f"{aid}: a {kind} alert for {rid or 'no request'}, which isn't on file there")
                missing_words(aid, a, rid)
        elif kind == CUSTOMER:
            fails[16].append(f"{aid}: a {kind} alert, but it is not an Enterprise customer")
        elif aid in status:
            fails[16].append(
                f"{aid}: a {kind} alert, but it is "
                f"{'an open opportunity' if status[aid] == 'open' else 'an Enterprise customer'}"
            )
    for row in fit_rows:
        if row["account_id"] in status:
            fails[16].append(f"{row['account_id']}: a high-fit alert, but it has an opportunity status")
    for x in existing:
        if status.get(x["account_id"]) != "open":
            fails[16].append(
                f"{x['request_id']}: an existing conversation on {x['account_id']}, which has no open opportunity"
            )
    for x in customer:
        if status.get(x["account_id"]) != "won":
            fails[16].append(
                f"{x['request_id']}: a customer request on {x['account_id']}, which is not an Enterprise customer"
            )
        elif expansion(requests.get(x["request_id"], {})):
            fails[16].append(f"{x['request_id']}: an expansion request sent to the CSM, not the AE")

    # 17. the closed lost pause: no secondary or adoption alert, no place on the list, and every message on it says so
    for aid in sorted(alerted & set(paused)):
        fails[17].append(f"{aid}: an adoption alert, but it was closed lost recently ({paused[aid]})")
    flagged = {r["subject"] for r in review if r["reason_code"] == "pause_window_not_approved"}
    for aid in sorted(unapproved ^ flagged):
        what = "has no" if aid in unapproved else "needs no"
        fails[17].append(f"{aid}: {what} review row for a pause window without manager approval")
    for aid in sorted(signal_alerted & set(paused)):
        fails[17].append(f"{aid}: a high-intent alert, but it was closed lost recently ({paused[aid]})")
    for row in fit_rows:
        if row["account_id"] in paused:
            fails[17].append(f"{row['account_id']}: a high-fit alert, but it was closed lost recently")
    for m in messages:
        aid = m["account_id"]
        if aid in paused and f"Closed lost recently: {paused[aid]}" not in m["message"]:
            want = f"Closed lost recently: {paused[aid]}"
            fails[17].append(f"{m['request_id']}: the message on {aid} doesn't say {want!r}")

    # 18. new companies: the AE covers the segment of the earliest request's company size; one AE per domain
    if args.inbound:
        reviewed = {r["request_id"] for r in in_review if r["reason_code"] not in NOT_OUTCOMES}
        for r in routed:
            if not r["account_id"].strip() and not cfg.route_new_company:
                fails[18].append(f"{r['request_id']}: routed with no account, but new-company routing is off")
        for domain, reqs in sorted(new_companies.items()):
            if not cfg.route_new_company:
                continue
            first = reqs[0]
            g = cfg.size_segment(first.get("company_size", ""))
            label = g["label"] if g else "no segment"
            owners = set()
            for req in reqs:
                rid = req["request_id"]
                r = routed_by_id.get(rid)
                if r is None:
                    where = "in review" if rid in reviewed else "not routed"
                    fails[18].append(f"{rid} (new company {domain}): {where}, not with an AE")
                    continue
                owners.add(r["owner_id"])
                if r["account_id"].strip() or r["contact_id"].strip():
                    fails[18].append(f"{rid} (new company {domain}): routed with account {r['account_id']!r}")
                if owner_segment.get(r["owner_id"]) != label:
                    fails[18].append(
                        f"{rid} (new company {domain}): {r['owner_id']} covers "
                        f"{owner_segment.get(r['owner_id']) or 'no segment'}, not {label} "
                        f"(from {first['request_id']}'s company size {_size_text(first)})"
                    )
            if len(owners) > 1:
                fails[18].append(f"new company {domain}: its requests went to {', '.join(sorted(owners))}, not one AE")
            for req in reqs:  # completeness: a need its segment alerts on makes an alert keyed by the domain
                parts = [p.strip() for p in req["stated_need"].split(";") if p.strip()]
                listed = {cfg.need_list.get(p.casefold()) for p in parts} - {None, cfg.other}
                if g is not None and listed & g["needs"]:
                    rid = req["request_id"]
                    keyed = [a for a in need_alerts if a.get("new_company_domain", "") == domain]
                    if not any(rid in a["request_ids"].split(";") for a in keyed):
                        fails[18].append(f"{req['request_id']} (new company {domain}): no stated-need alert")
        for a in need_alerts:
            domain = a.get("new_company_domain", "").strip()
            if not domain:
                continue
            if a["account_id"].strip():
                fails[18].append(f"alert for new company {domain}: it names account {a['account_id']}")
            ids = [x for x in a["request_ids"].split(";") if x]
            mine = {q["request_id"] for q in new_companies.get(domain, [])}
            if domain not in new_companies or not set(ids) <= mine:
                fails[18].append(f"alert for new company {domain}: requests {', '.join(ids)} aren't all from it")
            owners = {routed_by_id[x]["owner_id"] for x in ids if x in routed_by_id}
            if owners != {a["owner_id"]}:
                fails[18].append(f"alert for new company {domain}: sent to {a['owner_id']}, routed to {sorted(owners)}")

    # 19. the high-intent signals (2026-12-31), worked out here from the workspace, admin and click files, the usage and
    # the requests, against alerts.csv, review_queue.csv and signals.csv
    signals_columns = ["account_id", "signal", "first_date", "last_date", "alert", "evidence"]
    signals_out = _table(ev, "signals.csv", signals_columns)
    asked = _requests_by_account(requests, contacts, claims, cfg, as_of) if args.requests else None
    expected, facts = _signals(data, accounts, contacts, cfg, as_of, asked)
    shared = Counter(c["email"].strip().lower() for c in contacts.values() if c["email"].strip())
    unsure = {
        c["account_id"].strip()
        for c in contacts.values()
        if c["account_id"].strip() and shared[c["email"].strip().lower()] > 1
    }

    def holds(aid: str) -> list[str]:
        """Why this account's alert must be held, worked out here, in the words the hold has to use."""
        text, owners = accounts[aid]["employee_count"].strip(), current.get(aid, set())
        why = [] if len(owners) == 1 else ["sales_owner_conflict" if owners else "sales_owner_missing"]
        why += ["size_invalid"] if text and cfg.segment(text) is None else []
        why += ["duplicate_contact_identity"] if aid in unsure else []
        why += [{"open": "open opportunity", "won": "Enterprise customer"}[status[aid]]] if aid in status else []
        return why + ([f"closed lost recently: {paused[aid]}"] if aid in paused else [])

    signal_reason = {a["account_id"]: a["reason"] for a in alerts if a["alert"] == SIGNAL}
    signal_held = {r["subject"]: r.get("detail", "") for r in review if r["reason_code"] in SIGNAL_HELD}
    written: dict[str, dict[str, tuple[str, str]]] = defaultdict(dict)
    for r in signals_out:
        aid = r["account_id"]
        if r["signal"] in written[aid]:
            fails[19].append(f"{aid}: {r['signal']} is in signals.csv twice")
        written[aid][r["signal"]] = (r["first_date"], r["last_date"])
        want_facts = {k: v for k, v in facts[aid].items() if k == r["signal"]} if aid not in unsure else {}
        got_facts = {k: v for k, v in _evidence(r["evidence"]).items() if v}
        if got_facts != want_facts and r["signal"] in expected.get(aid, {}):
            fails[19].append(f"{aid}: signals.csv's evidence for {r['signal']} is {got_facts}, expected {want_facts}")
        if r["alert"] != ("sent" if aid in signal_reason else "held"):
            fails[19].append(
                f"{aid}: signals.csv says {r['alert']}, but it has {'an' if aid in signal_reason else 'no'} alert"
            )
    for aid in sorted(set(expected) | set(signal_reason) | set(signal_held) | set(written)):
        want, text = expected.get(aid, {}), signal_reason.get(aid, signal_held.get(aid))
        if text is None:
            fails[19].append(f"{aid}: {', '.join(want or written[aid])} in the data, but no alert or hold")
            continue
        if aid in signal_reason and aid in signal_held:
            fails[19].append(f"{aid}: its high-intent alert was both sent and held")
        for name in SIGNALS:
            if (f"{name}: " in text or f"{name} unverified" in text or f"{name}, " in text) != (name in want):
                hint = "; give --requests to check it" if name == "admin_clicks" and asked is None else ""
                says = "names" if name in text else "doesn't name"
                fails[19].append(f"{aid}: the alert or hold {says} {name}, the data {_shows(name in want)}{hint}")
        if written[aid] != want:
            fails[19].append(f"{aid}: signals.csv has {dict(written[aid])}, expected {want}")
        if aid not in accounts:
            continue
        reasons = holds(aid)
        if aid in signal_reason and reasons:
            fails[19].append(f"{aid}: a high-intent alert was sent, but it must be held ({', '.join(reasons)})")
        if aid in signal_held:
            if not reasons:
                fails[19].append(f"{aid}: its high-intent alert is held, but nothing in the data holds it")
            for reason in reasons:
                if reason not in signal_held[aid]:
                    fails[19].append(f"{aid}: the hold doesn't say {reason!r}")
        shown = _evidence(text)
        for name in SIGNALS:  # a duplicate identity quotes no evidence: counts may be inflated
            there = facts[aid][name] if aid not in unsure else set()
            if missing := there - shown[name]:
                fails[19].append(f"{aid}: {name} evidence missing: {_facts_text(missing)}")
            if extra := shown[name] - there:
                fails[19].append(f"{aid}: {name} evidence the data doesn't show: {_facts_text(extra)}")
        dates = {d for pair in want.values() for d in pair}
        if aid in signal_reason and any(d not in text for d in dates):
            fails[19].append(f"{aid}: the alert doesn't give the dates {', '.join(sorted(dates))}")

    # 20. no high-fit sign-up is silently missing
    if args.high_fit:
        with_alert = {r["account_id"] for r in fit_rows}
        for aid in sorted(set(seen_fit) | not_alerted):
            stop = holds(aid) or cfg.small(accounts[aid]["employee_count"])  # a small org never reaches a rep
            reason = stop or (aid in alerted | signal_alerted | need_alerted) or aid not in wanted_fit
            if aid in with_alert and (stop or aid in not_alerted):
                fails[20].append(f"{aid}: a high-fit alert, but also a reason not to send one")
            elif aid in not_alerted and (aid not in seen_fit or not reason):
                fails[20].append(f"{aid}: no alert, but nothing in the data stops it")
            elif aid not in with_alert | not_alerted:
                fails[20].append(f"{aid}: {sorted(seen_fit[aid])} today, but no alert and no reason")

    # 21. small orgs, worked out here: never a rep; and nobody else is turned away
    small_ids = {r["request_id"] for r in self_serve}
    if args.inbound:
        known: dict[str, list[str]] = defaultdict(list)
        for c in contacts.values():
            known[c["email"].strip().lower()].append(c["account_id"].strip())
        for rid, req in sorted(requests.items()):
            email = req["email"].strip().lower()
            domain = email.rpartition("@")[2]
            if email in known:
                aid = known[email][0] if len(known[email]) == 1 else ""
            else:
                only = cfg.route_unique_domain and domain not in cfg.personal and len(claims.get(domain, ())) == 1
                aid = next(iter(claims[domain])) if only else ""
            fresh = email not in known and not claims.get(domain) and domain not in cfg.personal
            if aid:
                small = cfg.small(accounts[aid]["employee_count"])
            else:
                small = fresh and cfg.route_new_company and cfg.small_option(req.get("company_size", ""))
            if small and aid not in status and (rid in routed_ids or rid in unclear_review):
                fails[21].append(f"{rid}: from an org under {cfg.small_under} employees, but sent to a person")
            if rid in small_ids and (not small or aid in status):
                fails[21].append(
                    f"{rid}: sent to self-serve or the sales agent, but it is not a small org's to turn away"
                )
        for r in self_serve:
            if r["handled_by"] not in ("self-serve", "sales agent"):
                fails[21].append(f"{r['request_id']}: handled by {r['handled_by']!r}")

    na = [n for n, need in NEEDS.items() if not getattr(args, need)]
    if not args.inbound:  # with requests alone (they are needed by check 19) there are no outcomes to check
        na = sorted(set(na) | {3, 4})
    if not args.requests:
        na = sorted(set(na) | {14})
    return fails, na


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pql_scorer.v2.checks", description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--evaluate", type=Path, required=True)
    parser.add_argument("--requests", type=Path)
    parser.add_argument("--inbound", type=Path)
    parser.add_argument("--high-fit", type=Path)
    parser.add_argument("--as-of", type=date.fromisoformat, default=None)
    parser.add_argument("--require-needs", action="store_true", help="check 14: every request names a need")
    args = parser.parse_args(argv)
    try:
        fails, na = run_checks(args)
    except InputProblem as exc:
        print(f"FAIL 0. inputs are present and readable\n  - {exc}")
        print("Checks not run: an input is missing or unreadable (fail closed).")
        return 1
    except (OSError, ValueError) as exc:
        print(f"FAIL 0. inputs are present and readable\n  - {exc}")
        print("Checks not run: an input is missing or unreadable (fail closed).")
        return 1
    ran = [n for n in CHECKS if n not in na]
    for n in ran:
        print(f"{'FAIL' if fails.get(n) else 'PASS'} {n}. {CHECKS[n]}")
        for item in fails.get(n, []):
            print(f"  - {item}")
    if na:
        print(
            f"(not applicable without --requests, --inbound, --high-fit and --require-needs: {', '.join(map(str, na))})"
        )
    failed = [n for n in ran if fails.get(n)]
    if failed:
        print(f"{len(failed)} check(s) failed: {', '.join(map(str, failed))}.")
        return 1
    print(f"All {len(ran)} checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
