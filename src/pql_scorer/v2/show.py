"""Small readable tables for the v2 demo (``demo_v2.sh``). Display only: it decides nothing.

    python -m pql_scorer.v2.show table FILE [--cols a,b] [--labels A,B] [--where col=value ...]
    python -m pql_scorer.v2.show overview --data <v2 data> --config config.yaml
    python -m pql_scorer.v2.show set-bands --config IN --out OUT LABEL=MIN-MAX [LABEL=MIN-MAX ...]
    python -m pql_scorer.v2.show set-as-of --config IN --out OUT YYYY-MM-DD   a config copy with the demo's date
    python -m pql_scorer.v2.show requests FILE                      the form fields, as received
    python -m pql_scorer.v2.show inbound --inbound <route-inbound-v2 out>   routed + alerts + mock messages
    python -m pql_scorer.v2.show outcomes --inbound <out>          every request on one line: where it went, and why
    python -m pql_scorer.v2.show thresholds --config config.yaml    each segment's adoption rule
    python -m pql_scorer.v2.show adoption --evaluate <evaluate-v2 out> --config config.yaml
    python -m pql_scorer.v2.show signal-rules --config config.yaml  each segment's high-intent rules
    python -m pql_scorer.v2.show signals --evaluate <evaluate-v2 out> --config config.yaml   the alerts sent
    python -m pql_scorer.v2.show signal-example --evaluate <evaluate-v2 out> --account "Pine Systems"   one alert
    python -m pql_scorer.v2.show sizes --config config.yaml --data <v2 data>    each segment's high-fit cutoff
    python -m pql_scorer.v2.show high-fit --high-fit <high-fit-alerts-v2 out>   today's alerts, as AEs would read them
    python -m pql_scorer.v2.show no-high-fit --high-fit <out>       today's sign-ups with no alert, and why
    python -m pql_scorer.v2.show small-orgs --inbound <out>         requests that went to self-serve or the sales agent
    python -m pql_scorer.v2.show messages --inbound <out> --accounts "Elm Partners" [--full]   example messages
    python -m pql_scorer.v2.show context --inbound <out> --part form|lookup   request_context.csv, two views
    python -m pql_scorer.v2.show owned --inbound <out>              existing conversations and customer requests
    python -m pql_scorer.v2.show held --evaluate <evaluate-v2 out>  high-intent alerts held, and why

``--max-width N`` (before the subcommand) keeps every printed line within N characters: the widest columns
wrap more narrowly until the table fits (the demo's short mode, 2026-12-30).

Colors (2026-12-31) are on only in a terminal; see ``pql_scorer.v2.color`` for NO_COLOR and DEMO_COLOR.

``set-bands`` writes a changed copy of a config to a new file (it never replaces one), moving only the named
segments' employee ranges; every rule value stays as it was. ``set-as-of`` does the same for ``v2.as_of`` only, so the
demo can run on its own date while ``config.yaml`` keeps the one the base tests and CI use.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import textwrap
from collections import Counter
from collections.abc import Callable
from datetime import date
from pathlib import Path

import yaml

from pql_scorer.v2.color import CODES, paint
from pql_scorer.v2.high_fit import high_fit
from pql_scorer.v2.settings import SIZE_OK, SizeCheck, hot_threshold, load_v2_settings, segment_for

WIDTH = 64  # longer cells wrap onto more lines
MAX_WIDTH: int | None = None  # set by --max-width: no printed line is wider than this
Style = str | Callable[[str], str]  # a column's color: one style, or a function that colors one laid-out line
MESSAGE_LABELS = re.compile(  # the labels that start a line of a mock message
    r"^(Why you|Need|Requester|Form answers|Company|Usage|Plans on this domain|Last closed lost|Closed lost recently):"
)
FULL_LABELS = (  # --full: every line of the message
    "Why you",
    "Need",
    "Requester",
    "Form answers",
    "Company",
    "Usage",
    "Plans on this domain",
    "Last closed lost",
    "Closed lost recently",
)
EXAMPLE_LABELS = ("Why you", "Need", "Requester", "Company", "Usage", "Last closed lost")  # after "To"


def _rows(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _wrap(value: object, width: int) -> list[str]:
    """A cell's lines: each line of the value (a mock message has several) wrapped to the width."""
    return [line for part in str(value).split("\n") for line in (textwrap.wrap(part, width) or [""])]


ALERT_NAMES = {"stated_need": "stated-need alert", "customer_request": "CSM alert"}  # alerts.csv's alert_type
NOT_GIVEN = "not given"


