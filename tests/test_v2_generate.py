"""v2 synthetic data (Day 3): schema shape, fixtures, boundaries, determinism and safe output.

These tests check the *inputs* and the *recorded expectations*, not the engines (the evaluator's own
tests compare its actual output with them). The helpers below measure the written CSV files directly,
independently of the generator and the evaluator.
"""

from __future__ import annotations

import copy
import csv
import dataclasses
import hashlib
import math
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path

import pytest
from adoption_on import RAW_ON

from pql_scorer import alerts_data
from pql_scorer.cli import main
from pql_scorer.v2 import generate as v2
from pql_scorer.v2.settings import (
    SIZE_INVALID,
    SIZE_MISSING,
    classify_employee_count,
    load_v2_settings,
    parse_v2_settings,
)

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
SEEDS = (1, 11, 42, 99, 2026)
FIXTURE_IDS = {"A-0001", "A-0002", "A-0003", "A-0004", "A-0005", "A-0006"}


@pytest.fixture(scope="module")
def settings():
    return load_v2_settings(REPO_CONFIG)


@pytest.fixture(scope="module")
def default_dir(tmp_path_factory, settings):
    out = tmp_path_factory.mktemp("v2") / "data"
    v2.generate(out, settings)
    return out


def _read(folder: Path, name: str) -> list[dict]:
    with (folder / name).open(newline="") as f:
        return list(csv.DictReader(f))


def _header(folder: Path, name: str) -> list[str]:
    with (folder / name).open(newline="") as f:
        return next(csv.reader(f))


def _snapshot(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())}


# --- independent measurement (test-only; not the Day 4 engine) --------------------------------


def _group(contact: dict) -> str:
    return contact["account_id"] or "inbound:" + contact["email"].rpartition("@")[2]


def _measure(folder: Path, s) -> tuple[dict[str, Counter], dict[str, tuple[int, int]]]:
    """Daily users per (group, team) in the active window, and (prior, last) words per group."""
    contacts = {c["contact_id"]: c for c in _read(folder, "contacts.csv")}
    window_start = s.as_of - timedelta(days=s.active_window_days - 1)
    last_start = s.as_of - timedelta(days=s.wow_interval_days - 1)
    prior_start = s.as_of - timedelta(days=2 * s.wow_interval_days - 1)
    days: dict[str, set[date]] = defaultdict(set)
    words: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for row in _read(folder, "usage.csv"):
        day, group = date.fromisoformat(row["date"]), _group(contacts[row["contact_id"]])
        if window_start <= day <= s.as_of:
            days[row["contact_id"]].add(day)
        if last_start <= day <= s.as_of:
            words[group][1] += int(row["words_dictated"])
        elif prior_start <= day < last_start:
            words[group][0] += int(row["words_dictated"])
    daily: dict[str, Counter] = defaultdict(Counter)
    for cid, active in days.items():
        if len(active) >= s.daily_active_min_days:
            daily[_group(contacts[cid])][contacts[cid]["team"]] += 1
    return daily, {g: tuple(w) for g, w in words.items()}


def _rules(employee_count: str, s):
    """The rule block an account gets, picked here by hand from the configured segments: the segment whose
    min/max holds the count, the default segment for a blank count, invalid_count_rules otherwise."""
    text = employee_count.strip()
    if not text:
        return next(g.rules for g in s.segments if g.label == s.missing_employee_segment)
    if not (text.isascii() and text.isdigit()) or int(text) < 1:
        return s.invalid_count_rules
    n = int(text)
    return next(
        g.rules for g in s.segments if n >= g.min_employees and (g.max_employees is None or n <= g.max_employees)
    )


def _need(employee_count: str, s) -> int:
    """Daily users an account needs to be hot, worked out here by hand from the placeholder rule: its
    segment's share of the employee count, rounded up, but never below that segment's floor (50) or above its
    cap (1,000). A blank (missing) count takes the default segment's floor; an invalid count only its cap."""
    r = _rules(employee_count, s)
    text = employee_count.strip()
    if r.share is None:
        return r.cap
    if not text:
        return r.floor
    share_need = math.ceil(Fraction(str(r.share)) * int(text))
    return min(max(share_need, r.floor), r.cap)


def _hot_and_signals(folder: Path, s) -> tuple[set[str], set[str]]:
    daily, words = _measure(folder, s)
    employees = {a["account_id"]: a["employee_count"] for a in _read(folder, "accounts.csv")}
    hot = {g for g, teams in daily.items() if g in employees and sum(teams.values()) >= _need(employees[g], s)}
    loosest = min(r.min_wow_growth for r in [g.rules for g in s.segments] + [s.invalid_count_rules])

    def bar(group):  # an account's own segment; for unassociated contacts, the loosest rule anywhere
        return _rules(employees[group], s).min_wow_growth if group in employees else loosest

    signals = {g for g, (prior, last) in words.items() if prior > 0 and (last - prior) / prior >= bar(g)}
    return hot, signals


# --- schema shape -----------------------------------------------------------------------------


