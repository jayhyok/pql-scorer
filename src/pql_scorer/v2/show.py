"""Small readable tables for the v2 demo (``demo_v2.sh``). Display only: it decides nothing.

    python -m pql_scorer.v2.show table FILE [--cols a,b] [--labels A,B] [--where col=value ...]
    python -m pql_scorer.v2.show overview --data <v2 data> --config config.yaml
    python -m pql_scorer.v2.show set-bands --config IN --out OUT LABEL=MIN-MAX [LABEL=MIN-MAX ...]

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

from pql_scorer.v2.settings import load_v2_settings, segment_for

WIDTH = 64  # longer cells wrap onto more lines


def _rows(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def print_table(header: list[str], rows: list[list[str]]) -> None:
    if not rows:
        print("  (none)")
        return
    cells = [[textwrap.wrap(str(v), WIDTH) or [""] for v in row] for row in rows]
    widths = [max([len(h)] + [len(line) for row in cells for line in row[i]]) for i, h in enumerate(header)]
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pql_scorer.v2.show")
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
    args = parser.parse_args(argv)
    return {"table": table, "overview": overview, "set-bands": set_bands}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
