"""Small readable tables for the v2 demo (``demo_v2.sh``). Display only: it decides nothing.

    python -m pql_scorer.v2.show table FILE [--cols a,b] [--labels A,B] [--where col=value ...]
    python -m pql_scorer.v2.show overview --data <v2 data> --config config.yaml
    python -m pql_scorer.v2.show set-bands --config IN --out OUT LABEL=MIN-MAX [LABEL=MIN-MAX ...]
    python -m pql_scorer.v2.show requests FILE                      the form fields, as received
    python -m pql_scorer.v2.show inbound --inbound <route-inbound-v2 out>   routed + alerts + mock messages
    python -m pql_scorer.v2.show thresholds --config config.yaml    each segment's adoption rule
    python -m pql_scorer.v2.show adoption --evaluate <evaluate-v2 out> --config config.yaml
    python -m pql_scorer.v2.show sizes --config config.yaml         the warm outbound list's size minimums
    python -m pql_scorer.v2.show growth --growth <growth-list-v2 out> --data <v2 data>
    python -m pql_scorer.v2.show messages --inbound <out> --accounts "Elm Partners,UnknownCo"   example messages
    python -m pql_scorer.v2.show reasons FILE                       left_off.csv as a count per reason
    python -m pql_scorer.v2.show context --inbound <out> --part form|lookup   request_context.csv, two views
    python -m pql_scorer.v2.show owned --inbound <out>              existing conversations and customer requests
    python -m pql_scorer.v2.show held --evaluate <evaluate-v2 out>  adoption alerts held, and why

``--max-width N`` (before the subcommand) keeps every printed line within N characters: the widest columns
wrap more narrowly until the table fits (the demo's short mode, 2026-12-30).

Colors (2026-12-31) are on only in a terminal; see ``pql_scorer.v2.color`` for NO_COLOR and DEMO_COLOR.

``set-bands`` writes a changed copy of a config to a new file (it never replaces one), moving only the named
segments' employee ranges; every rule value stays as it was.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import textwrap
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import yaml

from pql_scorer.v2.color import CODES, paint
from pql_scorer.v2.settings import SIZE_OK, SizeCheck, hot_threshold, load_v2_settings, segment_for

WIDTH = 64  # longer cells wrap onto more lines
MAX_WIDTH: int | None = None  # set by --max-width: no printed line is wider than this
Style = str | Callable[[str], str]  # a column's color: one style, or a function that colors one laid-out line
MESSAGE_LABELS = re.compile(  # the labels that start a line of a mock message
    r"^(Why you|Need|Requester|Form answers|Company|Usage|Plans on this domain|Last closed lost|Closed lost recently):"
)
EXAMPLE_LABELS = ("Why you", "Need", "Requester", "Company", "Usage", "Last closed lost")  # after "To"


def _rows(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _wrap(value: object, width: int) -> list[str]:
    """A cell's lines: each line of the value (a mock message has several) wrapped to the width."""
    return [line for part in str(value).split("\n") for line in (textwrap.wrap(part, width) or [""])]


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
    """One table for every routed request: the AE, the account, the need, whether it alerted, and (unless
    ``--no-message``) the mock message."""
    alerts = {rid: a for a in _rows(args.inbound / "alerts.csv") for rid in a["request_ids"].split(";")}
    rows = []
    for m in _rows(args.inbound / "mock_messages.csv"):
        alert = "stated-need alert" if m["request_id"] in alerts else "no alert"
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
    header = ["Request", "AE", "Account", "Stated need", "Alert", "Mock message (email + Slack, not sent)"]
    if args.no_message:
        header, rows = header[:-1], [row[:-1] for row in rows]
    print_table(header, rows, width=46, styles={header[-1]: _paint_label, "Alert": _paint_alert})
    return 0


def messages(args: argparse.Namespace) -> int:
    """Example mock messages (never sent: a local file only), one for each named account: its first routed request,
    as an aligned label and value list. The form answers and plans are left out; mock_messages.csv has it all."""
    found: dict[str, dict] = {}
    for m in _rows(args.inbound / "mock_messages.csv"):
        found.setdefault(m["account_name"], m)
    pad = max(len(label) for label in EXAMPLE_LABELS) + 2
    width = (MAX_WIDTH or 120) - 4 - pad
    for n, name in enumerate(args.accounts.split(",")):
        if n:
            print()
        m = found.get(name)
        if m is None:
            print(f"  {name}: no mock message (no routed request)")
            continue
        title, *lines = m["message"].split("\n")
        values = {label: value for label, _, value in (line.partition(": ") for line in lines)}
        values["To"] = f"{m['owner_id']} (mock: {m['channels'].replace('; ', ' and ')}, not sent)"
        for line in textwrap.wrap(title.partition("] ")[2], (MAX_WIDTH or 120) - 2):
            print(f"  {paint(line, 'head')}")
        for label in ("To", *EXAMPLE_LABELS):
            for k, piece in enumerate(textwrap.wrap(values.get(label, ""), width) or [""]):
                if label == "Need":
                    piece = piece.replace("(stated-need alert)", paint("(stated-need alert)", "alert"))
                print(f"    {paint(label.ljust(pad), 'label') if k == 0 else ' ' * pad}{piece}".rstrip())
    return 0