def test_files_and_columns(default_dir):
    assert sorted(p.name for p in default_dir.iterdir()) == sorted(v2.FILES)
    for name, columns in v2.FILES.items():
        assert _header(default_dir, name) == columns
    assert "team" in v2.CONTACTS_COLUMNS
    # 2026-12-31: department is a field on the contact, right after team (the user's request); there is still no
    # department object: no file and no other column has it.
    assert v2.CONTACTS_COLUMNS.index("department") == v2.CONTACTS_COLUMNS.index("team") + 1
    assert [n for n, cols in v2.FILES.items() if any("department" in c for c in cols)] == ["contacts.csv"]
    assert not any("department" in name for name in v2.FILES)


def test_account_ids_are_stable_unique_and_not_names(default_dir):
    accounts = _read(default_dir, "accounts.csv")
    ids = [a["account_id"] for a in accounts]
    assert len(ids) == len(set(ids))
    assert all(re.fullmatch(r"A-\d{4}", i) for i in ids)
    assert FIXTURE_IDS <= set(ids)
    assert {a["account_id"]: a["account_name"] for a in accounts if a["account_id"] in FIXTURE_IDS} == {
        "A-0001": "Acme",
        "A-0002": "Birch",
        "A-0003": "Dunlin Holdings",
        "A-0004": "Elm Partners",
        "A-0005": "Fir Studio",
        "A-0006": "Gorse Labs",
    }


def test_foreign_keys(default_dir, settings):
    account_ids = {a["account_id"] for a in _read(default_dir, "accounts.csv")}
    domains_of = defaultdict(set)
    for d in _read(default_dir, "account_domains.csv"):
        assert d["account_id"] in account_ids and d["kind"] in ("primary", "alias")
        assert d["domain"].endswith(".example") and d["domain"] not in settings.personal_domains
        domains_of[d["account_id"]].add(d["domain"])
    assert all(
        sum(d["kind"] == "primary" for d in _read(default_dir, "account_domains.csv") if d["account_id"] == a) == 1
        for a in account_ids
    )

    contacts = _read(default_dir, "contacts.csv")
    assert len({c["contact_id"] for c in contacts}) == len(contacts)
    for c in contacts:
        if c["account_id"]:
            assert c["account_id"] in account_ids
            # Set from the fixture's known identity; the email agrees with it, but wasn't the source.
            assert c["email"].rpartition("@")[2] in domains_of[c["account_id"]]
    contact_ids = {c["contact_id"] for c in contacts}
    assert {u["contact_id"] for u in _read(default_dir, "usage.csv")} <= contact_ids

    owner_ids = {o["owner_id"] for o in _read(default_dir, "owners.csv")}
    for table in ("owner_assignments.csv", "mock_salesforce_accounts.csv"):
        assert {r["account_id"] for r in _read(default_dir, table)} <= account_ids
    assert {r["owner_id"] for r in _read(default_dir, "owner_assignments.csv")} <= owner_ids
    assert sorted(r["account_id"] for r in _read(default_dir, "mock_salesforce_accounts.csv")) == sorted(account_ids)


def test_only_unassociated_inbound_contacts_have_a_blank_account(default_dir, settings):
    blank = [c for c in _read(default_dir, "contacts.csv") if not c["account_id"]]
    assert sorted(c["email"].rpartition("@")[2] for c in blank) == ["gmail.com"] + [v2.SHARED_DOMAIN] * 3
    assert "gmail.com" in settings.personal_domains
    claimed = [d for d in _read(default_dir, "account_domains.csv") if d["domain"] == v2.SHARED_DOMAIN]
    assert sorted((d["account_id"], d["kind"]) for d in claimed) == [("A-0003", "alias"), ("A-0004", "alias")]
    assert not any(d["domain"] == "gmail.com" for d in _read(default_dir, "account_domains.csv"))


def test_usage_rows_are_sane(default_dir, settings):
    signup = {c["contact_id"]: date.fromisoformat(c["signup_date"]) for c in _read(default_dir, "contacts.csv")}
    first = settings.as_of - timedelta(days=settings.history_days - 1)
    seen = set()
    for u in _read(default_dir, "usage.csv"):
        day = date.fromisoformat(u["date"])
        assert first <= day <= settings.as_of and day >= signup[u["contact_id"]]
        assert re.fullmatch(r"\d+", u["words_dictated"])
        assert (u["contact_id"], day) not in seen  # one row per contact per day
        seen.add((u["contact_id"], day))


# --- ownership ----------------------------------------------------------------------------------


def _sales_periods(folder: Path) -> dict[str, list[tuple[date, date | None, str]]]:
    periods = defaultdict(list)
    for a in _read(folder, "owner_assignments.csv"):
        if a["role"] == "sales":
            end = date.fromisoformat(a["end_date"]) if a["end_date"] else None
            periods[a["account_id"]].append((date.fromisoformat(a["start_date"]), end, a["owner_id"]))
    return periods


def _check_ownership(folder: Path, as_of: date) -> None:
    roles = {o["owner_id"]: o["role"] for o in _read(folder, "owners.csv")}
    for a in _read(folder, "owner_assignments.csv"):
        assert roles[a["owner_id"]] == a["role"]
    periods = _sales_periods(folder)
    signed = {c["account_id"]: c["signed_date"] for c in _read(folder, "mock_salesforce_accounts.csv")}
    for account_id in (a["account_id"] for a in _read(folder, "accounts.csv")):
        rows = sorted(periods[account_id])
        current = [o for start, end, o in rows if start <= as_of and (end is None or end >= as_of)]
        assert len(current) == 1, account_id  # exactly one Sales owner at a time
        for (_, end, _), (next_start, _, _) in zip(rows, rows[1:], strict=False):
            assert end is not None and end < next_start  # no overlap
        if signed[account_id]:  # signature is never itself an owner change
            sign = date.fromisoformat(signed[account_id])
            assert all(start != sign and end != sign for start, end, _ in rows)


