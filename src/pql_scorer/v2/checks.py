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
    3: "every request has exactly one outcome: routed, Support or RevOps review",
    4: "every stated-need alert comes from a known contact of its account or a domain only that account claims",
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
    12: "every routed request goes to its known contact's account or the one account that claims its domain",
    13: "no account on the warm outbound list has an adoption or a stated-need alert this run",
    14: "every request names a stated need",
}
# checks that need an optional output (or flag)
NEEDS = {3: "requests", 4: "inbound", 7: "growth", 10: "inbound", 11: "inbound", 12: "inbound", 13: "growth"}
NEEDS[14] = "require_needs"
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
        for r in _table(args.requests.parent, args.requests.name, ["request_id", "email", "stated_need"]):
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
        messages = _table(
            args.inbound, "mock_messages.csv", ["request_id", "owner_id", "account_id", "channels", "sent", "message"]
        )
    else:
        support, messages = [], []
    claims: dict[str, set[str]] = defaultdict(set)  # normalized domain -> accounts claiming it
    for d in _table(data, "account_domains.csv", ["account_id", "domain"]):
        claims[d["domain"].strip().lower()].add(d["account_id"])
    growth_rows: list[dict] = []
    if args.growth:
        growth_rows = _table(args.growth, "growth_list.csv", ["owner_id", "segment", "account_id", "adoption_alert"])

    fails: dict[int, list[str]] = defaultdict(list)
    size_review = {r["subject"] for r in review if r["reason_code"] == "size_invalid"}
    every_alert = [(a["account_id"], a["alert"], a) for a in alerts] + [
        (a["account_id"], a["alert_type"], a) for a in need_alerts
    ]

    # 1. one current owner, a segment, a reason
    for aid, kind, a in every_alert:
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
    for (aid, kind), n in sorted(Counter((aid, kind) for aid, kind, _ in every_alert).items()):
        if n > 1:
            fails[2].append(f"{aid}: {n} {kind} alerts in one run")

    # 3. exactly one outcome per request
    if args.requests or args.inbound:
        routed_n = Counter(r["request_id"] for r in routed)
        review_n = Counter(r["request_id"] for r in in_review if r["reason_code"] != MISMATCH)
        support_n = Counter(r["request_id"] for r in support)
        for rid in sorted(set(requests) | set(routed_n) | set(review_n) | set(support_n)):
            r, v, sup = routed_n[rid], review_n[rid], support_n[rid]
            if rid not in requests:
                fails[3].append(f"{rid}: an outcome for a request that isn't in the requests file")
            elif sup and (r or v or sup > 1):
                fails[3].append(f"{rid}: sent to Support and also {'routed' if r else 'in review' if v else 'again'}")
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
        if req is None or aid not in accounts:
            continue
        parts = [p.strip() for p in req["stated_need"].split(";") if p.strip()]
        listed = {cfg.need_list.get(p.casefold()) for p in parts} - {None, cfg.other}
        wanted = sorted(listed & cfg.alert_needs(accounts[aid]["employee_count"]))
        if wanted and r["request_id"] not in alert_ids[aid]:
            fails[9].append(f"{r['request_id']} on {aid}: asked for {', '.join(wanted)}, but no stated-need alert")

    # 10. one mock message per routed request, never sent, with everything the AE needs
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
        wanted = ["Mock, not sent", r["owner_id"], r["email"].strip().lower(), "Stated need:", "signed up", "active in"]
        wanted += [req.get(k, "").strip() for k in ("requester_name", "job_title", "department")]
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