def context(args: argparse.Namespace) -> int:
    """request_context.csv as two tables: what was submitted on the form, and what was looked up (synthetic).
    Links are left out here; they are in the mock messages and the CSV. The form table names the stated needs
    only: the text behind Other is in the routed, Support and review tables."""
    rows = _rows(args.inbound / "request_context.csv")
    if args.part == "form":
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
                    re.sub(r"\bOther \(.*\)$", "Other", r["stated_need"]),
                ]
            )
        header = ["Req", "Requester", "Email", "Role", "Company size", "Users", "Help topic", "Stated need"]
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
    customer's customer engagement manager. None of them is routed, alerted or messaged."""
    rows = []
    for r in _rows(args.inbound / "existing_conversations.csv"):
        why = f"open opportunity, expected close {r['expected_close_date']}"
        rows.append([r["request_id"], r["account_name"], f"{r['owner_id'] or 'no current AE'} (AE)", why])
    for r in _rows(args.inbound / "customer_requests.csv"):
        cem = r["cs_owner_id"] or "no one assigned"
        why = f"Enterprise customer (won {r['won_date']}); not an expansion request"
        rows.append([r["request_id"], r["account_name"], f"{cem} (customer engagement manager)", why])
    print_table(["Request", "Account", "Who has it", "Why"], sorted(rows))
    return 0


def held(args: argparse.Namespace) -> int:
    """Adoption alerts held in review (not sent), with the reason in brackets in the review detail."""
    metrics = {m["account_id"]: m for m in _rows(args.evaluate / "account_metrics.csv")}
    rows = []
    for r in _rows(args.evaluate / "review_queue.csv"):
        if r["reason_code"] != "adoption_alert_held":
            continue
        m = metrics.get(r["subject"], {})
        why = r["detail"].partition("(")[2].partition(")")[0]
        rows.append(
            [m.get("size_tier", "") or "none", m.get("account_name", r["subject"]), m.get("sales_owner", ""), why]
        )
    print_table(["Segment", "Account", "AE", "Held because"], rows, styles={"Held because": "held"})
    return 0


def reasons(args: argparse.Namespace) -> int:
    """A left_off.csv as one row per reason with its account count; an account can have several reasons."""
    rows = _rows(args.file)
    counts = Counter(reason for r in rows for reason in r["reason"].split(";") if reason)
    print_table(["Reason", "Accounts"], [[reason, str(n)] for reason, n in sorted(counts.items())])
    print(f"\n  {len(rows)} accounts left off in all.")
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
    s = load_v2_settings(args.config)
    rows = []
    for g in s.segments:
        r = g.rules
        minimum = f"{r.growth_list_min_employees:,}" if r.growth_list_min_employees is not None else "none"
        rows.append([g.label, _span(g), minimum, str(r.growth_list_max)])
    print_table(["Segment", "Employees", "List minimum (employees)", "Most accounts per AE"], rows)
    return 0


def growth(args: argparse.Namespace) -> int:
    names = {a["account_id"]: (a["account_name"], a["employee_count"]) for a in _rows(args.data / "accounts.csv")}
    rows = []
    for r in _rows(args.growth / "growth_list.csv"):
        name, employees = names[r["account_id"]]
        change = int(r["change"])
        rows.append(
            [
                r["owner_id"],
                r["segment"],
                r["rank"],
                f"{name} ({r['account_id']})",
                f"{int(employees):,}",
                r["active_people_now"],
                f"{change:+d}",
                f"last {r['days_compared']} days",
            ]
        )
    print_table(["AE", "Segment", "Rank", "Account", "Employees", "People now", "Change", "Time period"], rows)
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
    t.add_argument("--where", action="append", default=[])
    t.add_argument("--color", action="append", default=[], help=f"LABEL=STYLE; styles: {', '.join(CODES)}")
    o = sub.add_parser("overview")
    o.add_argument("--data", type=Path, required=True)
    o.add_argument("--config", type=Path, required=True)
    b = sub.add_parser("set-bands")
    b.add_argument("--config", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("bands", nargs="+")
    sub.add_parser("requests").add_argument("file", type=Path)
    i = sub.add_parser("inbound")
    i.add_argument("--inbound", type=Path, required=True)
    i.add_argument("--no-message", action="store_true", help="leave out the mock message column")
    msg = sub.add_parser("messages")
    msg.add_argument("--inbound", type=Path, required=True)
    msg.add_argument("--accounts", required=True, help="account names, comma-separated")
    sub.add_parser("reasons").add_argument("file", type=Path)
    sub.add_parser("thresholds").add_argument("--config", type=Path, required=True)
    a = sub.add_parser("adoption")
    a.add_argument("--evaluate", type=Path, required=True)
    a.add_argument("--config", type=Path, required=True)
    sub.add_parser("sizes").add_argument("--config", type=Path, required=True)
    c = sub.add_parser("context")
    c.add_argument("--inbound", type=Path, required=True)
    c.add_argument("--part", choices=("form", "lookup"), required=True)
    sub.add_parser("owned").add_argument("--inbound", type=Path, required=True)
    sub.add_parser("held").add_argument("--evaluate", type=Path, required=True)
    g = sub.add_parser("growth")
    g.add_argument("--growth", type=Path, required=True)
    g.add_argument("--data", type=Path, required=True)
    args = parser.parse_args(argv)
    MAX_WIDTH = args.max_width
    commands = {
        "table": table,
        "overview": overview,
        "set-bands": set_bands,
        "requests": requests,
        "inbound": inbound,
        "thresholds": thresholds,
        "adoption": adoption,
        "sizes": sizes,
        "growth": growth,
        "messages": messages,
        "reasons": reasons,
        "context": context,
        "owned": owned,
        "held": held,
    }
    return commands[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