# The made-up AE split (2026-12-29): each AE covers exactly one segment; a segment can have several AEs.
# Renumbered 2026-12-31: a fourth SMB AE, and later that day AE-10 moved from Strategic to Enterprise. No default
# account is mismatched.
AE_SEGMENTS = {
    "AE-1": "SMB",
    "AE-2": "SMB",
    "AE-3": "SMB",
    "AE-4": "SMB",
    "AE-5": "MM",
    "AE-6": "MM",
    "AE-7": "MM",
    "AE-8": "Enterprise",
    "AE-9": "Enterprise",
    "AE-10": "Enterprise",
    "AE-11": "Strategic",
}


def test_owners_have_one_segment_each(default_dir):
    owners = _read(default_dir, "owners.csv")
    assert {o["owner_id"]: o["segment"] for o in owners if o["role"] == "sales"} == AE_SEGMENTS
    assert [(o["owner_id"], o["segment"]) for o in owners if o["role"] == "cs"] == [("CSM-1", "")]


def test_every_account_has_an_ae_from_its_own_segment(default_dir, settings):
    employees = {a["account_id"]: a["employee_count"] for a in _read(default_dir, "accounts.csv")}
    for account_id, periods in _sales_periods(default_dir).items():
        current = [o for start, end, o in periods if start <= settings.as_of and (end is None or end >= settings.as_of)]
        rules = _rules(employees[account_id], settings)
        if rules.label is None:
            continue  # an invalid count (Gorse) has no segment to match
        assert [AE_SEGMENTS[o] for o in current] == [rules.label], account_id
    current = {a: [o for s, e, o in p if e is None][-1] for a, p in _sales_periods(default_dir).items()}
    assert (current["A-0001"], current["A-0003"], current["A-0004"]) == ("AE-1", "AE-5", "AE-8")
    assert current["A-0007"] == "AE-6"  # Hazel (2,000) is MM


# Before the AE split, written down on 2026-12-29: only owners.csv and owner_assignments.csv may change.
UNCHANGED_FILES = {
    "accounts.csv": "3fc40d1ff69aa0283db3e4740ffa2ee77cbd829e7aa8a3c890b4e4914ea6b947",
    "account_domains.csv": "2e8a6fbfe100f0dc9600dd34fd64457a6ee7cafe72ff1ef3e85e85516cc3c3b1",
    "contacts.csv": "f0abdd9e1642102beca95f053b41a7f93269f8fafc82495b640358dacdb788db",
    "usage.csv": "a1b914240c385478c92856f956ea4aab05546a08f63fda12683a2ba6d36cbb03",
    "mock_salesforce_accounts.csv": "6f331c5a01c0921646fa9de8af83ce552ec8f9d46d63a1764353ea097e58f029",
}


def _without_hazel(folder: Path, name: str) -> bytes:
    """The file with Hazel's rows (A-0007, added 2026-12-29 after every other row) taken out. In contacts.csv the
    department column (added 2026-12-31) is taken out too, so every other field must still be as it was."""
    hazel = {c["contact_id"] for c in _read(folder, "contacts.csv") if c["account_id"] == "A-0007"}
    lines = (folder / name).read_bytes().splitlines(keepends=True)
    keep = [line for line in lines if line.split(b",")[0].decode() not in {"A-0007", *hazel}]
    if name == "contacts.csv":
        at = v2.CONTACTS_COLUMNS.index("department")
        keep = [b",".join(f for i, f in enumerate(line.split(b",")) if i != at) for line in keep]
    return b"".join(keep)


def test_the_ae_split_and_hazel_move_no_existing_account_contact_or_usage_row(default_dir):
    for name, digest in UNCHANGED_FILES.items():
        assert hashlib.sha256(_without_hazel(default_dir, name)).hexdigest() == digest, name


def test_hazels_rows_come_after_every_existing_row(default_dir):
    for name in ("accounts.csv", "account_domains.csv", "contacts.csv", "mock_salesforce_accounts.csv"):
        rows = _read(default_dir, name)
        first = next(i for i, r in enumerate(rows) if r["account_id"] == "A-0007")
        assert all(r["account_id"] == "A-0007" for r in rows[first:]), name
    hazel = [c["contact_id"] for c in _read(default_dir, "contacts.csv") if c["account_id"] == "A-0007"]
    others = [c["contact_id"] for c in _read(default_dir, "contacts.csv") if c["account_id"] != "A-0007"]
    assert min(hazel) > max(others)  # new IDs; no existing contact ID moves


def test_one_sales_owner_at_a_time_and_no_swap_at_signature(default_dir, settings):
    _check_ownership(default_dir, settings.as_of)
    birch = sorted(_sales_periods(default_dir)["A-0002"])
    assert [o for _, _, o in birch] == ["AE-3", "AE-2"]  # reassigned by a person, before signature
    cs = [a for a in _read(default_dir, "owner_assignments.csv") if a["role"] == "cs"]
    assert {a["owner_id"] for a in cs} == {"CSM-1"} and {a["account_id"] for a in cs} == {"A-0002", "A-0003"}