def _request_alerts(folder: Path) -> dict[str, str]:
    """request_id -> its alert's name on screen, from a route-inbound-v2 folder's alerts.csv."""
    return {
        rid: ALERT_NAMES[a["alert_type"]] for a in _rows(folder / "alerts.csv") for rid in a["request_ids"].split(";")
    }


def _request_types(folder: Path) -> dict[str, str]:
    """request_id -> the request type picked on the form, from request_context.csv ("not given" when blank)."""
    types = {r["request_id"]: r["request_type"].strip() or NOT_GIVEN for r in _rows(folder / "request_context.csv")}
    return {**types, "": "unknown: no request ID"}  # rows without an ID can't be joined


def _paint_alert(text: str) -> str:
    return paint(text, "held" if text.strip() == "no alert" else "alert")


def _paint_label(text: str) -> str:
    return MESSAGE_LABELS.sub(lambda m: paint(m.group(), "label"), text)


def _paint(text: str, style: Style | None) -> str:
    return style(text) if callable(style) else paint(text, style)


def print_table(
    header: list[str], rows: list[list[str]], width: int = WIDTH, styles: dict[str, Style] | None = None
) -> None:
    """``styles``: a color for a column, by its header. Colors are added after the layout, so the widths, the
    wrapping and the text are the same with and without them."""
    if not rows:
        print("  (none)")
        return
    cells = [[_wrap(v, width) for v in row] for row in rows]
    widths = [max([len(h)] + [len(line) for row in cells for line in row[i]]) for i, h in enumerate(header)]
    if MAX_WIDTH is not None:  # narrow the widest column, one character at a time, until the table fits
        # First no column narrower than its longest word (an email stays whole); only if that can't fit, words break.
        words = [max([len(h), 6] + [len(w) for row in rows for w in str(row[i]).split()]) for i, h in enumerate(header)]
        for floor in (words, [max(len(h), 6) for h in header]):
            while 2 + sum(widths) + 2 * (len(widths) - 1) > MAX_WIDTH:
                i = max(range(len(widths)), key=lambda k: (widths[k] - floor[k], widths[k]))
                if widths[i] <= floor[i]:
                    break
                widths[i] -= 1
        cells = [[_wrap(v, widths[i]) for i, v in enumerate(row)] for row in rows]
    colors = [(styles or {}).get(h) for h in header]
    print("  " + "  ".join(paint(h.ljust(w), "head") for h, w in zip(header, widths, strict=True)).rstrip())
    print("  " + "  ".join("-" * w for w in widths))
    for row in cells:
        for k in range(max(len(c) for c in row)):
            line = [
                _paint((c[k] if k < len(c) else "").ljust(w), style)
                for c, w, style in zip(row, widths, colors, strict=True)
            ]
            print("  " + "  ".join(line).rstrip())


def table(args: argparse.Namespace) -> int:
    rows = _rows(args.file)
    if args.request_types:  # a request_type column, joined by request_id; an account's row can name several requests
        types = _request_types(args.request_types)
        for r in rows:
            r["request_type"] = "; ".join(dict.fromkeys(types[rid] for rid in r["request_id"].split(";")))
    for cond in args.where:
        col, _, value = cond.partition("=")
        rows = [r for r in rows if r.get(col) == value]
    cols = args.cols.split(",") if args.cols else list(rows[0]) if rows else []
    labels = args.labels.split(",") if args.labels else cols
    styles = dict(spec.rsplit("=", 1) for spec in args.color)
    print_table(labels, [[r[c] for c in cols] for r in rows], styles=styles)
    return 0


def overview(args: argparse.Namespace) -> int:
    s = load_v2_settings(args.config)
    accounts = _rows(args.data / "accounts.csv")
    owners = _rows(args.data / "owners.csv")
    per_segment = Counter(segment_for(a["employee_count"], s)[0].band or "no segment" for a in accounts)
    rows = []
    for g in s.segments:
        aes = [o["owner_id"] for o in owners if o["role"] == "sales" and o["segment"] == g.label]
        span = (
            f"{g.min_employees:,} to {g.max_employees:,}"
            if g.max_employees is not None
            else f"{g.min_employees:,} and up"
        )
        rows.append([g.label, span, ", ".join(aes), str(per_segment[g.label])])
    if per_segment["no segment"]:
        rows.append(["(invalid count)", "", "", str(per_segment["no segment"])])
    print_table(["Segment", "Employees", "AEs", "Accounts"], rows)
    n_aes = sum(1 for o in owners if o["role"] == "sales")
    print(f"\n  {len(accounts)} accounts, {n_aes} AEs, {len(s.segments)} segments")
    return 0


