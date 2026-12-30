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
    python -m pql_scorer.v2.show messages --inbound <route-inbound-v2 out> --ids D01,D04  full mock messages
    python -m pql_scorer.v2.show reasons FILE                       left_off.csv as a count per reason

``--max-width N`` (before the subcommand) keeps every printed line within N characters: the widest columns
wrap more narrowly until the table fits (the demo's short mode, 2026-12-30).

``set-bands`` writes a changed copy of a config to a new file (it never replaces one), moving only the named
segments' employee ranges; every rule value stays as it was.
"""

from __future__ import annotations

import argparse
import csv
import sys
import textwrap
from collections import Counter
from pathlib import Path

import yaml

from pql_scorer.v2.settings import SIZE_OK, SizeCheck, hot_threshold, load_v2_settings, segment_for

WIDTH = 64  # longer cells wrap onto more lines
MAX_WIDTH: int | None = None  # set by --max-width: no printed line is wider than this


def _rows(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def print_table(header: list[str], rows: list[list[str]], width: int = WIDTH) -> None:
    if not rows:
        print("  (none)")
        return
    cells = [[textwrap.wrap(str(v), width) or [""] for v in row] for row in rows]
    widths = [max([len(h)] + [len(line) for row in cells for line in row[i]]) for i, h in enumerate(header)]
    if MAX_WIDTH is not None:  # narrow the widest column, one character at a time, until the table fits
        floor = [max(len(h), 6) for h in header]
        while 2 + sum(widths) + 2 * (len(widths) - 1) > MAX_WIDTH:
            i = max(range(len(widths)), key=lambda k: (widths[k] - floor[k], widths[k]))
            if widths[i] <= floor[i]:
                break
            widths[i] -= 1
        cells = [[textwrap.wrap(str(v), widths[i]) or [""] for i, v in enumerate(row)] for row in rows]
    print("  " + "  ".join(h.ljust(w) for h, w in zip(header, widths, strict=True)).rstrip())
    print("  " + "  ".join("-" * w for w in widths))
    for row in cells:
        for k in range(max(len(c) for c in row)):
            line = [(c[k] if k < len(c) else "").ljust(w) for c, w in zip(row, widths, strict=True)]
            print("  " + "  ".join(line).rstrip())


def table(args: argparse.Namespace) -> int:
    rows = _rows(args.file)
    for cond in args.where:
        col, _, value = cond.partition("=")
        rows = [r for r in rows if r.get(col) == value]
    cols = args.cols.split(",") if args.cols else list(rows[0]) if rows else []
    labels = args.labels.split(",") if args.labels else cols
    print_table(labels, [[r[c] for c in cols] for r in rows])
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
        print_table(header[:-1], [row[:-1] for row in rows], width=46)
    else:
        print_table(header, rows, width=46)
    return 0


def messages(args: argparse.Namespace) -> int:
    """The full mock message for each named request, wrapped to the width (never sent: a local file only)."""
    wanted = args.ids.split(",")
    found = {m["request_id"]: m for m in _rows(args.inbound / "mock_messages.csv")}
    width = (MAX_WIDTH or 120) - 4
    for rid in wanted:
        m = found.get(rid)
        if m is None:
            print(f"  {rid}: no mock message (not routed)")
            continue
        print(f"  {rid} to {m['owner_id']}:")
        for line in textwrap.wrap(m["message"], width):
            print(f"    {line}")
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
    msg.add_argument("--ids", required=True, help="request IDs, comma-separated")
    sub.add_parser("reasons").add_argument("file", type=Path)
    sub.add_parser("thresholds").add_argument("--config", type=Path, required=True)
    a = sub.add_parser("adoption")
    a.add_argument("--evaluate", type=Path, required=True)
    a.add_argument("--config", type=Path, required=True)
    sub.add_parser("sizes").add_argument("--config", type=Path, required=True)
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
    }
    return commands[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