# --- fixtures and boundaries ------------------------------------------------------------------


def test_acme_has_exactly_twenty_percent_of_400_as_daily_users(default_dir, settings):
    daily, _ = _measure(default_dir, settings)
    assert daily["A-0001"] == Counter({"engineering": 76, "sales": 4})  # 80 daily users across two teams
    assert _need("400", settings) == 80  # Acme sits exactly on the placeholder threshold: 20% of 400
    contacts = {c["contact_id"]: c for c in _read(default_dir, "contacts.csv")}
    window_start = settings.as_of - timedelta(days=settings.active_window_days - 1)
    days = Counter(
        u["contact_id"]
        for u in _read(default_dir, "usage.csv")
        if contacts[u["contact_id"]]["account_id"] == "A-0001" and date.fromisoformat(u["date"]) >= window_start
    )
    engineering = sorted(n for cid, n in days.items() if contacts[cid]["team"] == "engineering")
    assert engineering[:2] == [9, 10]  # one user a day short, one exactly on the 10-of-14 boundary
    assert set(engineering[2:]) == {14}
    assert classify_employee_count("400", settings.employee_bands).band == "SMB"


def test_birch_is_up_exactly_twenty_percent_from_a_nonzero_baseline(default_dir, settings):
    daily, words = _measure(default_dir, settings)
    assert words["A-0002"] == (10_000, 12_000)
    prior, last = words["A-0002"]
    assert prior > 0 and (last - prior) / prior == pytest.approx(0.20)
    assert sum(daily["A-0002"].values()) < _need("60", settings)  # 5 daily users; the floor is 50
    assert classify_employee_count("60", settings.employee_bands).band == "SMB"


def test_size_fixtures_are_missing_and_invalid(default_dir, settings):
    raw = {a["account_id"]: a["employee_count"] for a in _read(default_dir, "accounts.csv")}
    assert classify_employee_count(raw["A-0005"], settings.employee_bands).status == SIZE_MISSING
    assert classify_employee_count(raw["A-0006"], settings.employee_bands).status == SIZE_INVALID
    for account_id, value in raw.items():
        if account_id not in {"A-0005", "A-0006"}:
            assert classify_employee_count(value, settings.employee_bands).band, account_id


@pytest.mark.parametrize("seed", SEEDS)
def test_only_acme_is_hot_and_only_birch_signals(tmp_path, settings, seed):
    v2.generate(tmp_path / "out", settings, seed=seed)
    hot, signals = _hot_and_signals(tmp_path / "out", settings)
    assert hot == {"A-0001"}
    assert signals == {"A-0002"}


def test_expected_outcomes_are_labelled_as_expectations(default_dir, settings):
    rows = {r["scenario"]: r for r in _read(default_dir, "_expected.csv")}
    assert set(rows) == {
        "acme_adoption",
        "birch_wow_signal",
        "shared_domain",
        "personal_domain",
        "size_missing",
        "size_invalid",
    }
    assert all(r["status"] == v2.EXPECTED_STATUS for r in rows.values())
    # Still an expectation, never a result, but no longer the stale "not implemented or tested yet":
    # the engines exist and tests/test_v2_evaluate.py checks every scenario against actual output.
    assert v2.EXPECTED_STATUS.startswith("expected")
    assert "not a result" in v2.EXPECTED_STATUS and "not implemented" not in v2.EXPECTED_STATUS
    assert "tests/test_v2_evaluate.py" in v2.EXPECTED_STATUS
    acme = rows["acme_adoption"]
    assert (acme["subject"], acme["expected_route"], acme["expected_owner"], acme["expected_alerts"]) == (
        "A-0001",
        "sales_owner",
        "AE-1",
        "none (the adoption alert is off in config)",  # since 2026-12-31
    )
    assert acme["expected_reason"].startswith("80 distinct daily users: 20.0% of 400 employees (SMB threshold 20%)")
    assert "10+ distinct dates in the 14 days to 2026-12-15" in acme["expected_reason"]
    birch = rows["birch_wow_signal"]
    assert (birch["expected_route"], birch["expected_owner"], birch["expected_alerts"]) == (
        "crm_update_only",
        "",
        "none",
    )
    assert birch["expected_crm_update"] == (
        "size_tier=SMB; last_signal=words dictated up 20% week over week; last_signal_date=2026-12-15"
    )
    for scenario in ("shared_domain", "personal_domain"):
        r = rows[scenario]
        assert (r["expected_route"], r["expected_owner"]) == ("human_review", "")
        assert r["expected_match"].startswith("uncertain")
    missing = rows["size_missing"]
    assert (missing["expected_route"], missing["expected_alerts"]) == ("no_review", "none")
    assert missing["expected_crm_update"].startswith("size_tier=SMB")
    assert "size_status stays missing" in missing["expected_crm_update"]
    assert rows["size_invalid"]["expected_route"] == "data_review"
    assert rows["size_invalid"]["expected_crm_update"].startswith("size_tier left blank")


# --- determinism ------------------------------------------------------------------------------


def test_same_seed_gives_identical_files(tmp_path, settings):
    v2.generate(tmp_path / "a", settings, seed=5)
    v2.generate(tmp_path / "b", settings, seed=5)
    assert _snapshot(tmp_path / "a") == _snapshot(tmp_path / "b")