def set_bands(args: argparse.Namespace) -> int:
    raw = yaml.safe_load(args.config.read_text())
    segments = {g["label"]: g for g in raw["v2"]["segments"]}
    for spec in args.bands:
        label, _, rng = spec.partition("=")
        low, _, high = rng.partition("-")
        segments[label]["min"] = int(low)
        segments[label]["max"] = int(high) if high else None
    with args.out.open("x") as f:  # a new file only
        f.write("# Demo copy of config.yaml with moved segment cutoffs; rule values unchanged. Placeholders.\n")
        yaml.safe_dump(raw, f, sort_keys=False)
    return 0


def set_as_of(args: argparse.Namespace) -> int:
    raw = yaml.safe_load(args.config.read_text())
    raw["v2"]["as_of"] = args.date
    with args.out.open("x") as f:  # a new file only
        f.write("# Demo copy of config.yaml with v2.as_of set to the demo's date; nothing else changed.\n")
        yaml.safe_dump(raw, f, sort_keys=False)
    return 0


def _span(g) -> str:
    return (
        f"{g.min_employees:,} to {g.max_employees:,}" if g.max_employees is not None else f"{g.min_employees:,} and up"
    )


def requests(args: argparse.Namespace) -> int:
    rows = _rows(args.file)
    out = []
    for r in rows:
        who = ", ".join(v for v in (r.get("requester_name", ""), r.get("job_title", ""), r.get("department", "")) if v)
        need = "; ".join(
            f"{p} ({r.get('other_text', '').strip() or 'no text given'})" if p.casefold() == "other" else p
            for p in (x.strip() for x in r["stated_need"].split(";"))
            if p
        )
        out.append([r["request_id"], who, r["email"], need])
    print_table(["Request", "Requester (name, title, department)", "Email", "Stated need"], out)
    return 0


def inbound(args: argparse.Namespace) -> int:
    """One table for every request with a mock message (routed, or alerted to the account's owner): who it is for, the
    account, the need, whether it alerted, and (unless ``--no-message``) the message."""
    alerts = _request_alerts(args.inbound)
    rows = []
    for m in _rows(args.inbound / "mock_messages.csv"):
        alert = alerts.get(m["request_id"], "no alert")
        rows.append(
            [
                m["request_id"],
                m["owner_id"],
                f"{m['account_name']} ({m['segment'] or 'no segment'})",
                m["stated_need"],
                alert,
                m["message"],
            ]
        )
    header = ["Request", "To", "Account", "Stated need", "Alert", "Mock message (email + Slack, not sent)"]
    if args.no_message:
        header, rows = header[:-1], [row[:-1] for row in rows]
    print_table(header, rows, width=46, styles={header[-1]: _paint_label, "Alert": _paint_alert})
    return 0


def _routed_why(r: dict, message: dict) -> str:
    """How a routed request found its AE, from its own routed.csv row and mock message."""
    if message["label"]:  # "New company" or "Expansion"
        why = message["label"].lower()
    else:
        why = "known contact" if r["contact_id"] else "domain only this account claims"
    return why + (", round robin" if "round robin" in message["why_this_ae"] else "")


