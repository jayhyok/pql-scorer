import csv

import pytest

from pql_scorer.config import parse_config
from pql_scorer.load import ACCOUNTS_COLUMNS, EVENTS_COLUMNS, USERS_COLUMNS

WEIGHTS = {"active_users_14d": 0.35, "wow_growth": 0.25, "paid_share": 0.2, "size_fit": 0.2}
SCORING = {
    "top_n": 25,
    "min_active_users": 2,
    "active_users_cap": 10,
    "growth_cap": 1.0,
    "growth_floor_words": 1000,
}
SIZE_BANDS = [
    {"up_to": 9, "fit": 0.1},
    {"up_to": 49, "fit": 0.6},
    {"up_to": 999, "fit": 1.0},
    {"up_to": 4999, "fit": 0.6},
    {"up_to": None, "fit": 0.2},
]
TRAINING = {"min_words_per_user": 3000, "max_feature_adoption": 0.2}


def raw_config(**overrides):
    raw = {
        "weights": dict(WEIGHTS),
        "scoring": dict(SCORING),
        "size_bands": [dict(b) for b in SIZE_BANDS],
        "training": dict(TRAINING),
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
