"""Command line entry point: ``pql-scorer <command>``."""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from pql_scorer import generate as gen


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pql-scorer",
        description="Turn product-usage data into a ranked list of accounts sales should talk to.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    generate = commands.add_parser("generate", help="Write synthetic users, events and accounts CSVs.")
    generate.add_argument("--seed", type=int, default=gen.DEFAULT_SEED, help="Random seed (default: %(default)s).")
    generate.add_argument("--out", type=Path, default=Path("data"), help="Output folder (default: %(default)s).")
    generate.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=gen.DEFAULT_AS_OF,
        help="Last day of usage history, YYYY-MM-DD (default: %(default)s).",
    )

    args = parser.parse_args(argv)
    if args.command == "generate":
        summary = gen.generate(args.out, seed=args.seed, as_of=args.as_of)
        print(
            f"Wrote {summary.accounts} accounts, {summary.users} users and "
            f"{summary.events} events to {summary.out_dir}/"
        )
    return 0