def outcomes(args: argparse.Namespace) -> int:
    """Every request on one line, in order: who asked for what, where it went and why, and whether it alerted."""
    folder = args.inbound
    alerts = _request_alerts(folder)
    message = {m["request_id"]: m for m in _rows(folder / "mock_messages.csv")}
    went: dict[str, tuple[str, str, str]] = {}  # request -> (kind, goes to, why)
    company_of: dict[str, str] = {}  # small orgs: a new company has no account name
    for r in _rows(folder / "routed.csv"):
        went[r["request_id"]] = ("to an AE", r["owner_id"], _routed_why(r, message[r["request_id"]]))
    for r in _rows(folder / "existing_conversations.csv"):
        went[r["request_id"]] = (
            "already with an AE",
            f"{r['owner_id']} (has it)" if r["owner_id"] else "No single current AE",
            "open opportunity",
        )
    for r in _rows(folder / "customer_requests.csv"):
        who = f"{r['cs_owner_id'] or 'no one assigned'} (CSM)"
        went[r["request_id"]] = ("to the CSM", who, "Closed Won deal, not an expansion")
    for r in _rows(folder / "self_serve.csv"):
        went[r["request_id"]] = ("from small orgs, to no rep", r["handled_by"].capitalize(), f"{r['size']} employees")
        company_of[r["request_id"]] = r["company"]
    for r in _rows(folder / "support.csv"):
        went[r["request_id"]] = ("to Support", "Support", "a support ticket, not Sales")
    for r in _rows(folder / "inbound_review.csv"):
        if r["request_id"] not in went:  # a routed request can also have a mismatch row for RevOps
            went[r["request_id"]] = ("to RevOps", "RevOps review", r["reason_code"].replace("_", " "))
    rows, kinds = [], Counter()
    for c in _rows(folder / "request_context.csv"):
        rid = c["request_id"]
        kind, to, why = went[rid]
        kinds[kind] += 1
        company = c["account_name"] or (message[rid]["account_name"] if rid in message else company_of.get(rid, ""))
        alert = alerts.get(rid, "no alert")
        rows.append(
            [rid, c["requester_name"], company or c["email"].rpartition("@")[2], c["stated_need"], to, why, alert]
        )
    styles = {"Alert": _paint_alert, "Goes to": lambda text: paint(text, "revops") if "RevOps" in text else text}
    print_table(
        ["Req", "Requester", "Company", "Asked about", "Goes to", "Why", "Alert"], rows, width=30, styles=styles
    )
    to_ae, to_csm = (sum(1 for row in rows if row[-1] == name) for name in ALERT_NAMES.values())
    counts = "; ".join(f"{n} {kind}" for kind, n in kinds.items())
    text = (
        f"{len(rows)} requests: {counts}. {to_ae + to_csm} of them made an alert: {to_ae} to an AE, {to_csm} to a CSM."
    )
    print()
    for line in textwrap.wrap(text, (MAX_WIDTH or 120) - 2):
        print(f"  {line}")
    return 0


def messages(args: argparse.Namespace) -> int:
    """Example mock messages (never sent: a local file only), one for each named account: its first message,
    as an aligned label and value list. Without ``--full`` the form answers and plans are left out; mock_messages.csv
    has it all."""
    labels = FULL_LABELS if args.full else EXAMPLE_LABELS
    found: dict[str, dict] = {}
    for m in _rows(args.inbound / "mock_messages.csv"):
        found.setdefault(m["account_name"], m)
    pad = max(len(label) for label in labels) + 2
    width = (MAX_WIDTH or 120) - 4 - pad
    for n, name in enumerate(args.accounts.split(",")):
        if n:
            print()
        m = found.get(name)
        if m is None:
            print(f"  {name}: no mock message (no request routed or alerted)")
            continue
        title, *lines = m["message"].split("\n")
        values = {label: value for label, _, value in (line.partition(": ") for line in lines)}
        values["To"] = f"{m['owner_id']} (mock: {m['channels'].replace('; ', ' and ')}, not sent)"
        for line in textwrap.wrap(title.partition("] ")[2], (MAX_WIDTH or 120) - 2):
            print(f"  {paint(line, 'head')}")
        for label in ("To", *labels):
            if label == "Closed lost recently" and label not in values:
                continue  # only a paused account's message has it
            for k, piece in enumerate(textwrap.wrap(values.get(label, ""), width) or [""]):
                if label == "Need":
                    for alert in ALERT_NAMES.values():
                        piece = piece.replace(f"({alert})", paint(f"({alert})", "alert"))
                print(f"    {paint(label.ljust(pad), 'label') if k == 0 else ' ' * pad}{piece}".rstrip())
    return 0


