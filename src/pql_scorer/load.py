"""Read the three input CSVs and roll users up to accounts.

Each user's account is the domain of their email: lowercased, mapped through
``domain_aliases`` to the company's main domain, and dropped if it is a personal
domain. ``accounts.csv`` rows get the same treatment; rows that land on the same
domain are merged. The result is three linked collections (accounts, users,
events) that the scorer works from.
"""

from __future__ import annotations

import csv
import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from pql_scorer.config import Config, normalize_domain

log = logging.getLogger(__name__)

ACCOUNTS_COLUMNS = ("domain", "company_name", "employee_count", "industry", "has_open_opportunity")
USERS_COLUMNS = ("user_id", "email", "signup_date", "plan", "last_active_date")
EVENTS_COLUMNS = (
    "user_id",
    "date",
    "words_dictated",
    "apps_used",
    "snippets_used",
    "dictionary_words_added",
    "command_mode_used",
)
PLANS = frozenset({"free", "pro"})
TRUE_VALUES = frozenset({"true", "1", "yes"})
FALSE_VALUES = frozenset({"false", "0", "no"})


class DataError(ValueError):
    """An input file is missing or malformed."""


@dataclass
class Account:
    domain: str  # main (canonical) domain
    company_name: str
    employee_count: int | None  # None when the company isn't in accounts.csv
    industry: str | None
    has_open_opportunity: bool
    in_accounts_csv: bool
    domains: list[str] = field(default_factory=list)  # every domain merged in, main domain first
    user_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class User:
    user_id: str
    email: str
    account_domain: str
    signup_date: date
    plan: str
    last_active_date: date


@dataclass(frozen=True)
class Event:
    user_id: str
    account_domain: str
    date: date
    words_dictated: int
    apps_used: int
    snippets_used: int
    dictionary_words_added: int
    command_mode_used: int


@dataclass
class Dataset:
    accounts: dict[str, Account]  # keyed by main domain
    users: list[User]
    events: list[Event]
    personal_users_skipped: int = 0


def canonical_domain(domain: str, config: Config) -> str | None:
    """Main domain for ``domain``, or None if it is a personal domain."""
    domain = normalize_domain(domain)
    domain = config.domain_aliases.get(domain, domain)
    return None if domain in config.personal_domains else domain


def email_domain(email: str) -> str | None:
    """Lowercased domain of an email address, or None if it isn't an address."""
    local, sep, domain = email.strip().rpartition("@")
    domain = normalize_domain(domain)
    if not sep or not local or not domain:
        return None
    return domain


def load(data_dir: Path | str, config: Config) -> Dataset:
    data_dir = Path(data_dir)
    account_rows = _read_csv(data_dir / "accounts.csv", ACCOUNTS_COLUMNS)
    user_rows = _read_csv(data_dir / "users.csv", USERS_COLUMNS)
    event_rows = _read_csv(data_dir / "events.csv", EVENTS_COLUMNS)

    known_accounts = _merge_account_rows(account_rows, config)

    accounts: dict[str, Account] = {}
    users: list[User] = []
    user_account: dict[str, str] = {}
    seen_ids: set[str] = set()
    personal_skipped = 0
    for line, row in user_rows:
        where = f"users.csv line {line}"
        user_id = row["user_id"].strip()
        if not user_id:
            raise DataError(f"{where}: user_id is empty.")
        if user_id in seen_ids:
            raise DataError(f"{where}: user_id {user_id} appears more than once.")
        seen_ids.add(user_id)

        plan = row["plan"].strip().lower()
        if plan not in PLANS:
            raise DataError(f"{where}: plan must be free or pro, got {row['plan']!r}.")
        signup = _parse_date(row["signup_date"], where, "signup_date")
        last_active = _parse_date(row["last_active_date"], where, "last_active_date")

        raw_domain = email_domain(row["email"])
        if raw_domain is None:
            log.warning("%s: skipping user %s, email %r has no domain.", where, user_id, row["email"])
            continue
        domain = canonical_domain(raw_domain, config)
        if domain is None:
            personal_skipped += 1
            continue

        account = accounts.get(domain)
        if account is None:
            account = known_accounts.get(domain) or Account(
                domain=domain,
                company_name=domain,
                employee_count=None,
                industry=None,
                has_open_opportunity=False,
                in_accounts_csv=False,
                domains=[domain],
            )
            accounts[domain] = account
        if raw_domain not in account.domains:
            account.domains.append(raw_domain)
        account.user_ids.append(user_id)
        user_account[user_id] = domain
        users.append(User(user_id, row["email"].strip(), domain, signup, plan, last_active))

    events: list[Event] = []
    unknown_users: set[str] = set()
    for line, row in event_rows:
        where = f"events.csv line {line}"
        user_id = row["user_id"].strip()
        day = _parse_date(row["date"], where, "date")
        counts = [_parse_count(row[column], where, column) for column in EVENTS_COLUMNS[2:]]
        if user_id not in seen_ids:
            unknown_users.add(user_id)
            continue
        if user_id not in user_account:
            continue  # personal-email or skipped user
        events.append(Event(user_id, user_account[user_id], day, *counts))
    if unknown_users:
        log.warning(
            "events.csv: skipped events for %d user_id(s) not in users.csv: %s",
            len(unknown_users),
            ", ".join(sorted(unknown_users)[:10]),
        )

    for account in accounts.values():
        account.domains = [account.domain] + sorted(d for d in account.domains if d != account.domain)
    return Dataset(accounts=accounts, users=users, events=events, personal_users_skipped=personal_skipped)