def _fixture_rows(folder: Path) -> dict[str, list]:
    contacts = [c for c in _read(folder, "contacts.csv") if c["account_id"] in FIXTURE_IDS or not c["account_id"]]
    ids = {c["contact_id"] for c in contacts}
    return {
        "accounts": [a for a in _read(folder, "accounts.csv") if a["account_id"] in FIXTURE_IDS],
        "domains": [d for d in _read(folder, "account_domains.csv") if d["account_id"] in FIXTURE_IDS],
        "contacts": contacts,
        "usage": [u for u in _read(folder, "usage.csv") if u["contact_id"] in ids],
        "owners": [a for a in _read(folder, "owner_assignments.csv") if a["account_id"] in FIXTURE_IDS],
        "crm": [c for c in _read(folder, "mock_salesforce_accounts.csv") if c["account_id"] in FIXTURE_IDS],
        "expected": _read(folder, "_expected.csv"),
    }


def test_fixtures_are_identical_for_every_seed(tmp_path, settings):
    results = []
    for seed in SEEDS:
        v2.generate(tmp_path / str(seed), settings, seed=seed)
        results.append(_fixture_rows(tmp_path / str(seed)))
    assert all(r == results[0] for r in results[1:])


def test_different_seeds_change_only_filler(tmp_path, settings):
    v2.generate(tmp_path / "a", settings, seed=1)
    v2.generate(tmp_path / "b", settings, seed=2)
    assert _read(tmp_path / "a", "accounts.csv") != _read(tmp_path / "b", "accounts.csv")


# --- other settings: supported ones keep the expectations true, others are refused --------------


RAW = RAW_ON  # the adoption alert on: these settings tests are about its thresholds (off by default)


def _variant(settings, change=None, **fields):
    """Settings from the repo config with ``change(v2_block)`` applied (rules change in config only), plus
    plain field changes for the measuring settings (as-of, window, days)."""
    raw = copy.deepcopy(RAW)
    raw["v2"]["small_orgs"] = None  # a Talk to Sales rule: it names a segment, and these variants rename them
    if change:
        change(raw["v2"])
    return dataclasses.replace(parse_v2_settings(raw), **fields)


def _every_segment(**rules):
    def change(v2):
        for g in v2["segments"]:
            for block, values in rules.items():
                g[block].update(values)

    return change


def _shares(**by_label):
    def change(v2):
        for g in v2["segments"]:
            g["adoption"]["share"] = by_label[g["label"]]

    return change


def _other_bands(v2):
    template = {k: v for k, v in v2["segments"][0].items() if k not in ("label", "min", "max")}
    v2["segments"] = [
        {"label": "small", "min": 1, "max": 49, **copy.deepcopy(template)},
        {"label": "mid", "min": 50, "max": 999, **copy.deepcopy(template)},
        {"label": "large", "min": 1000, "max": None, **copy.deepcopy(template)},
    ]
    v2["missing_employee_segment"] = "small"


SUPPORTED = {
    "later_as_of": (None, {"as_of": date(2027, 6, 30)}),
    "leap_day": (None, {"as_of": date(2028, 2, 29)}),
    "lower_thresholds": (
        _every_segment(adoption={"share": 0.1, "floor": 11}, growth={"min_wow_growth": 0.15}),
        {},
    ),
    "segment_specific_shares": (_shares(SMB=0.35, MM=0.2, Enterprise=0.15, Strategic=0.1), {}),
    "higher_floor": (_every_segment(adoption={"floor": 100}), {}),  # Acme (400, 20% = 80) then needs 100
    "wider_window": (None, {"active_window_days": 21, "daily_active_min_days": 12}),
    "other_bands": (_other_bands, {}),
}


def _old_cutoffs(v2):  # the cutoffs used until 2026-12-29
    for g, (low, high) in zip(v2["segments"], ((1, 249), (250, 999), (1000, 9999), (10000, None)), strict=True):
        g["min"], g["max"] = low, high


def _merged(v2):
    v2["segments"][1]["max"] = 9999
    del v2["segments"][2]


def _filler_rows(folder: Path) -> dict[str, list[dict]]:
    """Filler accounts (A-1001 up) with their domains, contacts and usage, as written."""
    accounts = [a for a in _read(folder, "accounts.csv") if a["account_id"].startswith("A-1")]
    ids = {a["account_id"] for a in accounts}
    contacts = [c for c in _read(folder, "contacts.csv") if c["account_id"] in ids]
    cids = {c["contact_id"] for c in contacts}
    return {
        "accounts": accounts,
        "domains": [d for d in _read(folder, "account_domains.csv") if d["account_id"] in ids],
        "contacts": contacts,
        "usage": [u for u in _read(folder, "usage.csv") if u["contact_id"] in cids],
    }


