import csv

import pytest

from pql_scorer.config import parse_config
from pql_scorer.load import ACCOUNTS_COLUMNS, EVENTS_COLUMNS, USERS_COLUMNS

WEIGHTS = {"active_users_14d": 0.35, "wow_growth": 0.25, "paid_share": 0.2, "size_fit": 0.2}


def raw_config(**overrides):
    raw = {
        "weights": dict(WEIGHTS),
        "personal_domains": ["gmail.com", "outlook.com"],
        "domain_aliases": {"acmeio.example": "acme.example"},
    }
    raw.update(overrides)
    return raw


@pytest.fixture
def config():
    return parse_config(raw_config())


def _write(path, columns, rows):
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        writer.writerows(rows)


@pytest.fixture
def write_data(tmp_path):
    """Write accounts/users/events CSVs to a temp folder and return the folder.

    Rows are tuples in column order. Events default to one row per user.
    """

    def write(accounts, users, events=None):
        if events is None:
            events = [(u[0], "2026-12-01", 1000, 2, 0, 0, 0) for u in users]
        _write(tmp_path / "accounts.csv", ACCOUNTS_COLUMNS, accounts)
        _write(tmp_path / "users.csv", USERS_COLUMNS, users)
        _write(tmp_path / "events.csv", EVENTS_COLUMNS, events)
        return tmp_path

    return write


def user(user_id, email, plan="free"):
    return (user_id, email, "2026-01-01", plan, "2026-12-01")