def _merge_account_rows(rows: list[tuple[int, dict[str, str]]], config: Config) -> dict[str, Account]:
    """accounts.csv rows keyed by main domain; rows on the same main domain are merged."""
    grouped: dict[str, list[tuple[str, Account]]] = {}
    for line, row in rows:
        where = f"accounts.csv line {line}"
        raw_domain = normalize_domain(row["domain"])
        if not raw_domain:
            raise DataError(f"{where}: domain is empty.")
        domain = canonical_domain(raw_domain, config)
        if domain is None:
            log.warning("%s: skipping %s, it is a personal domain.", where, raw_domain)
            continue
        account = Account(
            domain=domain,
            company_name=row["company_name"].strip() or domain,
            employee_count=_parse_employee_count(row["employee_count"], where),
            industry=row["industry"].strip() or None,
            has_open_opportunity=_parse_bool(row["has_open_opportunity"], where, "has_open_opportunity"),
            in_accounts_csv=True,
        )
        grouped.setdefault(domain, []).append((raw_domain, account))

    merged: dict[str, Account] = {}
    for domain, entries in grouped.items():
        # The main domain's own row wins for name and size; otherwise the first row.
        primary = next((a for raw, a in entries if raw == domain), entries[0][1])
        primary.has_open_opportunity = any(a.has_open_opportunity for _, a in entries)
        primary.domains = sorted({raw for raw, _ in entries} | {domain})
        if len(entries) > 1:
            log.warning(
                "accounts.csv: merged %d rows into %s (%s); open opportunity = %s.",
                len(entries),
                domain,
                ", ".join(raw for raw, _ in entries),
                primary.has_open_opportunity,
            )
        merged[domain] = primary
    return merged


def _read_csv(path: Path, required: tuple[str, ...]) -> list[tuple[int, dict[str, str]]]:
    """Rows as (line number, row).

    Fails if the file or a required column is missing, or if a row has more or fewer
    fields than the header. Line numbers are the file's own (blank lines and quoted
    line breaks included), pointing at the line where the row starts.
    """
    try:
        f = path.open(newline="")
    except FileNotFoundError as exc:
        raise DataError(f"Input file not found: {path}") from exc
    with f:
        reader = csv.reader(f)
        header = next(reader, None)
        columns = [c.strip() for c in header or []]
        missing = [c for c in required if c not in columns]
        if missing:
            raise DataError(f"{path.name}: missing column(s) {', '.join(missing)}.")

        rows = []
        next_line = reader.line_num + 1
        for fields in reader:
            line, next_line = next_line, reader.line_num + 1
            if not fields:
                continue  # blank line
            if len(fields) != len(columns):
                raise DataError(
                    f"{path.name} line {line}: expected {len(columns)} fields to match the header, got {len(fields)}."
                )
            rows.append((line, dict(zip(columns, fields, strict=True))))
        return rows


def _parse_date(value: str, where: str, column: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise DataError(f"{where}: {column} must be a YYYY-MM-DD date, got {value!r}.") from exc


def _parse_count(value: str, where: str, column: str) -> int:
    try:
        number = int(value.strip())
    except ValueError as exc:
        raise DataError(f"{where}: {column} must be a whole number, got {value!r}.") from exc
    if number < 0:
        raise DataError(f"{where}: {column} can't be negative, got {number}.")
    return number


def _parse_employee_count(value: str, where: str) -> int | None:
    return None if not value.strip() else _parse_count(value, where, "employee_count")


def _parse_bool(value: str, where: str, column: str) -> bool:
    text = value.strip().lower()
    if text in TRUE_VALUES:
        return True
    if text in FALSE_VALUES:
        return False
    raise DataError(f"{where}: {column} must be true or false, got {value!r}.")