@pytest.mark.parametrize("change", [_old_cutoffs, _other_bands, _merged], ids=["old", "three_bands", "merged"])
def test_changing_the_cutoffs_changes_no_filler_count_contact_or_usage(tmp_path, settings, default_dir, change):
    # Filler sizes come from fixed synthetic draw ranges (2026-12-29), not from the config's cutoffs.
    v2.generate(tmp_path / "out", _variant(settings, change))
    before, after = _filler_rows(default_dir), _filler_rows(tmp_path / "out")
    assert before["accounts"] and before["contacts"] and before["usage"]
    assert after == before
    # The filler's AE still comes from its segment under the config's cutoffs.
    s = _variant(settings, change)
    _check_ownership(tmp_path / "out", s.as_of)
    owners = {o["owner_id"]: o["segment"] for o in _read(tmp_path / "out", "owners.csv")}
    for a in after["accounts"]:
        current = [
            x["owner_id"]
            for x in _read(tmp_path / "out", "owner_assignments.csv")
            if x["account_id"] == a["account_id"] and x["role"] == "sales"
        ]
        segment = classify_employee_count(a["employee_count"], s.employee_bands).band
        if segment in set(owners.values()):
            assert [owners[o] for o in current] == [segment], a["account_id"]


def test_filler_counts_on_the_default_data(default_dir):
    counts = {a["account_id"]: a["employee_count"] for a in _filler_rows(default_dir)["accounts"]}
    assert counts == {
        "A-1001": "18",
        "A-1002": "948",
        "A-1003": "154",
        "A-1004": "4906",
        "A-1005": "68419",
        "A-1006": "56854",
        "A-1007": "116",
        "A-1008": "13967",
    }


@pytest.mark.parametrize("name", SUPPORTED)
def test_supported_settings_keep_every_expectation_true(tmp_path, settings, name):
    change, fields = SUPPORTED[name]
    s = _variant(settings, change, **fields)
    v2.generate(tmp_path / "out", s)
    hot, signals = _hot_and_signals(tmp_path / "out", s)
    assert hot == {"A-0001"} and signals == {"A-0002"}
    daily, words = _measure(tmp_path / "out", s)
    assert sum(daily["A-0001"].values()) == _need("400", s)  # exactly on the threshold, whatever it is
    assert words["A-0002"] == (10_000, 12_000)
    _check_ownership(tmp_path / "out", s.as_of)
    rows = {r["scenario"]: r for r in _read(tmp_path / "out", "_expected.csv")}
    assert s.as_of.isoformat() in rows["acme_adoption"]["expected_reason"]
    assert rows["acme_adoption"]["expected_reason"].startswith(f"{_need('400', s)} distinct daily users")
    assert f"last_signal_date={s.as_of.isoformat()}" in rows["birch_wow_signal"]["expected_crm_update"]
    birch_band = classify_employee_count("60", s.employee_bands).band
    assert rows["birch_wow_signal"]["expected_crm_update"].startswith(f"size_tier={birch_band};")
    assert rows["size_missing"]["expected_crm_update"].startswith(f"size_tier={s.missing_employee_segment};")


def _invalid_cap(cap):
    def change(v2):
        v2["invalid_count_rules"]["adoption"]["cap"] = cap

    return change


def _smb_growth(value):  # Birch (60 employees) is SMB
    def change(v2):
        next(g for g in v2["segments"] if g["label"] == "SMB")["growth"]["min_wow_growth"] = value

    return change


def _strategic_floor(value):
    def change(v2):
        next(g for g in v2["segments"] if g["label"] == "Strategic")["adoption"]["floor"] = value

    return change


def _strategic_growth(value):
    def change(v2):
        next(g for g in v2["segments"] if g["label"] == "Strategic")["growth"]["min_wow_growth"] = value

    return change


UNSUPPORTED = {
    "floor_too_low": ((_every_segment(adoption={"floor": 6}), {}), "could be hot"),
    "one_floor_too_low": ((_strategic_floor(6), {}), "could be hot"),  # one segment is enough
    "invalid_cap_too_low": ((_invalid_cap(6), {}), "could be hot"),
    "signal_above_birch": ((_smb_growth(0.25), {}), "Birch"),
    "signal_too_low": ((_every_segment(growth={"min_wow_growth": 0.10}), {}), "filler growth"),
    "one_segment_signal_too_low": ((_strategic_growth(0.10), {}), "filler growth"),
    "daily_rule_too_wide": ((None, {"daily_active_min_days": 15, "active_window_days": 15}), "can't be split"),
    "daily_rule_too_small": ((None, {"daily_active_min_days": 1}), "below 2"),
    "as_of_too_early": ((None, {"as_of": date(1, 6, 1)}), "too early"),
}


@pytest.mark.parametrize("name", UNSUPPORTED)
def test_unsupported_settings_are_refused_and_nothing_is_written(tmp_path, settings, name):
    (change, fields), message = UNSUPPORTED[name]
    with pytest.raises(v2.UnsupportedSettingsError, match=message):
        v2.generate(tmp_path / "out", _variant(settings, change, **fields))
    assert not (tmp_path / "out").exists()


# --- output safety ------------------------------------------------------------------------------


def test_refuses_to_write_over_v1_alert_data(tmp_path, settings):
    folder = tmp_path / "alerts"
    alerts_data.generate(folder)  # v1 data shares accounts.csv and usage.csv names with v2
    before = _snapshot(folder)
    with pytest.raises(v2.OutputCollisionError, match="accounts.csv, usage.csv"):
        v2.generate(folder, settings)
    assert _snapshot(folder) == before


