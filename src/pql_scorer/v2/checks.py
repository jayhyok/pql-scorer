"""Quality checks on the v2 output files (2026-12-29). Synthetic data and local files only.

    python -m pql_scorer.v2.checks --data <v2 data> --config config.yaml --evaluate <evaluate-v2 out>
        [--requests <requests.csv> --inbound <route-inbound-v2 out>] [--growth <growth-list-v2 out>] [--as-of D]
        [--require-needs]

Prints PASS or FAIL for each check, naming every account or request that failed, and exits 1 if any fails.
It deliberately uses none of the rule code (no ``settings``, ``evaluate``, ``inbound`` or ``growth``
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
keyword lists are read from the config and matched here again), domain routes, the warm outbound list
leaving off accounts with an alert in the same run (adoption, and stated need when ``--inbound`` is given),
and (only with ``--require-needs``, as in the demo) a stated need on every request. Check 1 accepts a round-
robin AE (one who covers the account's segment) for an account with no current Sales owner, when the
config's ``round_robin_unowned`` is on; check 3 counts Support as an outcome; check 4 accepts a domain only
the alert's account claims, when ``route_unique_domain`` is on.

Checks 15-16 (2026-12-30, later) and the extended check 10 cover the form, lookup, plan and opportunity context:
check 10 also wants every context field in the message and one ``request_context.csv`` row per request; check 15
adds up each request's plans on its email domain from ``contact_plans.csv`` and ``contacts.csv``; check 16 works
out each account's status from ``mock_salesforce_opportunities.csv`` (an Open one first, then a Closed Won) and
the expansion rule from the config, and finds open-opportunity and Enterprise-customer accounts where they must
not be. Without those optional data files there are no plans to add up and no statuses to check. Check 3 also
counts existing conversations and customer requests as outcomes.

Checks 17-18 (2026-12-31) cover the closed lost pause and new companies. Check 17 works out each account's pause
from the opportunities file, the mock CRM's optional ``closed_lost_pause_days`` and the config's default (an Open
or a Closed Won comes first; a window of 0 is no pause): a paused account has no adoption alert, isn't on the warm
outbound list, and every mock message on it says it was closed lost recently, with the date and reason. Check 18
finds every request from a domain no account claims (well formed, not personal, no contact has the address): when
its need routes, it goes to an AE who covers the segment of the earliest such request's company size (blank: the
default segment), every request from one domain goes to the same AE, the routed row has no account, and any
stated-need alert for it names the domain. Checks 1, 4, 9 and 12 accept a new company's blank account.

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
from datetime import date
from fractions import Fraction
from pathlib import Path

import yaml

CHECKS = {
    # 1: blank segment only for an invalid count in review; round robin only with no current Sales owner
    1: "every alert has its one current Sales owner (or a round-robin AE from its segment), a segment and a reason",
    2: "no account has two alerts of the same type in one run",
    3: "every request has exactly one outcome: routed, Support, an existing conversation, customer engagement or "
    "RevOps review",
    4: "every stated-need alert comes from a known contact of its account, a domain only that account claims, or a "
    "new company",
    5: "no adoption alert is below its segment's threshold",
    6: "growth alone made no alert",
    7: "no AE has more accounts on a growth list than the segment's limit, and every listed account is at or above "
    "its segment's minimum size",
    8: "every account whose AE covers another segment is in review",
    9: "every expected alert is present",
    10: "every routed request has one mock message (email and Slack, not sent) with its AE, need, requester and "
    "account; no other request has one",
    11: "every request whose only need is Other goes where its text points: sales-facing to an AE, support to "
    "Support, unclear to RevOps",
    12: "every routed request goes to its known contact's account, the one account that claims its domain, or (a new "
    "company) no account",
    13: "no account on the warm outbound list has an adoption or a stated-need alert this run",
    14: "every request names a stated need",
    15: "every request's plans on its email domain add up to the users signed up on that domain",
    16: "no account with an open opportunity is routed, alerted, messaged or on the warm outbound list; an Enterprise "
    "customer is routed and messaged only for an expansion request, and is never alerted or listed",
    17: "no account closed lost recently has an adoption alert or a place on the warm outbound list, and every "
    "mock message on one says so, with the date and reason",
    18: "every new company (a domain no account claims) goes to an AE of the segment its earliest request's company "
    "size gives, the same AE for every request from that domain, with no account",
}
# checks that need an optional output (or flag)
NEEDS = {3: "requests", 4: "inbound", 7: "growth", 10: "inbound", 11: "inbound", 12: "inbound", 13: "growth"}
NEEDS[14] = "require_needs"
NEEDS[15] = NEEDS[16] = "inbound"
NEEDS[18] = "inbound"
CONTEXT_FIELDS = [  # request_context.csv: what the message must also say, when not blank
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
_PLAN_PART = re.compile(r"(.+) - ([0-9][0-9,]*) users?")
HELD = {"adoption_alert_held", "possible_adoption_held"}
MISMATCH = "owner_segment_mismatch"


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
                a = g["adoption"]
                self.segments.append(
                    {
                        "label": g["label"],
                        "min": int(g["min"]),
                        "max": None if g["max"] is None else int(g["max"]),
                        "share": Fraction(str(a["share"])),
                        "floor": int(a["floor"]),
                        "cap": int(a["cap"]),
                        "needs": set(g["stated_need_alerts"]),
                        "max_accounts": int(g["growth_list"]["max_accounts"]),
                        "min_employees": _min_employees(g),
                    }
                )
            self.default = v2["missing_employee_segment"]
            self.invalid_cap = int(v2["invalid_count_rules"]["adoption"]["cap"])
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
            self.pause_days = _whole(str(v2["closed_lost_pause_days"]), "closed_lost_pause_days")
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

    def alert_needs(self, employee_count: str) -> set[str]:
        g = self.segment(employee_count)
        return self.invalid_needs if g is None else g["needs"]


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
        if domain in cfg.personal or claims.get(domain):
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


def _min_employees(g: dict) -> int | None:
    """The warm outbound list's size minimum, worked out here from the YAML: ceil(share x the segment's max)."""
    share = g["growth_list"]["min_share_of_segment_max"]  # the key must be there; null means no minimum
    if share is None:
        return None
    if g["max"] is None or isinstance(share, bool):
        raise ValueError(f"segment {g['label']}: min_share_of_segment_max {share!r} needs a max and a number")
    return math.ceil(Fraction(str(share)) * int(g["max"]))


def run_checks(args: argparse.Namespace) -> tuple[dict[int, list[str]], list[int]]:
    """({check: failures}, checks not applicable). Raises InputProblem on a missing or unreadable input."""
    cfg = Config(args.config)
    as_of = args.as_of or cfg.as_of
    data, ev = args.data, args.evaluate
    accounts = {a["account_id"]: a for a in _table(data, "accounts.csv", ["account_id", "employee_count"])}
    contacts = {c["contact_id"]: c for c in _table(data, "contacts.csv", ["contact_id", "account_id", "email"])}
    owner_segment = {o["owner_id"]: o["segment"] for o in _table(data, "owners.csv", ["owner_id", "segment"])}
    current: dict[str, set[str]] = defaultdict(set)
    for a in _table(data, "owner_assignments.csv", ["account_id", "owner_id", "role", "start_date", "end_date"]):
        start = date.fromisoformat(a["start_date"])
        end = date.fromisoformat(a["end_date"]) if a["end_date"].strip() else None
        if a["role"] == "sales" and start <= as_of and (end is None or end >= as_of):
            current[a["account_id"]].add(a["owner_id"])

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
    last_lost: dict[str, str] = {}
    for o in sorted(opportunities or [], key=lambda o: o.get("close_date", "")):
        if o["outcome"] == "Closed Lost":
            last_lost[o["account_id"]] = f"{o['close_date']}, {o.get('loss_reason', '').strip()}"
    # 17. the closed lost pause, worked out here: account -> "date, reason" while paused
    windows: dict[str, int] = {}
    for c in _table(data, "mock_salesforce_accounts.csv", ["account_id"]):
        text = c.get(PAUSE_COLUMN, "").strip()
        if text:
            windows[c["account_id"]] = _whole(text, f"mock_salesforce_accounts.csv {c['account_id']} {PAUSE_COLUMN}")
    paused: dict[str, str] = {}
    for aid, text in last_lost.items():
        window = windows.get(aid, cfg.pause_days)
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
        existing = _table(args.inbound, "existing_conversations.csv", ["request_id", "account_id", "owner_id"])
        customer = _table(args.inbound, "customer_requests.csv", ["request_id", "account_id", "cs_owner_id"])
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
    growth_rows: list[dict] = []
    if args.growth:
        growth_rows = _table(args.growth, "growth_list.csv", ["owner_id", "segment", "account_id", "adoption_alert"])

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
        owners = sorted(current.get(aid, set()))
        g_here = cfg.segment(accounts[aid]["employee_count"]) if aid in accounts else None
        if not owners and cfg.round_robin and kind == "stated_need":  # a mock round-robin AE (2026-12-30)
            covers = owner_segment.get(a["owner_id"], "")
            if g_here is None or covers != g_here["label"]:
                fails[1].append(
                    f"{aid} ({kind}): no current Sales owner; round-robin AE {a['owner_id'] or 'nobody'} covers "
                    f"{covers or 'no segment'}, not {g_here['label'] if g_here else 'a segment'}"
                )
        elif len(owners) != 1:
            fails[1].append(f"{aid} ({kind}): {len(owners)} current Sales owners on {as_of}, not one")
        elif a["owner_id"] != owners[0]:
            fails[1].append(
                f"{aid} ({kind}): sent to {a['owner_id'] or 'nobody'}; its current Sales owner is {owners[0]}"
            )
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
        review_n = Counter(r["request_id"] for r in in_review if r["reason_code"] != MISMATCH)
        support_n = Counter(r["request_id"] for r in support + existing + customer)  # 2026-12-30: one each
        for rid in sorted(set(requests) | set(routed_n) | set(review_n) | set(support_n)):
            r, v, sup = routed_n[rid], review_n[rid], support_n[rid]
            if rid not in requests:
                fails[3].append(f"{rid}: an outcome for a request that isn't in the requests file")
            elif sup and (r or v or sup > 1):
                fails[3].append(
                    f"{rid}: sent to Support, an existing conversation or customer engagement, and also "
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

    # 4. every request behind a stated-need alert: a known contact of that account, or a domain only it claims
    routed_by_id = {r["request_id"]: r for r in routed}
    for a in need_alerts:
        for rid in [x for x in a["request_ids"].split(";") if x]:
            r = routed_by_id.get(rid)
            if r is None:
                fails[4].append(f"{rid} (alert on {a['account_id']}): never routed")
            elif why := identity_problem(r, a["account_id"]):
                fails[4].append(f"{rid} (alert on {a['account_id']}): {why}")

    # 12. every routed request: its known contact's account, or the one account claiming its domain
    for r in routed:
        if why := identity_problem(r, r["account_id"]):
            fails[12].append(f"{r['request_id']} (routed to {r['account_id']}): {why}")

    # 5. adoption alerts at or above the threshold
    alerted = {a["account_id"] for a in alerts if a["alert"] == "adoption"}
    for aid in sorted(alerted):
        if aid not in accounts or aid not in daily:
            fails[5].append(f"{aid}: no account or metrics row to check the threshold against")
            continue
        need, n = cfg.threshold(accounts[aid]["employee_count"]), daily[aid]
        if n is None or n < need:
            fails[5].append(f"{aid}: {'untrusted' if n is None else n} daily users, below its threshold {need}")

    # 6. growth alone made no alert
    if args.growth and (args.growth / "alerts.csv").exists():
        fails[6].append(f"{args.growth / 'alerts.csv'}: the growth list wrote an alerts file")
    for aid, kind, _ in every_alert:
        if kind not in ("adoption", "stated_need"):
            fails[6].append(f"{aid}: alert type {kind!r}; growth is never an alert")
    for row in growth_rows:
        aid, says = row["account_id"], row["adoption_alert"]
        if (says == "yes") != (aid in alerted):
            fails[6].append(
                f"{aid}: growth list says adoption_alert={says}, alerts.csv {'has' if aid in alerted else 'has none'}"
            )
        if (
            aid in alerted
            and aid in accounts
            and (daily.get(aid) or 0) < cfg.threshold(accounts[aid]["employee_count"])
        ):
            fails[6].append(f"{aid}: a growing account with an adoption alert but below its threshold")

    # 7. growth-list size per AE and segment
    per_list = Counter((r["owner_id"], r["segment"]) for r in growth_rows)
    for (owner, label), n in sorted(per_list.items()):
        g = cfg.by_label.get(label)
        if g is None:
            fails[7].append(f"{owner} {label}: not a segment in the config")
        elif n > g["max_accounts"]:
            fails[7].append(f"{owner} {label}: {n} accounts, limit {g['max_accounts']}")
    for r in growth_rows:  # the size filter (2026-12-29): each listed account's own count and segment
        aid, where = r["account_id"], f"{r['account_id']} ({r['owner_id']} {r['segment']})"
        if aid not in accounts:
            fails[7].append(f"{where}: not an account in accounts.csv")
            continue
        text = accounts[aid]["employee_count"].strip()
        g = cfg.segment(text)
        if not text:
            fails[7].append(f"{where}: no employee count, so its size can't be told")
        elif g is None:
            fails[7].append(f"{where}: invalid employee count {text!r}")
        elif g["min_employees"] is not None and int(text) < g["min_employees"]:
            fails[7].append(f"{where}: {int(text)} employees, under the {g['label']} minimum of {g['min_employees']}")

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
        if n is not None and n >= need and aid not in alerted and aid not in held:
            fails[9].append(f"{aid}: {n} daily users, at or above its threshold {need}, but no adoption alert or hold")
    alert_ids = defaultdict(set)
    for a in need_alerts:
        alert_ids[a["account_id"]] |= set(a["request_ids"].split(";"))
    for r in routed:
        req, aid = requests.get(r["request_id"]), r["account_id"]
        if req is None or aid not in accounts or status.get(aid) == "won":  # an Enterprise customer: no alert
            continue
        parts = [p.strip() for p in req["stated_need"].split(";") if p.strip()]
        listed = {cfg.need_list.get(p.casefold()) for p in parts} - {None, cfg.other}
        wanted = sorted(listed & cfg.alert_needs(accounts[aid]["employee_count"]))
        if wanted and r["request_id"] not in alert_ids[aid]:
            fails[9].append(f"{r['request_id']} on {aid}: asked for {', '.join(wanted)}, but no stated-need alert")

    # 10. one mock message per routed request, never sent, with everything the AE needs; one context row each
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
    for rid in sorted(set(by_request) - routed_ids):
        fails[10].append(f"{rid}: a mock message, but the request was not routed")
    for r in routed:
        rid, got = r["request_id"], by_request.get(r["request_id"], [])
        if len(got) != 1:
            fails[10].append(f"{rid}: {len(got) or 'no'} mock message{'s' if len(got) > 1 else ''}, not one")
            continue
        m, req = got[0], requests.get(rid, {})
        if (m["owner_id"], m["account_id"]) != (r["owner_id"], r["account_id"]):
            fails[10].append(f"{rid}: message for {m['owner_id']} on {m['account_id']}, routed to {r['owner_id']}")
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

    # 13. the warm outbound list leaves off accounts with an alert in the same run (adoption, and since
    # 2026-12-30 stated need, read here from the inbound alerts.csv when --inbound is given)
    need_alerted = {a["account_id"] for a in need_alerts if a["alert_type"] == "stated_need"}
    for row in growth_rows:
        aid, owner = row["account_id"], row["owner_id"]
        if aid in alerted:
            fails[13].append(f"{aid} ({owner}): listed, but it has an adoption alert this run")
        if aid in need_alerted:
            fails[13].append(f"{aid} ({owner}): listed, but it has a stated-need alert this run")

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
        return any(
            _whole_word(cfg.expansion_words, req.get(k, "")) for k in ("stated_need", "other_text", "anything_else")
        )

    for r in routed:
        aid, rid = r["account_id"], r["request_id"]
        if status.get(aid) == "open":
            fails[16].append(f"{rid}: routed on {aid}, which has an open opportunity")
        elif status.get(aid) == "won" and not expansion(requests.get(rid, {})):
            fails[16].append(f"{rid}: routed on Enterprise customer {aid}, but it isn't an expansion request")
    for m in messages:
        aid, rid = m["account_id"], m["request_id"]
        if status.get(aid) == "open":
            fails[16].append(f"{rid}: a mock message on {aid}, which has an open opportunity")
        elif status.get(aid) == "won" and not expansion(requests.get(rid, {})):
            fails[16].append(f"{rid}: a mock message on Enterprise customer {aid}, not an expansion request")
    for aid, kind, _ in every_alert:
        if aid in status:
            fails[16].append(
                f"{aid}: a {kind} alert, but it is "
                f"{'an open opportunity' if status[aid] == 'open' else 'an Enterprise customer'}"
            )
    for row in growth_rows:
        if row["account_id"] in status:
            fails[16].append(
                f"{row['account_id']} ({row['owner_id']}): on the warm outbound list, but it has an opportunity status"
            )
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
            fails[16].append(f"{x['request_id']}: an expansion request sent to customer engagement, not the AE")

    # 17. the closed lost pause: no adoption alert, no place on the list, and every message on it says so
    for aid in sorted(alerted & set(paused)):
        fails[17].append(f"{aid}: an adoption alert, but it was closed lost recently ({paused[aid]})")
    for row in growth_rows:
        if row["account_id"] in paused:
            fails[17].append(
                f"{row['account_id']} ({row['owner_id']}): on the warm outbound list, but it was closed lost recently"
            )
    for m in messages:
        aid = m["account_id"]
        if aid in paused and f"Closed lost recently: {paused[aid]}" not in m["message"]:
            want = f"Closed lost recently: {paused[aid]}"
            fails[17].append(f"{m['request_id']}: the message on {aid} doesn't say {want!r}")

    # 18. new companies: the AE covers the segment of the earliest request's company size; one AE per domain
    if args.inbound:
        reviewed = {r["request_id"] for r in in_review if r["reason_code"] != MISMATCH}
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

    na = [n for n, need in NEEDS.items() if not getattr(args, need)]
    if not args.inbound and not args.requests:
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
    parser.add_argument("--growth", type=Path)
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
            f"(not applicable without --requests, --inbound, --growth and --require-needs: {', '.join(map(str, na))})"
        )
    failed = [n for n in ran if fails.get(n)]
    if failed:
        print(f"{len(failed)} check(s) failed: {', '.join(map(str, failed))}.")
        return 1
    print(f"All {len(ran)} checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
