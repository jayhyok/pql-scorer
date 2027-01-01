"""Command line entry point: ``pql-scorer <command>``."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

from pql_scorer import alerts as alerts_mod
from pql_scorer import alerts_data
from pql_scorer import generate as gen
from pql_scorer.config import ConfigError, load_config
from pql_scorer.diff import compare, format_diff
from pql_scorer.load import DataError, load
from pql_scorer.score import RunWriteError, check_can_save, format_report, score_accounts, write_run
from pql_scorer.v2 import context as v2_context
from pql_scorer.v2 import evaluate as v2_evaluate
from pql_scorer.v2 import generate as v2_generate
from pql_scorer.v2 import high_fit as v2_high_fit
from pql_scorer.v2 import inbound as v2_inbound
from pql_scorer.v2.settings import load_v2_settings


def _request_dates(path: Path | None, data, settings):
    """account_id -> request dates for the admin_clicks signal, or None without a requests file."""
    if path is None:
        return None
    requests, _ = v2_inbound.load_requests(path)
    return v2_inbound.request_dates(requests, data, settings)


def _print_not_run(not_run: dict[str, str]) -> None:
    for signal, why in not_run.items():
        print(f"  signal not run: {signal}: {why}")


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

    score = commands.add_parser("score", help="Rank accounts and write the run to runs/.")
    score.add_argument("--data", type=Path, default=Path("data"), help="Input folder (default: %(default)s).")
    score.add_argument("--config", type=Path, default=Path("config.yaml"), help="Config file (default: %(default)s).")
    score.add_argument("--runs", type=Path, default=Path("runs"), help="Output folder (default: %(default)s).")
    score.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=None,
        help="Score as of this day, YYYY-MM-DD (default: the latest event date).",
    )
    score.add_argument(
        "--only-new",
        action="store_true",
        help="Print only accounts new to the top list since the previous run (the run file still has all).",
    )
    score.add_argument(
        "--allow-outside-observed-range",
        action="store_true",
        help="Save the run even if --as-of is outside the dates of the observed usage events "
        "(for example a genuinely quiet period). Without it, such a run is refused and nothing is saved.",
    )

    alerts_gen = commands.add_parser(
        "generate-alerts-data", help="Write synthetic inputs for the four product-signal alerts."
    )
    alerts_gen.add_argument(
        "--seed", type=int, default=alerts_data.DEFAULT_SEED, help="Random seed (default: %(default)s)."
    )
    alerts_gen.add_argument(
        "--out", type=Path, default=Path("data/alerts"), help="Output folder (default: %(default)s)."
    )
    alerts_gen.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=alerts_data.DEFAULT_AS_OF,
        help="Last day of usage history, YYYY-MM-DD (default: %(default)s).",
    )

    alerts = commands.add_parser(
        "alerts", help="Fire the four alerts, rank them, route them, and give each a one-line reason."
    )
    alerts.add_argument("--data", type=Path, default=Path("data/alerts"), help="Input folder (default: %(default)s).")
    alerts.add_argument("--config", type=Path, default=Path("config.yaml"), help="Config file (default: %(default)s).")
    alerts.add_argument("--runs", type=Path, default=Path("runs"), help="Output folder (default: %(default)s).")
    alerts.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=None,
        help="Evaluate as of this day, YYYY-MM-DD (default: the latest usage date).",
    )

    v2_gen = commands.add_parser(
        "generate-v2-data", help="Write v2 synthetic accounts, contacts and fixtures (Day 3: data only)."
    )
    v2_gen.add_argument(
        "--seed", type=int, default=v2_generate.DEFAULT_SEED, help="Random seed (default: %(default)s)."
    )
    v2_gen.add_argument(
        "--out", type=Path, default=Path("data/v2"), help="New output folder; existing files are never replaced."
    )
    v2_gen.add_argument("--config", type=Path, default=Path("config.yaml"), help="Config file (default: %(default)s).")
    v2_gen.add_argument(
        "--demo",
        action="store_true",
        help="Also add the demo accounts (A-2001 up) after every base row; the base rows are unchanged.",
    )

    v2_eval = commands.add_parser(
        "evaluate-v2",
        help="Evaluate v2 data into local mock outputs: high-intent alerts, review queue, mock CRM updates.",
    )
    v2_eval.add_argument("--data", type=Path, default=Path("data/v2"), help="Input folder (default: %(default)s).")
    v2_eval.add_argument("--config", type=Path, default=Path("config.yaml"), help="Config file (default: %(default)s).")
    v2_eval.add_argument(
        "--out", type=Path, default=None, help="New output folder (default: runs/v2/<as-of>); never replaced."
    )
    v2_eval.add_argument(
        "--requests",
        type=Path,
        default=None,
        help="The Talk to Sales requests CSV: needed for the admin_clicks signal, which stops once an account asks.",
    )

    inbound = commands.add_parser(
        "route-inbound-v2",
        help="Match synthetic inbound requests to known contacts: mock owner routing or human review (Day 5).",
    )
    inbound.add_argument("--data", type=Path, default=Path("data/v2"), help="v2 data folder (default: %(default)s).")
    inbound.add_argument("--requests", type=Path, required=True, help="Requests CSV (keep it in its own folder).")
    inbound.add_argument(
        "--as-of", type=date.fromisoformat, required=True, help="Routing date, YYYY-MM-DD (required, no default)."
    )
    inbound.add_argument("--config", type=Path, default=Path("config.yaml"), help="Config file (default: %(default)s).")
    inbound.add_argument(
        "--enrichment",
        type=Path,
        default=None,
        help="Synthetic lookup CSV by request_id (display only); without it requests show 'not looked up'.",
    )
    inbound.add_argument(
        "--out", type=Path, default=None, help="New output folder (default: runs/v2/inbound_<as-of>); never replaced."
    )

    fit_cmd = commands.add_parser(
        "high-fit-alerts-v2",
        help="v2 high-fit signals: a real-time alert for each high-fit account or contact that signed up on the "
        "as-of day. Local files only.",
    )
    fit_cmd.add_argument(
        "--data", type=Path, required=True, help="A folder written by generate-v2-data (never modified)."
    )
    fit_cmd.add_argument("--config", type=Path, default=Path("config.yaml"), help="Config file (default: %(default)s).")
    fit_cmd.add_argument(
        "--out", type=Path, default=None, help="New output folder (default: runs/v2/high_fit_<as-of>); never replaced."
    )
    fit_cmd.add_argument(
        "--inbound",
        type=Path,
        default=None,
        help="A route-inbound-v2 output folder: an account with a stated-need alert there gets no second alert.",
    )
    fit_cmd.add_argument(
        "--requests",
        type=Path,
        default=None,
        help="The same requests CSV as evaluate-v2, so an account with an admin_clicks alert gets no second alert.",
    )

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="warning: %(message)s", stream=sys.stderr)

    if args.command == "generate":
        summary = gen.generate(args.out, seed=args.seed, as_of=args.as_of)
        print(
            f"Wrote {summary.accounts} accounts, {summary.users} users and "
            f"{summary.events} events to {summary.out_dir}/"
        )
        return 0

    if args.command == "generate-alerts-data":
        summary = alerts_data.generate(args.out, seed=args.seed, as_of=args.as_of)
        print(
            f"Wrote {summary.accounts} accounts, {summary.users} users and "
            f"{summary.usage_rows} usage rows to {summary.out_dir}/"
        )
        return 0

    if args.command == "generate-v2-data":
        try:
            v2_settings = load_v2_settings(args.config)
            summary = v2_generate.generate(args.out, v2_settings, seed=args.seed, demo=args.demo)
        except (ConfigError, v2_generate.UnsupportedSettingsError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(
            f"Wrote {summary.accounts} accounts, {summary.contacts} contacts and "
            f"{summary.usage_rows} usage rows to {summary.out_dir}/ (as of {v2_settings.as_of}, a placeholder)"
        )
        return 0

    if args.command == "evaluate-v2":
        try:
            v2_settings = load_v2_settings(args.config)
            data = v2_evaluate.load_v2_data(args.data, v2_settings)
            asked = _request_dates(args.requests, data, v2_settings)
            v2_result = v2_evaluate.evaluate_v2(data, v2_settings, asked)
            out = args.out or Path("runs") / "v2" / v2_settings.as_of.isoformat()
            path = v2_evaluate.write_v2_outputs(v2_result, out, args.data, args.requests)
        except (ConfigError, v2_evaluate.V2DataError, v2_inbound.RequestDataError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        changed = sum(1 for row in v2_result.crm if row["changed"])
        print(
            f"v2 as of {v2_settings.as_of} (placeholder): {len(v2_result.alerts)} alert(s), "
            f"{len(v2_result.review)} review item(s), {changed} mock CRM change(s). Local mock outputs only."
        )
        for row in v2_result.alerts:
            print(
                f"  {row['alert']} -> {row['owner_id']}: {row['account_name']} ({row['account_id']}): {row['reason']}"
            )
        _print_not_run(v2_result.not_run)
        print(f"Wrote {path}/")
        return 0

    if args.command == "high-fit-alerts-v2":
        try:
            v2_settings = load_v2_settings(args.config)
            data = v2_evaluate.load_v2_data(args.data, v2_settings)
            stated = v2_high_fit.load_stated_need_alerts(args.inbound, data) if args.inbound else None
            asked = _request_dates(args.requests, data, v2_settings)
            fit = v2_high_fit.high_fit_alerts(data, v2_settings, stated, asked)
            out = args.out or Path("runs") / "v2" / f"high_fit_{v2_settings.as_of.isoformat()}"
            path = v2_high_fit.write_high_fit_outputs(fit, out, args.data, args.inbound, args.requests)
        except (
            ConfigError,
            v2_evaluate.V2DataError,
            v2_high_fit.InboundAlertsError,
            v2_inbound.RequestDataError,
            OSError,
        ) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(
            f"High-fit signals for sign-ups on {v2_settings.as_of} (placeholder today): {len(fit.alerts)} alert(s), "
            f"{len(fit.not_alerted)} sign-up(s) with no alert. Local mock outputs only, nothing is sent."
        )
        for row in fit.alerts:
            print(
                f"  {row['alert']} -> {row['owner_id']}: {row['account_name']} ({row['account_id']}): {row['reason']}"
            )
        _print_not_run(fit.not_run)
        print(f"Wrote {path}/")
        return 0

    if args.command == "route-inbound-v2":
        try:
            v2_settings = load_v2_settings(args.config)
            out = args.out or Path("runs") / "v2" / f"inbound_{args.as_of.isoformat()}"
            result, path = v2_inbound.run(
                args.data, args.requests, v2_settings, args.as_of, out, enrichment_path=args.enrichment
            )
        except (
            ConfigError,
            v2_evaluate.V2DataError,
            v2_inbound.RequestDataError,
            v2_context.EnrichmentError,
            OSError,
        ) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        csm_alerts = sum(1 for a in result.alerts if a["alert_type"] == v2_inbound.CUSTOMER_REQUEST_ALERT)
        print(
            f"Inbound as of {args.as_of}: {len(result.routed)} routed to an AE "
            f"({sum(1 for r in result.routed if not r['account_id'])} of them new companies), "
            f"{len(result.self_serve)} small org(s) to self-serve or the sales agent, "
            f"{len(result.support)} to Support, "
            f"{len(result.existing)} existing conversation(s), {len(result.customer)} for the CSM, "
            f"{len(result.review)} for RevOps review, {len(result.alerts) - csm_alerts} alert(s) to an AE, "
            f"{csm_alerts} to a CSM, "
            f"{len(result.messages)} mock message(s) (never sent). Synthetic mock routing only."
        )
        print(f"Wrote {path}/")
        return 0

    if args.command == "alerts":
        try:
            settings = alerts_mod.load_alert_settings(args.config)
            companies = alerts_mod.load_companies(args.data, settings)
            result = alerts_mod.evaluate(companies, settings, args.as_of)
            path = alerts_mod.write_alerts(result, args.runs)
        except (ConfigError, alerts_mod.AlertDataError, ValueError, KeyError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(alerts_mod.format_report(result))
        print(f"\nWrote {path}")
        return 0

    try:
        config = load_config(args.config)
        data = load(args.data, config)
        result = score_accounts(data, config, args.as_of)
        check_can_save(result, args.allow_outside_observed_range)
        diff = compare(result, args.runs)
    except (ConfigError, DataError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        top_path, training_path = write_run(
            result, args.runs, diff.new, allow_outside_observed_range=args.allow_outside_observed_range
        )
    except RunWriteError as exc:  # the save failed and so did its undo: say exactly what may be wrong
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:  # the save failed and was undone
        print(
            f"error: can't save the run to {args.runs}: {exc.strerror or exc}. "
            f"The run files for {result.as_of.isoformat()} are as they were.",
            file=sys.stderr,
        )
        return 2
    if args.only_new:
        print(format_diff(diff, result, only_new=True))
    else:
        print(format_report(result, config))
        print()
        print(format_diff(diff, result))
    print(f"\nWrote {top_path} and {training_path}")
    return 0