def context(args: argparse.Namespace) -> int:
    """request_context.csv as two tables: what was submitted on the form, and what was looked up (synthetic).
    Links are left out here; they are in the mock messages and the CSV. The stated need isn't a form field, so it is
    in the outcomes table, not here."""
    rows = _rows(args.inbound / "request_context.csv")
    if args.part == "pages":  # what came with each example request, in the newer file's shape
        out = []
        for r in rows:
            other = re.search(r"\bOther \((.*)\)$", r["stated_need"])  # the details answer behind "Other"
            details = "; ".join(t for t in (r["anything_else"], other and other[1]) if t)
            more = [("company size", r["company_size"]), ("details", details)]
            given = "; ".join(f"{k}: {v}" for k, v in more if v) or "nothing else"
            out.append([r["request_id"], r["email"], r["request_type"], given])
        print_table(["Req", "Email", "Request type", "Also given"], out)
    elif args.part == "form":
        out = []
        for r in rows:
            size = r["company_size"] or "not answered"
            if r["company_size_check"].startswith("differs"):  # both shown: the form's answer and our count
                size += f" ({r['company_size_check']})"
            out.append(
                [
                    r["request_id"],
                    r["requester_name"],
                    r["email"],
                    r["role"],
                    size,
                    r["number_of_users"],
                    r["help_topic"],
                ]
            )
        header = ["Req", "Requester", "Email", "Role", "Company size", "Users", "Help topic"]
        print_table(header, out)
    else:
        out = []
        for r in rows:
            found = r["lookup"] in ("found", "from the request")
            title = r["job_title"] if found else r["lookup"]
            source = r.get("department_source", "")
            dept = f"{r['department']} ({'contact' if source == 'contact record' else source})" if source else ""
            title = ", ".join(v for v in (title, dept) if v)
            industry = r["industry"] or ("" if found else r["lookup"])
            country = r["country"] or ("" if found else r["lookup"])
            out.append([r["request_id"], title, industry, country, r["plans_on_domain"], r["last_closed_lost"]])
        header = ["Req", "Title, department", "Industry", "Country", "Plans on this domain", "Last closed lost"]
        print_table(header, out)
    return 0


def owned(args: argparse.Namespace) -> int:
    """Requests from accounts that already have an owner for them: an open opportunity's AE, or an Enterprise
    customer's CSM. Each alerts that owner; none of them is routed. No single owner: no alert, and a RevOps row."""
    alerts, types = _request_alerts(args.inbound), _request_types(args.inbound)
    rows = []

    def add(r: dict, who: str, why: str) -> None:
        rid = r["request_id"]
        rows.append([rid, r["account_name"], types[rid], who, why, alerts.get(rid, "no alert")])

    for r in _rows(args.inbound / "existing_conversations.csv"):
        why = f"open opportunity, expected close {r['expected_close_date']}"
        add(r, f"{r['owner_id']} (AE)" if r["owner_id"] else "no single current AE", why)
    for r in _rows(args.inbound / "customer_requests.csv"):
        csm = r["cs_owner_id"] or "no one assigned"
        why = f"account with a Closed Won deal ({r['won_date']}); not an expansion request"
        add(r, f"{csm} (CSM)", why)
    header = ["Request", "Account", "Request type", "Who has it", "Why", "Alert"]
    print_table(header, sorted(rows), styles={"Alert": _paint_alert})
    return 0


def _signal_accounts(folder: Path, alert: str) -> list[list[dict]]:
    """signals.csv rows that were "sent" or "held", grouped by account, in file order."""
    groups: dict[str, list[dict]] = {}
    for r in _rows(folder / "signals.csv"):
        if r["alert"] == alert:
            groups.setdefault(r["account_id"], []).append(r)
    return list(groups.values())


def signal_rules(args: argparse.Namespace) -> int:
    """One row per set of rules: segments with the same values share a row."""
    s = load_v2_settings(args.config)
    shared: dict[tuple[tuple[str, str], ...], list[str]] = {}
    for g in s.segments:
        r = g.rules
        clicks = (
            f"an admin clicked {', '.join(r.click_features)} in the last {r.click_window_days} days; no request since"
        )
        people = f"{r.min_active_people}+ people active in {s.active_window_days} days"
        spread = (
            f"{r.min_new_people}+ people signed up outside the first workspace in the last {r.spread_window_days} days"
        )
        heavy = f"a heavy user ({s.daily_active_min_days}+ dates in {s.active_window_days} days)"
        move = f"{heavy} or admin of another account"
        dip = f"a workspace of {r.dip_min_people}+ active people dictated {float(r.min_drop):.0%}+ fewer words"
        rules = (
            ("admin_clicks", clicks),
            ("workspaces", f"{r.min_workspaces}+ workspaces, each with {people}"),
            ("adoption_spread", spread),
            ("champion_move", f"{move} signed up here in the last {r.move_window_days} days"),
            ("usage_dip", f"{dip} than the week before"),
        )
        shared.setdefault(rules, []).append(g.label)
    for rules, labels in shared.items():
        print(f"  {paint(', '.join(labels), 'head')}")
        for label, value in rules:
            for k, piece in enumerate(textwrap.wrap(value, (MAX_WIDTH or 120) - 21)):
                print(f"    {paint(label.ljust(17), 'label') if k == 0 else ' ' * 17}{piece}")
    return 0