def test_refuses_a_mixed_folder_even_with_a_v2_marker(tmp_path, settings):
    folder = tmp_path / "mixed"
    folder.mkdir()
    with (folder / "_expected.csv").open("w", newline="") as f:
        csv.writer(f).writerow(v2.EXPECTED_COLUMNS)  # looks like v2 output...
    (folder / "accounts.csv").write_text("domain,company_name\nsomeone-elses.example,Not Ours\n")  # ...but isn't
    before = _snapshot(folder)
    with pytest.raises(v2.OutputCollisionError):
        v2.generate(folder, settings)
    assert _snapshot(folder) == before


def test_refuses_a_second_run_into_the_same_folder(tmp_path, settings):
    v2.generate(tmp_path / "out", settings)
    before = _snapshot(tmp_path / "out")
    with pytest.raises(v2.OutputCollisionError, match="never replaces existing files"):
        v2.generate(tmp_path / "out", settings, seed=99)
    assert _snapshot(tmp_path / "out") == before


def test_unrelated_files_in_the_folder_are_left_alone(tmp_path, settings):
    folder = tmp_path / "out"
    folder.mkdir()
    (folder / "notes.txt").write_text("keep me\n")
    v2.generate(folder, settings)
    assert (folder / "notes.txt").read_text() == "keep me\n"


def test_a_file_appearing_after_the_check_is_not_truncated(tmp_path, settings, monkeypatch):
    """Simulates a concurrent writer: the precheck passes, then usage.csv appears before it is opened."""
    folder = tmp_path / "out"
    folder.mkdir()
    monkeypatch.setattr(v2, "_check_output", lambda path, files=None: None)
    (folder / "usage.csv").write_text("someone else's file\n")
    with pytest.raises(v2.OutputCollisionError) as err:
        v2.generate(folder, settings)
    assert (folder / "usage.csv").read_text() == "someone else's file\n"
    message = str(err.value)
    assert "usage.csv appeared while writing" in message
    assert "accounts.csv, account_domains.csv, contacts.csv" in message and "nothing was deleted" in message
    assert sorted(p.name for p in folder.iterdir()) == [
        "account_domains.csv",
        "accounts.csv",
        "contacts.csv",
        "usage.csv",
    ]


def test_a_write_failure_partway_reports_and_deletes_nothing(tmp_path, settings, monkeypatch):
    folder = tmp_path / "out"
    real_open = v2._open_new

    def failing_open(path):
        if path.name == "owners.csv":
            raise OSError(28, "No space left on device")
        return real_open(path)

    monkeypatch.setattr(v2, "_open_new", failing_open)
    with pytest.raises(v2.OutputWriteError, match="No space left on device") as err:
        v2.generate(folder, settings)
    assert "usage.csv" in str(err.value) and "remove those files yourself" in str(err.value)
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        ["accounts.csv", "account_domains.csv", "contacts.csv", "usage.csv"]
    )


def test_a_link_at_an_output_name_is_refused(tmp_path, settings):
    folder = tmp_path / "out"
    folder.mkdir()
    target = tmp_path / "elsewhere.csv"
    target.write_text("not ours\n")
    (folder / "contacts.csv").symlink_to(target)
    with pytest.raises(v2.OutputCollisionError):
        v2.generate(folder, settings)
    assert target.read_text() == "not ours\n"


# --- CLI ----------------------------------------------------------------------------------------


def test_cli_generates_then_refuses_to_overwrite(tmp_path, capsys):
    out = tmp_path / "v2"
    args = ["generate-v2-data", "--out", str(out), "--config", str(REPO_CONFIG)]
    assert main(args) == 0
    assert "a placeholder" in capsys.readouterr().out
    before = _snapshot(out)
    assert main(args) == 2
    assert "nothing written" in capsys.readouterr().err
    assert _snapshot(out) == before


def test_cli_refuses_v1_alert_data(tmp_path, capsys):
    folder = tmp_path / "alerts"
    assert main(["generate-alerts-data", "--out", str(folder)]) == 0
    before = _snapshot(folder)
    assert main(["generate-v2-data", "--out", str(folder), "--config", str(REPO_CONFIG)]) == 2
    assert _snapshot(folder) == before


# --- --demo (2026-12-30): extra synthetic accounts for the demo, appended after every base row ---------------

DEMO_HOT = {"A-0001", "A-2001", "A-2002", "A-2003", "A-2004", "A-2005", "A-2006", "A-2007"}  # two per segment
DEMO_PAUSED = {"A-2018", "A-2019"}  # 2026-12-31: hot too, both SMB, and closed lost recently: their alerts are held


@pytest.fixture(scope="module")
def demo_dir(tmp_path_factory):
    folder = tmp_path_factory.mktemp("demo") / "data"
    assert main(["generate-v2-data", "--demo", "--out", str(folder), "--config", str(REPO_CONFIG)]) == 0
    return folder


BIRCH_CRM_DEMO = "A-0002,,,,"  # --demo clears Birch's signed_date (2026-12-30): a self-serve account, no opportunity