def signals(args: argparse.Namespace) -> int:
    """The high-intent alerts sent: one row per account, every signal with its evidence on its own line."""
    order = {g.label: i for i, g in enumerate(load_v2_settings(args.config).segments)}
    groups = sorted(_signal_accounts(args.evaluate, "sent"), key=lambda g: order.get(g[0]["segment"], len(order)))
    rows = [
        [
            g[0]["segment"] or "none",
            g[0]["account_name"],
            g[0]["owner_id"],
            "\n".join(f"{r['signal']}: {r['evidence']}" for r in g),
        ]
        for g in groups
    ]
    print_table(["Segment", "Account", "AE", "Signals and evidence"], rows, width=76, styles={"Account": "alert"})
    return 0


# A suggested next step per signal, for the example alert only: wording for the demo, not a rule or a tested play.
NEXT_STEP = {
    "admin_clicks": "ask the admin what they need from the feature they clicked, and offer an Enterprise walkthrough",
    "workspaces": "find who runs each workspace, and ask if they want one plan and one set of admin controls",
    "adoption_spread": "ask the first workspace's admin if they know other teams have started, and offer one rollout",
    "champion_move": "welcome them at the new company and ask how the team works today; don't quote their old usage",
    "usage_dip": "ask the admin first if the drop was planned; if not, offer Enterprise usage reporting by person, so "
    "they can see who stopped and help them",
}

NEXT_STEP_TOGETHER = {  # one step for two signals in one alert, where two separate ones would overlap
    ("admin_clicks", "workspaces"): "ask the admin what they need from the feature they clicked and who runs the other "
    "workspace, then offer one Enterprise walkthrough for both: one plan and one set of admin controls",
}


def signal_example(args: argparse.Namespace) -> int:
    """One alert as its AE would read it. A mock: nothing is sent."""
    group = next((g for g in _signal_accounts(args.evaluate, "sent") if g[0]["account_name"] == args.account), None)
    if group is None:
        print(f"  {args.account}: no high-intent alert")
        return 0
    first = group[0]
    lines = [
        ("To", f"{first['owner_id']}, the account's current Sales owner (mock: a local file, not sent)"),
        ("Account", f"{first['account_name']} ({first['account_id']}, {first['segment'] or 'no segment'})"),
    ]
    for r in group:
        dates = r["first_date"] if r["first_date"] == r["last_date"] else f"{r['first_date']} to {r['last_date']}"
        lines += [("Signal", r["signal"]), ("Dates", dates), ("Evidence", r["evidence"])]
    found = tuple(r["signal"] for r in group)
    step = NEXT_STEP_TOGETHER.get(found) or "; ".join(NEXT_STEP[name] for name in found)
    lines.append(("Next step", f"suggested: {step}"))
    pad = max(len(label) for label, _ in lines) + 2
    for label, value in lines:
        for k, piece in enumerate(textwrap.wrap(value, (MAX_WIDTH or 120) - 4 - pad)):
            print(f"    {paint(label.ljust(pad), 'label') if k == 0 else ' ' * pad}{piece}")
    return 0


def held(args: argparse.Namespace) -> int:
    """High-intent alerts held in review (not sent), with the reason. The files' label for any account with a
    Closed Won, "Enterprise customer", is shown as "Closed Won deal": it reads as a segment, and it isn't one."""
    rows = [
        [
            g[0]["segment"] or "none",
            g[0]["account_name"],
            g[0]["owner_id"] or "none",
            ", ".join(r["signal"] for r in g),
            g[0]["held_because"].replace("Enterprise customer", "Closed Won deal"),
        ]
        for g in _signal_accounts(args.evaluate, "held")
    ]
    print_table(["Segment", "Account", "AE", "Signal", "Held because"], rows, styles={"Held because": "held"})
    return 0


def thresholds(args: argparse.Namespace) -> int:
    s = load_v2_settings(args.config)
    rows = []
    for g in s.segments:
        r = g.rules

        def need(n: int, g=g, r=r) -> str:
            return f"{hot_threshold(SizeCheck(SIZE_OK, g.label, n, ''), r).min_daily:,}"

        largest = (
            f"{g.max_employees:,} employees: {need(g.max_employees)}" if g.max_employees else "any size: " + need(10**9)
        )
        rule = f"{float(r.share):.0%} of employees, at least {r.floor:,}, at most {r.cap:,}"
        rows.append(
            [
                g.label,
                _span(g),
                rule,
                f"{g.min_employees:,} employee{'s' if g.min_employees != 1 else ''}: {need(g.min_employees)}",
                largest,
            ]
        )
    print_table(["Segment", "Employees", "Daily users needed", "Smallest account", "Largest account"], rows)
    return 0