def test_demo_data_keeps_every_base_row_and_only_adds(default_dir, demo_dir):
    """Every base row is kept, except Birch's two (2026-12-30, the user's demo list, --demo only): its mock CRM
    signed_date is cleared and its CSM-1 assignment is gone; and (2026-12-31) the department cell of D01's and D02's
    contacts, set to IT; and Acme's snapshots, 2 higher at every date (its 2 extra daily users, 2026-12-31), so its
    change over the 90 days is the same; Quarry's, 1 higher (its new decision maker, 2026-12-31); and Gorse's
    employee count, 120 instead of -20 (2026-12-31), without its size_invalid expectation (the base data's)."""
    for name in v2.FILES:
        base = (default_dir / name).read_text().splitlines()
        demo = (demo_dir / name).read_text().splitlines()
        if name == "mock_salesforce_accounts.csv":
            # --demo adds two last columns (2026-12-31): an account owner's pause window and a manager's approval of it,
            # set only for Bayberry
            assert demo[0] == ",".join(v2.CRM_DEMO_COLUMNS)
            windows = {row.split(",")[0]: row.split(",")[-2:] for row in demo[1:]}
            assert {a: w for a, w in windows.items() if any(w)} == {"A-2019": ["90", "yes"]}
            demo = [row.rsplit(",", 2)[0] for row in demo]
            birch = next(i for i, row in enumerate(base) if row.startswith("A-0002,"))
            assert base[birch] != BIRCH_CRM_DEMO and demo[birch] == BIRCH_CRM_DEMO
            base[birch] = BIRCH_CRM_DEMO
        if name == "contacts.csv":
            # --demo sets department IT for D01's and D02's contacts (2026-12-31); the rest of each row is unchanged
            column = v2.CONTACTS_COLUMNS.index("department")
            for email, department in v2.DEMO_DEPARTMENTS.items():
                i = next(i for i, row in enumerate(base) if row.split(",")[2] == email)
                cells = base[i].split(",")
                assert cells[column] != department and demo[i].split(",")[column] == department
                cells[column] = department
                assert demo[i] == ",".join(cells), email
                base[i] = demo[i]
        if name == "accounts.csv":
            assert base[6] == "A-0006,Gorse Labs,-20"
            base[6] = "A-0006,Gorse Labs,120"
        if name == "_expected.csv":
            gone = [row for row in base if row.startswith("size_invalid,A-0006,")]
            assert len(gone) == 1
            base.remove(gone[0])
            assert demo == base
        if name == "account_snapshots.csv":
            # Quarry (A-1006) has one more active person: the decision maker who signed up (2026-12-31)
            more = {"A-0001": v2.DEMO_EXTRA_DAILY["A-0001"], "A-1006": 1}
            rows = [row.rpartition(",") for row in base]
            base = [f"{k},{int(n) + more.get(k[:6], 0)}" if n.isdigit() else f"{k},{n}" for k, _, n in rows]
        if name == "owner_assignments.csv":
            gone = [row for row in base if row.startswith("A-0002,CSM-1,")]
            assert len(gone) == 1 and gone[0] not in demo
            base.remove(gone[0])
        if name == "usage.csv":  # sorted by date, so the demo rows interleave; every base row is still there
            assert not Counter(base) - Counter(demo), name
            assert [r for r in demo if r in set(base)] == base, name
        else:
            assert demo[: len(base)] == base, name


def test_demo_data_has_two_adoption_alerts_per_segment_and_no_new_signal(demo_dir, settings):
    hot, signals = _hot_and_signals(demo_dir, settings)
    assert hot == DEMO_HOT | DEMO_PAUSED and signals == {"A-0002"}
    employees = {a["account_id"]: a["employee_count"] for a in _read(demo_dir, "accounts.csv")}
    labels = Counter(_rules(employees[a], settings).label for a in DEMO_HOT)
    assert labels == {"SMB": 2, "MM": 2, "Enterprise": 2, "Strategic": 2}
    assert {_rules(employees[a], settings).label for a in DEMO_PAUSED} == {"SMB"}


def test_demo_data_gives_ae6_five_growing_accounts_big_enough_for_the_list(demo_dir):
    current = {a: [o for s, e, o in p if e is None] for a, p in _sales_periods(demo_dir).items()}
    employees = {a["account_id"]: int(a["employee_count"] or 0) for a in _read(demo_dir, "accounts.csv")}
    ae6 = sorted(a for a, owners in current.items() if owners == ["AE-6"] and employees[a] >= 1250)
    # 2026-12-30: A-2016 and A-2017 added, so five stay listed once stated-need alerts leave Hazel and Quince off.
    assert ae6 == ["A-0007", "A-2008", "A-2009", "A-2010", "A-2011", "A-2016", "A-2017"]
    contacts = _read(demo_dir, "contacts.csv")
    last_named = max(i for i, c in enumerate(contacts) if c["email"] == "jo.park@xylem.example")
    late = [i for i, c in enumerate(contacts) if c["account_id"] in ("A-2016", "A-2017")]
    assert late and min(late) > last_named  # after every earlier demo row: no existing contact ID moves
    assert current.get("A-2013", []) == [] and sorted(current["A-2015"]) == ["AE-5", "AE-7"]  # round robin; a conflict
    emails = Counter(c["email"].lower() for c in _read(demo_dir, "contacts.csv") if c["account_id"] == "A-2014")
    assert emails["alex.moore@wren.example"] == 2  # a duplicate identity


def test_demo_data_is_deterministic(tmp_path, demo_dir):
    again = tmp_path / "again"
    assert main(["generate-v2-data", "--demo", "--out", str(again), "--config", str(REPO_CONFIG)]) == 0
    assert _snapshot(again) == _snapshot(demo_dir)