def adoption(args: argparse.Namespace) -> int:
    s = load_v2_settings(args.config)
    order = {g.label: i for i, g in enumerate(s.segments)}
    metrics = {m["account_id"]: m for m in _rows(args.evaluate / "account_metrics.csv")}
    rows = []
    for a in _rows(args.evaluate / "alerts.csv"):
        m = metrics[a["account_id"]]
        employees = f"{int(m['employees']):,}" if m["employees"].isdigit() else "not valid"
        rows.append(
            (
                order.get(a["segment"], len(order)),
                [
                    a["segment"] or "none",
                    a["account_name"],
                    employees,
                    a["owner_id"],
                    f"{int(m['daily_contacts_window']):,}",
                    f"{int(m['adoption_threshold']):,}",
                ],
            )
        )
    print_table(
        ["Segment", "Account", "Employees", "AE", "Daily users (10+ dates in 14 days)", "Needed"],
        [row for _, row in sorted(rows, key=lambda x: x[0])],
        styles={"Account": "alert"},
    )
    return 0


def sizes(args: argparse.Namespace) -> int:
    """Each segment's high-fit cutoff, worked out from the accounts in this data."""
    s = load_v2_settings(args.config)
    fit = high_fit([a["employee_count"] for a in _rows(args.data / "accounts.csv")], s)
    rows = []
    for g in s.segments:
        f = fit[g.label]
        smallest = f"{f.minimum:,}" if f.minimum is not None else "none"
        share = f"{float(g.rules.high_fit_share):.0%}"
        what = "any new user or workspace" if g.rules.account_signups else "high-fit contacts only"
        rows.append([g.label, str(f.ranked), share, str(f.places), smallest, what])
    header = ["Segment", "Accounts ranked", "Top share", "High-fit", "Smallest", "Alerts at these accounts on"]
    print_table(header, rows)
    return 0


TRIGGERS = {
    "high_fit_contact": "a high-fit contact signed up",
    "new_account_user": "the account's first user signed up",
    "new_workspace": "a new workspace started",
}


def _triggers(row: dict) -> str:
    return " and ".join(TRIGGERS[t] for t in row["triggers"].split(";"))


def high_fit_signals(args: argparse.Namespace) -> int:
    """Today's high-fit alerts, each as its AE would read it. A mock: nothing is sent."""
    rows = _rows(args.high_fit / "high_fit_alerts.csv")
    if not rows:
        print("  (none today)")
    for n, r in enumerate(rows):
        if n:
            print()
        size = f"{int(r['employees']):,} employees" if r["employees"] else "no employee count"
        fit = "a high-fit account" if r["high_fit_account"] == "yes" else "not a high-fit account"
        lines = [
            ("To", f"{r['owner_id']}, the account's current Sales owner (mock: a local file, not sent)"),
            ("Account", f"{r['account_name']} ({r['account_id']}, {r['segment'] or 'no segment'}, {size}; {fit})"),
            ("Today", _triggers(r)),
            ("Who", r["people"]),
            ("Why", r["reason"]),
        ]
        for label, value in lines:
            for k, piece in enumerate(textwrap.wrap(value, (MAX_WIDTH or 120) - 13)):
                piece = paint(piece, "alert") if label == "Today" else piece
                print(f"    {paint(label.ljust(9), 'label') if k == 0 else ' ' * 9}{piece}")
    return 0


NO_ALERT = {  # not_alerted.csv's reasons, in words
    "upper_market_contacts_only": "this segment alerts on high-fit contacts only",
    "invalid_employee_count": "invalid employee count",
    "small_org": "a small org: no rep, to protect AE time",
    "no_clear_owner": "no single clear AE",
    "duplicate_identity": "a duplicate contact identity",
    "open_opportunity": "open opportunity",
    "enterprise_customer": "Closed Won deal",
    "closed_lost_recently": "closed lost recently",
    "high_intent_alert_sent": "already has a high-intent alert in this run",
    "adoption_alert_sent": "already has an adoption alert in this run",
    "stated_need_alert_sent": "already has a stated-need alert in this run",
}


def no_high_fit(args: argparse.Namespace) -> int:
    """Today's high-fit sign-ups with no alert, and why."""
    rows = [
        [r["segment"] or "none", r["account_name"], _triggers(r), r["people"], "; ".join(map(NO_ALERT.get, why))]
        for r in _rows(args.high_fit / "not_alerted.csv")
        for why in [r["reason"].split(";")]
    ]
    print_table(["Segment", "Account", "Today", "Who", "Why no alert"], rows, styles={"Why no alert": "held"})
    return 0


def small_orgs(args: argparse.Namespace) -> int:
    rows = [
        [r["request_id"], r["company"], r["size"], r["stated_need"], r["handled_by"]]
        for r in _rows(args.inbound / "self_serve.csv")
    ]
    print_table(["Request", "Company", "Employees", "Asked about", "Goes to"], rows)
    return 0


def main(argv: list[str] | None = None) -> int:
    global MAX_WIDTH
    parser = argparse.ArgumentParser(prog="python -m pql_scorer.v2.show")
    parser.add_argument("--max-width", type=int, default=None, help="no printed line wider than this")
    sub = parser.add_subparsers(dest="command", required=True)
    t = sub.add_parser("table")
    t.add_argument("file", type=Path)
    t.add_argument("--cols")
    t.add_argument("--labels")
    t.add_argument(
        "--request-types", type=Path, help="a route-inbound-v2 folder: adds a request_type column, by request_id"
    )
    t.add_argument("--where", action="append", default=[])
    t.add_argument("--color", action="append", default=[], help=f"LABEL=STYLE; styles: {', '.join(CODES)}")
    o = sub.add_parser("overview")
    o.add_argument("--data", type=Path, required=True)
    o.add_argument("--config", type=Path, required=True)
    b = sub.add_parser("set-bands")
    b.add_argument("--config", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("bands", nargs="+")
    d = sub.add_parser("set-as-of")
    d.add_argument("--config", type=Path, required=True)
    d.add_argument("--out", type=Path, required=True)
    d.add_argument("date", type=date.fromisoformat)
    sub.add_parser("requests").add_argument("file", type=Path)
    i = sub.add_parser("inbound")
    i.add_argument("--inbound", type=Path, required=True)
    i.add_argument("--no-message", action="store_true", help="leave out the mock message column")
    msg = sub.add_parser("messages")
    msg.add_argument("--inbound", type=Path, required=True)
    msg.add_argument("--accounts", required=True, help="account names, comma-separated")
    msg.add_argument("--full", action="store_true", help="every line, the form answers and plans too")
    sub.add_parser("outcomes").add_argument("--inbound", type=Path, required=True)
    sub.add_parser("thresholds").add_argument("--config", type=Path, required=True)
    a = sub.add_parser("adoption")
    a.add_argument("--evaluate", type=Path, required=True)
    a.add_argument("--config", type=Path, required=True)
    for name in ("signal-rules", "signals", "signal-example"):
        p = sub.add_parser(name)
        if name != "signal-example":
            p.add_argument("--config", type=Path, required=True)
        else:
            p.add_argument("--account", required=True, help="the account's name")
        if name != "signal-rules":
            p.add_argument("--evaluate", type=Path, required=True)
    z = sub.add_parser("sizes")
    z.add_argument("--config", type=Path, required=True)
    z.add_argument("--data", type=Path, required=True)
    c = sub.add_parser("context")
    c.add_argument("--inbound", type=Path, required=True)
    c.add_argument("--part", choices=("pages", "form", "lookup"), required=True)
    sub.add_parser("owned").add_argument("--inbound", type=Path, required=True)
    sub.add_parser("held").add_argument("--evaluate", type=Path, required=True)
    for name in ("high-fit", "no-high-fit"):
        sub.add_parser(name).add_argument("--high-fit", type=Path, required=True)
    sub.add_parser("small-orgs").add_argument("--inbound", type=Path, required=True)
    args = parser.parse_args(argv)
    MAX_WIDTH = args.max_width
    commands = {
        "table": table,
        "overview": overview,
        "set-bands": set_bands,
        "set-as-of": set_as_of,
        "requests": requests,
        "inbound": inbound,
        "thresholds": thresholds,
        "adoption": adoption,
        "signal-rules": signal_rules,
        "signals": signals,
        "signal-example": signal_example,
        "sizes": sizes,
        "high-fit": high_fit_signals,
        "no-high-fit": no_high_fit,
        "small-orgs": small_orgs,
        "outcomes": outcomes,
        "messages": messages,
        "context": context,
        "owned": owned,
        "held": held,
    }
    return commands[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
