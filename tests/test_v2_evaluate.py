"""v2 evaluator (Day 4): actual outputs on the Day 3 fixtures and on hand-built boundary cases.

Assertions use concrete values written here, not values recomputed with the evaluator's own logic.
"""

from __future__ import annotations

import copy
import csv
import hashlib
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml
from adoption_on import ADOPTION_CONFIG

from pql_scorer.cli import main
from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2 import generate as gen
from pql_scorer.v2.settings import load_v2_settings, parse_v2_settings

AS_OF = date(2026, 12, 15)
# Hot (placeholder rule, 2026-12-28; per segment since 2026-12-29): daily users >= the segment's share of the
# employee count (20% in every segment of config.yaml), never below its floor (50) nor above its cap (1,000).
# A missing count takes the default segment's floor; an invalid count only invalid_count_rules' cap.
# Acme and the builder's default account have 400 employees (SMB since 2026-12-29, MM before): 80 is 20%.
HOT = 80
FLOOR = 50
CAP = 1000
WINDOW = "each active on 10+ distinct dates in the 14 days 2026-12-02 to 2026-12-15"
ACME_REASON = f"80 distinct contacts {WINDOW}: 20.0% of 400 employees, at or above the SMB threshold of 20%"
FLOOR_REASON = f"50 distinct contacts {WINDOW}: 50 or more, the SMB floor (60 employees)"
MISSING_REASON = f"50 distinct contacts {WINDOW}: 50 or more, the SMB floor, used when the employee count is missing"
# Prototype wording: names the 10-of-14 distinct-date proxy and says it is not same-day daily actives.
ACME_LAST_SIGNAL = (
    "adoption: 80 contacts each active on 10+ distinct dates in 14 days, 20.0% of 400 employees "
    "(SMB threshold 20%; distinct-date proxy, not same-day daily actives)"
)


@pytest.fixture(scope="module")
def settings():
    s = load_v2_settings(ADOPTION_CONFIG)
    assert s.as_of == AS_OF  # every concrete date below assumes the placeholder as-of
    return s


RAW = yaml.safe_load(ADOPTION_CONFIG.read_text())


def _seg(v2: dict, label: str) -> dict:
    return next(g for g in v2["segments"] if g["label"] == label)


def _config(change):
    """Settings from the repo config with ``change(v2_block)`` applied: rule tests change config, not code."""
    raw = copy.deepcopy(RAW)
    change(raw["v2"])
    return parse_v2_settings(raw)


def _read(folder: Path, name: str) -> list[dict]:
    with (folder / name).open(newline="") as f:
        return list(csv.DictReader(f))


def _snapshot(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())}


def _day(offset: int) -> str:
    return (AS_OF - timedelta(days=offset)).isoformat()


# --- end to end on the Day 3 fixtures, through the CLI -----------------------------------------


@pytest.fixture(scope="module")
def fixture_run(tmp_path_factory, settings):
    root = tmp_path_factory.mktemp("day4")
    data, out = root / "data", root / "out"
    assert main(["generate-v2-data", "--out", str(data), "--config", str(ADOPTION_CONFIG)]) == 0
    before = _snapshot(data)
    assert main(["evaluate-v2", "--data", str(data), "--out", str(out), "--config", str(ADOPTION_CONFIG)]) == 0
    assert _snapshot(data) == before  # inputs untouched
    return data, out


def test_output_files(fixture_run):
    _, out = fixture_run
    assert sorted(p.name for p in out.iterdir()) == sorted(ev.OUTPUT_FILES)


def test_acme_gets_exactly_one_hot_alert_to_ae1_with_reason(fixture_run):
    _, out = fixture_run
    alerts = _read(out, "alerts.csv")
    assert alerts == [
        {
            "account_id": "A-0001",
            "account_name": "Acme",
            "alert": "adoption",
            "owner_id": "AE-1",
            "segment": "SMB",
            "reason": ACME_REASON,
            "as_of": "2026-12-15",
        }
    ]
    acme = next(r for r in _read(out, "account_metrics.csv") if r["account_id"] == "A-0001")
    assert (acme["top_team"], acme["top_team_qualifying_contacts"], acme["adoption"], acme["signal"]) == (
        "engineering",
        "76",
        "yes",
        "no",
    )
    assert (acme["daily_contacts_window"], acme["adoption_rule"], acme["adoption_threshold"]) == ("80", "share", "80")
    crm = next(r for r in _read(out, "mock_crm_updates.csv") if r["account_id"] == "A-0001")
    # Prototype choice (the brief doesn't specify Acme's last signal): the hot reason.
    assert (crm["size_tier"], crm["last_signal"], crm["last_signal_date"]) == (
        "SMB",
        ACME_LAST_SIGNAL,
        "2026-12-15",
    )


def test_birch_parks_the_twenty_percent_rise_with_no_alert(fixture_run):
    _, out = fixture_run
    assert not [a for a in _read(out, "alerts.csv") if a["account_id"] == "A-0002"]
    crm = next(r for r in _read(out, "mock_crm_updates.csv") if r["account_id"] == "A-0002")
    assert crm == {
        "account_id": "A-0002",
        "size_tier": "SMB",
        "last_signal": "words dictated up 20% week over week",
        "last_signal_date": "2026-12-15",
        "signed_date": "2026-11-02",
        "changed": "size_tier;last_signal;last_signal_date",
    }
    birch = next(r for r in _read(out, "account_metrics.csv") if r["account_id"] == "A-0002")
    assert (birch["prior_words"], birch["last_words"], birch["wow_growth"], birch["signal"]) == (
        "10000",
        "12000",
        "0.2000",
        "yes",
    )
    assert (birch["sales_owner"], birch["owner_status"]) == ("AE-2", "ok")  # reassigned before signing; no swap


def test_review_queue_on_the_fixtures(fixture_run):
    _, out = fixture_run
    got = sorted((r["queue"], r["subject"], r["reason_code"]) for r in _read(out, "review_queue.csv"))
    assert got == [
        ("account_review", "A-0006", "size_invalid"),
        ("inbound_review", "C-0030", "unassociated_contact"),
        ("inbound_review", "C-0031", "unassociated_contact"),
        ("inbound_review", "C-0032", "unassociated_contact"),
        ("inbound_review", "C-0033", "unassociated_contact"),
    ]
    invalid = next(r for r in _read(out, "review_queue.csv") if r["reason_code"] == "size_invalid")
    assert "must be at least 1" in invalid["detail"]


def test_unassociated_contacts_never_count_toward_accounts(fixture_run):
    _, out = fixture_run
    metrics = {r["account_id"]: r for r in _read(out, "account_metrics.csv")}
    # Dunlin and Elm each have 2 known contacts; the 3 northwind.example contacts aren't added to either.
    assert (metrics["A-0003"]["known_contacts"], metrics["A-0004"]["known_contacts"]) == ("2", "2")


def test_sizes_and_penetration_on_the_fixtures(fixture_run):
    _, out = fixture_run
    metrics = {r["account_id"]: r for r in _read(out, "account_metrics.csv")}
    assert (metrics["A-0001"]["active_contacts_window"], metrics["A-0001"]["penetration"]) == ("81", "0.2025")
    assert (metrics["A-0002"]["penetration"], metrics["A-0002"]["size_tier"]) == ("0.0833", "SMB")
    assert (metrics["A-0003"]["size_tier"], metrics["A-0004"]["size_tier"]) == (
        "MM",
        "Enterprise",
    )  # Dunlin 1,200; Elm 3,000
    # A missing count takes the configured default segment; size stays "missing", penetration unknown.
    m5 = metrics["A-0005"]
    assert (m5["size_status"], m5["penetration"], m5["size_tier"], m5["employees"]) == ("missing", "", "SMB", "")
    m6 = metrics["A-0006"]
    assert (m6["size_status"], m6["penetration"], m6["size_tier"]) == ("invalid", "", "")
    crm = {r["account_id"]: r for r in _read(out, "mock_crm_updates.csv")}
    assert (crm["A-0005"]["size_tier"], crm["A-0005"]["changed"]) == ("SMB", "size_tier")
    assert crm["A-0006"]["size_tier"] == ""


def test_actual_outputs_agree_with_day3_expectations(fixture_run):
    data, out = fixture_run
    expected = {r["scenario"]: r for r in _read(data, "_expected.csv")}
    alerts = _read(out, "alerts.csv")
    acme = expected["acme_adoption"]
    assert [(a["account_id"], a["owner_id"]) for a in alerts] == [(acme["subject"], acme["expected_owner"])]
    crm = next(r for r in _read(out, "mock_crm_updates.csv") if r["account_id"] == "A-0002")
    assert expected["birch_wow_signal"]["expected_crm_update"] == (
        f"size_tier={crm['size_tier']}; last_signal={crm['last_signal']}; last_signal_date={crm['last_signal_date']}"
    )
    review = {(r["subject"], r["queue"]) for r in _read(out, "review_queue.csv")}
    assert ("A-0005", "account_review") not in review and ("A-0006", "account_review") in review
    crm5 = next(r for r in _read(out, "mock_crm_updates.csv") if r["account_id"] == "A-0005")
    assert f"size_tier={crm5['size_tier']}" in expected["size_missing"]["expected_crm_update"]


def test_every_expected_scenario_is_checked_against_actual_output(fixture_run):
    # Backs the _expected.csv status label: each scenario's expected route is compared with what ran.
    data, out = fixture_run
    expected = _read(data, "_expected.csv")
    assert {r["scenario"] for r in expected} == {
        "acme_adoption",
        "birch_wow_signal",
        "shared_domain",
        "personal_domain",
        "size_missing",
        "size_invalid",
    }
    alerts = {a["account_id"]: a for a in _read(out, "alerts.csv")}
    review = _read(out, "review_queue.csv")
    account_review = {r["subject"] for r in review if r["queue"] == "account_review"}
    inbound_review = {r["subject"] for r in review if r["queue"] == "inbound_review"}
    contacts = _read(data, "contacts.csv")
    for row in expected:
        subject, route = row["subject"], row["expected_route"]
        if route == "sales_owner":
            assert alerts[subject]["owner_id"] == row["expected_owner"] and subject not in account_review
        elif route in ("crm_update_only", "no_review"):
            assert subject not in alerts and subject not in account_review, row["scenario"]
        elif route == "data_review":
            assert subject in account_review and subject not in alerts, row["scenario"]
        elif route == "human_review":  # subject is a domain: its unassociated contacts all wait for a person
            ids = {c["contact_id"] for c in contacts if c["email"].endswith("@" + subject) and not c["account_id"]}
            assert ids and ids <= inbound_review, row["scenario"]
        else:
            pytest.fail(f"unchecked expected route {route!r} in {row['scenario']}")


def test_filler_and_other_fixtures_raise_nothing(fixture_run):
    _, out = fixture_run
    metrics = _read(out, "account_metrics.csv")
    assert {r["account_id"] for r in metrics if r["adoption"] == "yes"} == {"A-0001"}
    assert {r["account_id"] for r in metrics if r["signal"] == "yes"} == {"A-0002"}


def test_same_input_gives_identical_outputs(fixture_run, tmp_path):
    data, out = fixture_run
    assert (
        main(["evaluate-v2", "--data", str(data), "--out", str(tmp_path / "again"), "--config", str(ADOPTION_CONFIG)])
        == 0
    )
    assert _snapshot(tmp_path / "again") == _snapshot(out)


# --- hand-built data ----------------------------------------------------------------------------


# The repo config's bands, written out here (not looked up) so the builder can give owners a segment.
TEST_BANDS = (("SMB", 1, 499), ("MM", 500, 2499), ("Enterprise", 2500, 9999), ("Strategic", 10000, 10**9))


def _test_segment(employees: str) -> str:
    text = employees.strip()
    if not text:
        return "SMB"  # the default segment for a missing count
    if not (text.isascii() and text.isdigit()) or int(text) < 1:
        return "MM"  # an invalid count has no segment; any label will do, it is never compared
    return next(label for label, low, high in TEST_BANDS if low <= int(text) <= high)


class Builder:
    """Writes a minimal v2 input folder. Days are offsets back from AS_OF (0 = as-of).

    Owners are the generator's IDs and roles. A Sales owner's segment is, unless a test sets it with
    ``owner_segment``, the segment of the first account it is assigned to, so ordinary cases have no
    owner_segment_mismatch and the mismatch tests set one on purpose."""

    def __init__(self):
        self.rows = {name: [] for name in ev.INPUT_FILES}
        self.rows["owners.csv"] = [[oid, role, None if role == "sales" else ""] for oid, role, _ in gen.OWNERS]

    def owner_segment(self, owner, segment):
        next(r for r in self.rows["owners.csv"] if r[0] == owner)[2] = segment
        return self

    def account(self, aid="A-0001", employees="400", owner="AE-1", start=300, signed="", tier="", last=("", "")):
        self.rows["accounts.csv"].append([aid, f"Account {aid}", employees])
        self.rows["account_domains.csv"].append([aid, f"{aid.lower()}.example", "primary"])
        self.rows["mock_salesforce_accounts.csv"].append([aid, tier, last[0], last[1], signed])
        if owner:
            self.assign(aid, owner, start)
        return self

    def assign(self, aid, owner, start, end=None, role="sales"):
        end_date = "" if end is None else _day(end)
        self.rows["owner_assignments.csv"].append([aid, owner, role, _day(start), end_date, ""])
        return self

    def contacts(self, n, aid="A-0001", team="engineering", days=range(14), words=1000, prefix=None):
        prefix = prefix or f"{aid}-{team}-"
        for i in range(n):
            cid = f"{prefix}{i}"
            email = f"{cid.lower()}@{aid.lower() or 'inbound'}.example"
            self.rows["contacts.csv"].append([cid, aid, email, team, "", _day(400)])
            for d in days:
                self.rows["usage.csv"].append([cid, _day(d), words])
        return self

    def write(self, folder: Path) -> Path:
        employees = {r[0]: r[2] for r in self.rows["accounts.csv"]}
        for row in self.rows["owners.csv"]:
            if row[2] is None:
                first = next((a[0] for a in self.rows["owner_assignments.csv"] if a[1] == row[0]), None)
                row[2] = _test_segment(employees.get(first, "400"))
        folder.mkdir(parents=True, exist_ok=True)
        for name, columns in ev.INPUT_FILES.items():
            if name == "contacts.csv":  # these rows have no department: the older header, which still loads
                columns = ev.ALSO_ACCEPTED[name][0]
            with (folder / name).open("w", newline="") as f:
                writer = csv.writer(f, lineterminator="\n")
                writer.writerow(columns)
                writer.writerows(self.rows[name])
        return folder


def _evaluate(builder: Builder, tmp_path: Path, settings) -> ev.V2Result:
    folder = builder.write(tmp_path / "in")
    return ev.evaluate_v2(ev.load_v2_data(folder, settings), settings)


def _metric(result, aid="A-0001"):
    return next(m for m in result.metrics if m["account_id"] == aid)


def _codes(result, aid="A-0001"):
    return sorted(r["reason_code"] for r in result.review if r["subject"] == aid)


# --- hot boundaries -----------------------------------------------------------------------------


def test_seventy_nine_daily_contacts_is_not_hot_eighty_is(tmp_path, settings):
    assert _evaluate(Builder().account().contacts(HOT - 1), tmp_path / "a", settings).alerts == []
    alerts = _evaluate(Builder().account().contacts(HOT), tmp_path / "b", settings).alerts
    assert [(a["account_id"], a["owner_id"]) for a in alerts] == [("A-0001", "AE-1")]
    assert alerts[0]["reason"] == ACME_REASON


def test_nine_distinct_dates_is_not_daily_ten_is(tmp_path, settings):
    b = Builder().account().contacts(HOT - 1).contacts(1, team="engineering", days=range(9), prefix="nine-")
    assert _evaluate(b, tmp_path / "a", settings).alerts == []
    b = Builder().account().contacts(HOT - 1).contacts(1, team="engineering", days=range(10), prefix="ten-")
    assert len(_evaluate(b, tmp_path / "b", settings).alerts) == 1


def test_window_is_inclusive_fourteen_days_ending_on_as_of(tmp_path, settings):
    # Offsets 4..13 are ten dates inside 2026-12-02..2026-12-11, so the 80th contact is daily. Offsets 5..14
    # are also ten dates, but 2026-12-01 is outside the window, so only nine count.
    inside = Builder().account().contacts(HOT - 1).contacts(1, days=range(4, 14), prefix="edge-")
    assert len(_evaluate(inside, tmp_path / "a", settings).alerts) == 1
    outside = Builder().account().contacts(HOT - 1).contacts(1, days=range(5, 15), prefix="edge-")
    assert _evaluate(outside, tmp_path / "b", settings).alerts == []


def test_hot_counts_the_whole_account_not_one_team(tmp_path, settings):
    # The team rule is gone: 40 + 40 on two teams is 80 daily users, and a blank team still counts.
    split = Builder().account().contacts(40, team="engineering").contacts(40, team="sales")
    assert len(_evaluate(split, tmp_path / "a", settings).alerts) == 1
    blank = Builder().account().contacts(HOT, team="")
    result = _evaluate(blank, tmp_path / "b", settings)
    assert len(result.alerts) == 1 and _metric(result)["top_team"] == ""


def test_many_teams_still_make_exactly_one_alert(tmp_path, settings):
    b = Builder().account()
    for team in ("sales", "engineering", "support", "finance"):
        b.contacts(HOT // 4, team=team)
    result = _evaluate(b, tmp_path, settings)
    assert len(result.alerts) == 1 and result.alerts[0]["reason"] == ACME_REASON


# --- hot thresholds by size ----------------------------------------------------------------------


def test_small_orgs_need_the_floor_of_50(tmp_path, settings):
    # 49 of 60 is 82% of employees, but SMB's floor is 50 daily users, to cut noise.
    assert _evaluate(Builder().account(employees="60").contacts(FLOOR - 1), tmp_path / "a", settings).alerts == []
    result = _evaluate(Builder().account(employees="60").contacts(FLOOR), tmp_path / "b", settings)
    assert [a["reason"] for a in result.alerts] == [FLOOR_REASON]
    m = _metric(result)
    assert (m["daily_contacts_window"], m["adoption_rule"], m["adoption_threshold"]) == ("50", "floor", "50")
    assert result.crm[0]["last_signal"] == (
        "adoption: 50 contacts each active on 10+ distinct dates in 14 days, 50 or more, the SMB floor "
        "(distinct-date proxy, not same-day daily actives)"
    )


@pytest.mark.parametrize("employees", ["1", "99", "100", "200", "245"])
def test_the_floor_applies_wherever_20_percent_is_lower(tmp_path, settings, employees):
    assert _evaluate(Builder().account(employees=employees).contacts(49), tmp_path / "a", settings).alerts == []
    result = _evaluate(Builder().account(employees=employees).contacts(50), tmp_path / "b", settings)
    assert len(result.alerts) == 1 and _metric(result)["adoption_rule"] == "floor"


@pytest.mark.parametrize(
    ("employees", "below", "at", "segment"),
    [
        ("249", 49, 50, "SMB"),  # 49.8 rounds up to 50: a tie with the floor keeps the share wording
        ("250", 49, 50, "SMB"),
        ("251", 50, 51, "SMB"),  # 20% of 251 is 50.2 -> 51: the share is now above the floor
        ("499", 99, 100, "SMB"),  # SMB's top (cutoffs since 2026-12-29): 99.8 rounds up to 100
        ("500", 99, 100, "MM"),  # MM's bottom
        ("1000", 199, 200, "MM"),
        ("2499", 499, 500, "MM"),  # MM's top: 499.8 rounds up to 500
        ("2500", 499, 500, "Enterprise"),  # Enterprise's bottom
        ("5000", 999, 1000, "Enterprise"),  # 20% of 5,000 is exactly the cap; a tie keeps the share
    ],
)
def test_share_boundary_in_each_segment(tmp_path, settings, employees, below, at, segment):
    assert _evaluate(Builder().account(employees=employees).contacts(below), tmp_path / "a", settings).alerts == []
    result = _evaluate(Builder().account(employees=employees).contacts(at), tmp_path / "b", settings)
    assert len(result.alerts) == 1 and f"the {segment} threshold of 20%" in result.alerts[0]["reason"]


def test_segment_thresholds_come_from_config(tmp_path, settings):
    s = _config(lambda v2: _seg(v2, "SMB")["adoption"].update(share=0.3))
    assert _evaluate(Builder().account().contacts(HOT), tmp_path / "a", s).alerts == []  # 80 < 30% of 400
    alerts = _evaluate(Builder().account().contacts(120), tmp_path / "b", s).alerts
    assert alerts[0]["reason"].endswith("30.0% of 400 employees, at or above the SMB threshold of 30%")


def test_missing_count_uses_the_floor(tmp_path, settings):
    assert _evaluate(Builder().account(employees="").contacts(FLOOR - 1), tmp_path / "a", settings).alerts == []
    result = _evaluate(Builder().account(employees="").contacts(FLOOR), tmp_path / "b", settings)
    assert [(a["owner_id"], a["reason"]) for a in result.alerts] == [("AE-1", MISSING_REASON)]
    assert _codes(result) == []  # a missing count alone still holds nothing
    m = _metric(result)
    assert (m["size_tier"], m["penetration"], m["adoption_rule"], m["adoption_threshold"]) == (
        "SMB",
        "",
        "count_only",
        "50",
    )


INVALID_CAP_REASON = f"1000 distinct contacts {WINDOW}: 1000 or more, the invalid-count cap (no segment)"


@pytest.mark.parametrize(
    ("employees", "segment"),
    [("5001", "Enterprise"), ("9999", "Enterprise"), ("10000", "Strategic"), ("250000", "Strategic")],
)
def test_1000_daily_users_is_hot_at_any_size(tmp_path, settings, employees, segment):
    # 20% of these would need more than 1,000; 1,000+ daily users is hot regardless (2026-12-28).
    assert _evaluate(Builder().account(employees=employees).contacts(CAP - 1), tmp_path / "a", settings).alerts == []
    result = _evaluate(Builder().account(employees=employees).contacts(CAP), tmp_path / "b", settings)
    assert [(a["owner_id"], a["segment"], a["reason"]) for a in result.alerts] == [
        ("AE-1", segment, f"1000 distinct contacts {WINDOW}: 1000 or more, the {segment} cap")
    ]
    m = _metric(result)
    assert (m["size_tier"], m["adoption_rule"], m["adoption_threshold"]) == (segment, "any_size", "1000")
    assert result.crm[0]["last_signal"] == (
        f"adoption: 1000 contacts each active on 10+ distinct dates in 14 days, 1000 or more, the {segment} cap "
        "(distinct-date proxy, not same-day daily actives)"
    )


@pytest.mark.parametrize("employees", ["-5", "0", "abc", "1,200"])
def test_invalid_count_is_hot_only_at_1000_and_then_routes(tmp_path, settings, employees):
    # Decided 2026-12-28: an invalid count has no size rule, only the any-size 1,000. At 1,000+ the alert is
    # routed, not held, while the size still goes to review.
    low = _evaluate(Builder().account(employees=employees).contacts(CAP - 1), tmp_path / "a", settings)
    assert low.alerts == [] and _codes(low) == ["size_invalid"]  # no adoption_alert_held item either
    m = _metric(low)
    assert (m["daily_contacts_window"], m["adoption_rule"], m["adoption_threshold"], m["adoption"]) == (
        "999",
        "any_size",
        "1000",
        "no",
    )
    result = _evaluate(Builder().account(employees=employees).contacts(CAP), tmp_path / "b", settings)
    assert [(a["owner_id"], a["segment"], a["reason"]) for a in result.alerts] == [("AE-1", "", INVALID_CAP_REASON)]
    assert _codes(result) == ["size_invalid"]  # the size still needs fixing; the alert isn't held for it
    size_item = next(r for r in result.review if r["reason_code"] == "size_invalid")
    assert size_item["detail"].endswith("; adoption alert routed anyway on the 1000+ invalid-count cap")


def test_invalid_count_at_1000_is_still_held_for_an_owner_problem(tmp_path, settings):
    result = _evaluate(Builder().account(employees="-5", owner="").contacts(CAP), tmp_path, settings)
    assert result.alerts == [] and _codes(result) == ["adoption_alert_held", "sales_owner_missing", "size_invalid"]


# --- signal boundaries and coexistence --------------------------------------------------------


def _growth_builder(prior: int, last: int) -> Builder:
    """One contact, active on all 14 days: ``prior`` words on day 13, ``last`` words on day 0."""
    b = Builder().account()
    b.rows["contacts.csv"].append(["g1", "A-0001", "g1@a-0001.example", "ops", "", _day(400)])
    for d in range(14):
        words = last if d == 0 else prior if d == 13 else 0
        b.rows["usage.csv"].append(["g1", _day(d), words])
    return b


@pytest.mark.parametrize(
    ("prior", "last", "growth", "signal"),
    [
        (10_000, 12_000, "0.2000", "yes"),  # exactly +20%
        (10_000, 11_999, "0.1999", "no"),  # just under
        (10_000, 9_000, "-0.1000", "no"),  # decline
        (0, 5_000, "", "no"),  # no baseline is not growth
        (0, 0, "", "no"),
    ],
)
def test_week_over_week_boundaries(tmp_path, settings, prior, last, growth, signal):
    result = _evaluate(_growth_builder(prior, last), tmp_path, settings)
    m = _metric(result)
    assert (m["prior_words"], m["last_words"], m["wow_growth"], m["signal"]) == (str(prior), str(last), growth, signal)
    assert result.alerts == []
    crm = result.crm[0]
    if signal == "yes":
        assert (crm["last_signal"], crm["last_signal_date"]) == ("words dictated up 20% week over week", "2026-12-15")
    else:
        assert (crm["last_signal"], crm["last_signal_date"]) == ("", "")


def test_intervals_are_two_separate_trailing_seven_day_blocks(tmp_path, settings):
    # Words on day 7 belong to the earlier interval (12-02..12-08); day 6 to the trailing one (12-09..12-15).
    b = Builder().account()
    b.rows["contacts.csv"].append(["g1", "A-0001", "g1@a-0001.example", "ops", "", _day(400)])
    b.rows["usage.csv"] += [["g1", _day(7), 1000], ["g1", _day(6), 1300], ["g1", _day(14), 99_999]]
    m = _metric(_evaluate(b, tmp_path, settings))
    assert (m["prior_words"], m["last_words"], m["wow_growth"]) == ("1000", "1300", "0.3000")  # day 14 ignored


def test_hot_and_signal_together_make_one_alert_and_crm_records_hot(tmp_path, settings):
    b = Builder().account().contacts(HOT, days=range(14), words=1000)
    b.rows["usage.csv"] = [
        [cid, day, 1250 if day >= _day(6) else 1000] for cid, day, _ in b.rows["usage.csv"]
    ]  # +25% in the trailing interval
    result = _evaluate(b, tmp_path, settings)
    assert len(result.alerts) == 1
    assert result.alerts[0]["reason"] == ACME_REASON + "; words dictated up 25% week over week"
    m = _metric(result)
    assert (m["adoption"], m["signal"]) == ("yes", "yes")
    assert result.crm[0]["last_signal"] == ACME_LAST_SIGNAL


# --- penetration and deferred v1 rules --------------------------------------------------------


def test_penetration_is_a_metric_not_an_alert(tmp_path, settings):
    # 12 of 100 employees active daily would fire v1's 10% rule; v2's share rule needs 20%.
    result = _evaluate(Builder().account(employees="100").contacts(12), tmp_path, settings)
    assert result.alerts == [] and _metric(result)["penetration"] == "0.1200"


def test_penetration_counts_contacts_active_at_least_once(tmp_path, settings):
    b = Builder().account(employees="200").contacts(3, days=[0]).contacts(2, team="sales", days=[20])
    m = _metric(_evaluate(b, tmp_path, settings))
    assert (m["known_contacts"], m["active_contacts_window"], m["penetration"]) == ("5", "3", "0.0150")


@pytest.mark.parametrize("employees", ["0", "abc"])
def test_invalid_size_gives_unknown_penetration_and_review(tmp_path, settings, employees):
    result = _evaluate(Builder().account(employees=employees).contacts(3), tmp_path, settings)
    m = _metric(result)
    assert (m["size_status"], m["penetration"], m["size_tier"]) == ("invalid", "", "")
    assert _codes(result) == ["size_invalid"]


@pytest.mark.parametrize("employees", ["", "   "])
def test_missing_size_takes_the_default_segment_without_review(tmp_path, settings, employees):
    result = _evaluate(Builder().account(employees=employees).contacts(3), tmp_path, settings)
    m = _metric(result)
    assert (m["size_status"], m["penetration"], m["size_tier"], m["employees"]) == ("missing", "", "SMB", "")
    assert _codes(result) == []
    assert (result.crm[0]["size_tier"], result.crm[0]["changed"]) == ("SMB", "size_tier")


def test_missing_size_alone_does_not_hold_a_hot_alert(tmp_path, settings):
    result = _evaluate(Builder().account(employees="").contacts(FLOOR), tmp_path, settings)
    assert [(a["account_id"], a["owner_id"]) for a in result.alerts] == [("A-0001", "AE-1")]
    assert _codes(result) == []


# --- owners -------------------------------------------------------------------------------------


def test_an_owner_from_another_segment_still_gets_the_alert_and_revops_reviews_it(tmp_path, settings):
    b = Builder().account().contacts(HOT).owner_segment("AE-1", "MM")  # A-0001 is SMB (400 employees)
    result = _evaluate(b, tmp_path, settings)
    assert [(a["owner_id"], a["segment"]) for a in result.alerts] == [("AE-1", "SMB")]  # never reassigned
    assert _codes(result) == ["owner_segment_mismatch"]  # not a holding reason
    item = next(r for r in result.review if r["reason_code"] == "owner_segment_mismatch")
    assert item == {
        "queue": "account_review",
        "subject": "A-0001",
        "reason_code": "owner_segment_mismatch",
        "detail": "account is SMB (400 employees) but its Sales owner AE-1 covers MM; alerts still go to AE-1; "
        "never reassigned automatically: RevOps decides",
    }
    assert _metric(result)["sales_owner"] == "AE-1"


def test_a_mismatch_is_flagged_with_no_alert_too(tmp_path, settings):
    result = _evaluate(Builder().account().contacts(3).owner_segment("AE-1", "Enterprise"), tmp_path, settings)
    assert result.alerts == [] and _codes(result) == ["owner_segment_mismatch"]


def test_an_owner_segment_unknown_to_the_config_is_a_mismatch_not_an_error(tmp_path, settings):
    result = _evaluate(Builder().account().contacts(HOT).owner_segment("AE-1", "Mid-Market"), tmp_path, settings)
    assert [a["owner_id"] for a in result.alerts] == ["AE-1"]
    assert _codes(result) == ["owner_segment_mismatch"]


def test_a_missing_count_is_compared_as_its_default_segment(tmp_path, settings):
    ok = _evaluate(Builder().account(employees="").contacts(3).owner_segment("AE-1", "SMB"), tmp_path / "a", settings)
    assert _codes(ok) == []
    off = _evaluate(Builder().account(employees="").contacts(3).owner_segment("AE-1", "MM"), tmp_path / "b", settings)
    assert _codes(off) == ["owner_segment_mismatch"]


def test_an_invalid_count_has_no_segment_to_compare(tmp_path, settings):
    result = _evaluate(Builder().account(employees="-5").contacts(3).owner_segment("AE-1", "SMB"), tmp_path, settings)
    assert _codes(result) == ["size_invalid"]


def test_a_held_alert_is_still_held_and_the_mismatch_is_listed_too(tmp_path, settings):
    b = Builder().account(owner="AE-1").assign("A-0001", "AE-2", start=30).contacts(HOT)
    b.owner_segment("AE-1", "SMB")
    result = _evaluate(b, tmp_path, settings)
    # Two current owners: no one owner to compare, so only the conflict and the held alert.
    assert result.alerts == [] and _codes(result) == ["adoption_alert_held", "sales_owner_conflict"]


def test_missing_sales_owner_holds_the_alert_in_review(tmp_path, settings):
    result = _evaluate(Builder().account(owner="").contacts(HOT), tmp_path, settings)
    assert result.alerts == []
    assert _codes(result) == ["adoption_alert_held", "sales_owner_missing"]
    held = next(r for r in result.review if r["reason_code"] == "adoption_alert_held")
    assert held["detail"] == f"adoption alert held, not routed (sales_owner_missing): {ACME_REASON}"


def test_conflicting_sales_owners_hold_the_alert_in_review(tmp_path, settings):
    b = Builder().account(owner="AE-1").assign("A-0001", "AE-2", start=30).contacts(HOT)
    result = _evaluate(b, tmp_path, settings)
    assert result.alerts == []
    assert _codes(result) == ["adoption_alert_held", "sales_owner_conflict"]
    assert _metric(result)["owner_status"] == "conflict: AE-1, AE-2"


def test_invalid_size_goes_to_review_with_no_alert_to_hold(tmp_path, settings):
    result = _evaluate(Builder().account(employees="-5").contacts(21), tmp_path, settings)
    assert result.alerts == []
    assert _codes(result) == ["size_invalid"]


def test_dated_reassignment_routes_to_the_new_owner(tmp_path, settings):
    b = Builder().account(owner="AE-3", start=300)
    b.rows["owner_assignments.csv"][-1][4] = _day(10)  # AE-3 until 12-05
    b.assign("A-0001", "AE-2", start=9).contacts(HOT)  # AE-2 from 12-06
    assert [a["owner_id"] for a in _evaluate(b, tmp_path, settings).alerts] == ["AE-2"]


def test_future_reassignment_does_not_apply_yet(tmp_path, settings):
    b = Builder().account(owner="AE-3", start=300)
    b.rows["owner_assignments.csv"][-1][4] = _day(0)  # AE-3 through as-of, inclusive
    b.assign("A-0001", "AE-2", start=-1).contacts(HOT)  # AE-2 from the day after as-of
    assert [a["owner_id"] for a in _evaluate(b, tmp_path, settings).alerts] == ["AE-3"]


def test_signature_never_swaps_the_owner(tmp_path, settings):
    b = Builder().account(owner="AE-1", start=300, signed=_day(20))
    b.assign("A-0001", "CSM-1", start=20, role="cs").contacts(HOT)  # CS joins at signature; Sales stays
    result = _evaluate(b, tmp_path, settings)
    assert [a["owner_id"] for a in result.alerts] == ["AE-1"]
    assert result.crm[0]["signed_date"] == _day(20)


def test_cs_owner_alone_is_not_a_sales_owner(tmp_path, settings):
    b = Builder().account(owner="").assign("A-0001", "CSM-1", start=100, role="cs").contacts(HOT)
    result = _evaluate(b, tmp_path, settings)
    assert result.alerts == [] and "sales_owner_missing" in _codes(result)


# --- input validation ---------------------------------------------------------------------------


def _valid() -> Builder:
    return Builder().account().contacts(2)


def _mutate(name, fn):
    def apply(b: Builder) -> Builder:
        fn(b.rows[name])
        return b

    return apply


BAD_INPUTS = {
    "duplicate_usage_row": (_mutate("usage.csv", lambda r: r.append(list(r[0]))), "duplicate usage row"),
    "future_usage": (_mutate("usage.csv", lambda r: r.append([r[0][0], _day(-1), 5])), "after as-of"),
    "usage_before_signup": (_mutate("usage.csv", lambda r: r.append([r[0][0], _day(500), 5])), "before"),
    "usage_unknown_contact": (_mutate("usage.csv", lambda r: r.append(["ghost", _day(1), 5])), "doesn't exist"),
    "negative_words": (_mutate("usage.csv", lambda r: r[0].__setitem__(2, "-5")), "whole number"),
    "decimal_words": (_mutate("usage.csv", lambda r: r[0].__setitem__(2, "1.5")), "whole number"),
    "bad_usage_date": (_mutate("usage.csv", lambda r: r[0].__setitem__(1, "2026-02-30")), "not a date"),
    "contact_unknown_account": (_mutate("contacts.csv", lambda r: r[0].__setitem__(1, "A-9999")), "doesn't exist"),
    "duplicate_contact": (_mutate("contacts.csv", lambda r: r.append(list(r[0]))), "duplicate contact_id"),
    "signup_after_as_of": (_mutate("contacts.csv", lambda r: r[0].__setitem__(5, _day(-3))), "after as-of"),
    "duplicate_account": (_mutate("accounts.csv", lambda r: r.append(list(r[0]))), "duplicate account_id"),
    "assignment_unknown_owner": (
        _mutate("owner_assignments.csv", lambda r: r[0].__setitem__(1, "AE-99")),
        "doesn't exist",
    ),
    "assignment_role_mismatch": (
        _mutate("owner_assignments.csv", lambda r: r[0].__setitem__(1, "CSM-1")),
        "is a cs owner",
    ),
    "assignment_end_before_start": (
        _mutate("owner_assignments.csv", lambda r: r[0].__setitem__(4, _day(400))),
        "before start_date",
    ),
    "domain_unknown_account": (
        _mutate("account_domains.csv", lambda r: r.append(["A-9999", "x.example", "primary"])),
        "doesn't exist",
    ),
    "crm_duplicate": (_mutate("mock_salesforce_accounts.csv", lambda r: r.append(list(r[0]))), "duplicate mock CRM"),
    "ragged_row": (_mutate("contacts.csv", lambda r: r[0].append("extra")), "expected 6 fields"),
    "sales_owner_without_segment": (
        _mutate("owners.csv", lambda r: r[0].__setitem__(2, "")),
        "AE-1 is a Sales owner with no segment",
    ),
    "cs_owner_with_segment": (
        _mutate("owners.csv", lambda r: next(o for o in r if o[0] == "CSM-1").__setitem__(2, "MM")),
        "CSM-1 is a cs owner: segment must be blank",
    ),
}


@pytest.mark.parametrize("name", BAD_INPUTS)
def test_bad_inputs_are_rejected_with_file_and_line(tmp_path, settings, name):
    mutate, message = BAD_INPUTS[name]
    folder = mutate(_valid()).write(tmp_path / "in")
    with pytest.raises(ev.V2DataError, match=message) as err:
        ev.load_v2_data(folder, settings)
    assert ".csv:" in str(err.value)


def test_wrong_header_and_missing_file_are_rejected(tmp_path, settings):
    folder = _valid().write(tmp_path / "in")
    (folder / "usage.csv").write_text("contact_id,date,words\n")
    with pytest.raises(ev.V2DataError, match="expected columns"):
        ev.load_v2_data(folder, settings)
    (folder / "usage.csv").unlink()
    with pytest.raises(ev.V2DataError, match="not found"):
        ev.load_v2_data(folder, settings)


def test_the_expected_file_is_never_needed(tmp_path, settings):
    folder = _valid().write(tmp_path / "in")  # the builder writes no _expected.csv
    assert not (folder / "_expected.csv").exists()
    ev.load_v2_data(folder, settings)


# --- output safety and CLI ----------------------------------------------------------------------


def test_refuses_existing_output_and_the_input_folder(tmp_path, settings):
    folder = _valid().write(tmp_path / "in")
    result = ev.evaluate_v2(ev.load_v2_data(folder, settings), settings)
    before = _snapshot(folder)
    with pytest.raises(gen.OutputCollisionError, match="input folder"):
        ev.write_v2_outputs(result, folder, data_dir=folder)
    assert _snapshot(folder) == before
    ev.write_v2_outputs(result, tmp_path / "out", data_dir=folder)
    written = _snapshot(tmp_path / "out")
    with pytest.raises(gen.OutputCollisionError, match="never replaced"):
        ev.write_v2_outputs(result, tmp_path / "out", data_dir=folder)
    assert _snapshot(tmp_path / "out") == written


def test_an_output_appearing_midway_is_not_truncated(tmp_path, settings, monkeypatch):
    folder = _valid().write(tmp_path / "in")
    result = ev.evaluate_v2(ev.load_v2_data(folder, settings), settings)
    out = tmp_path / "out"  # created by the run itself
    real_open = ev._open_new

    def open_then_collide(path):
        if path.name == "mock_crm_updates.csv":
            path.write_text("someone else's\n")  # appears after the precheck
        return real_open(path)

    monkeypatch.setattr(ev, "_open_new", open_then_collide)
    with pytest.raises(gen.OutputCollisionError, match="nothing was deleted"):
        ev.write_v2_outputs(result, out, data_dir=folder)
    assert (out / "mock_crm_updates.csv").read_text() == "someone else's\n"


def test_cli_exit_codes(tmp_path, capsys):
    folder = _mutate("usage.csv", lambda r: r.append(list(r[0])))(_valid()).write(tmp_path / "bad")
    assert (
        main(["evaluate-v2", "--data", str(folder), "--out", str(tmp_path / "o1"), "--config", str(ADOPTION_CONFIG)])
        == 2
    )
    assert "duplicate usage row" in capsys.readouterr().err
    assert not (tmp_path / "o1").exists()
    good = _valid().write(tmp_path / "good")
    args = ["evaluate-v2", "--data", str(good), "--out", str(tmp_path / "o2"), "--config", str(ADOPTION_CONFIG)]
    assert main(args) == 0
    assert main(args) == 2  # never replaces an existing output


def test_acme_last_signal_names_the_distinct_date_proxy(fixture_run):
    _, out = fixture_run
    crm = next(r for r in _read(out, "mock_crm_updates.csv") if r["account_id"] == "A-0001")
    assert crm["last_signal"] == ACME_LAST_SIGNAL
    assert "daily contacts" not in crm["last_signal"] and "DAU" not in crm["last_signal"]


# --- review finding 1: keep an existing tier when the size is missing or invalid ----------------


def _cli_run(tmp_path, b):
    folder = b.write(tmp_path / "in")
    out = tmp_path / "out"
    assert main(["evaluate-v2", "--data", str(folder), "--out", str(out), "--config", str(ADOPTION_CONFIG)]) == 0
    return out


def test_invalid_size_keeps_the_existing_crm_tier(tmp_path, settings):
    out = _cli_run(tmp_path, Builder().account(employees="-5", tier="Enterprise").contacts(21))
    crm = _read(out, "mock_crm_updates.csv")[0]
    assert crm["size_tier"] == "Enterprise"  # kept, not cleared or recomputed
    assert "size_tier" not in crm["changed"].split(";")
    review = {r["reason_code"]: r["detail"] for r in _read(out, "review_queue.csv")}
    assert set(review) == {"size_invalid"}  # never hot, so there is no alert to hold
    assert review["size_invalid"].endswith("existing mock CRM tier 'Enterprise' kept")
    assert _read(out, "alerts.csv") == []
    metrics = _read(out, "account_metrics.csv")[0]
    assert (metrics["size_tier"], metrics["penetration"]) == ("", "")  # still unknown in the metrics


def test_missing_size_keeps_the_existing_crm_tier(tmp_path, settings):
    out = _cli_run(tmp_path, Builder().account(employees="", tier="Enterprise").contacts(FLOOR))
    crm = _read(out, "mock_crm_updates.csv")[0]
    assert crm["size_tier"] == "Enterprise"  # an existing tier is never replaced by the default
    assert "size_tier" not in crm["changed"].split(";")
    assert _read(out, "review_queue.csv") == []  # a missing count alone is not a review reason
    assert [a["owner_id"] for a in _read(out, "alerts.csv")] == ["AE-1"]
    metrics = _read(out, "account_metrics.csv")[0]
    assert (metrics["size_status"], metrics["size_tier"], metrics["penetration"]) == ("missing", "SMB", "")


def test_missing_size_fills_a_blank_crm_tier_with_the_default(tmp_path, settings):
    out = _cli_run(tmp_path, Builder().account(employees="", tier="").contacts(2))
    crm = _read(out, "mock_crm_updates.csv")[0]
    assert (crm["size_tier"], crm["changed"]) == ("SMB", "size_tier")


def test_a_valid_size_still_replaces_a_stale_tier(tmp_path, settings):
    result = _evaluate(Builder().account(employees="60", tier="Enterprise").contacts(2), tmp_path, settings)
    assert (result.crm[0]["size_tier"], result.crm[0]["changed"]) == ("SMB", "size_tier")


# --- review finding 3: one email on several contact IDs ----------------------------------------


def _add_contact(b: Builder, cid, aid, email, team="engineering", days=range(14)):
    b.rows["contacts.csv"].append([cid, aid, email, team, "", _day(400)])
    b.rows["usage.csv"] += [[cid, _day(d), 1000] for d in days]
    return b


def test_seventy_nine_plus_a_duplicate_email_is_held_not_hot(tmp_path, settings):
    b = Builder().account().contacts(HOT - 1)
    first_email = b.rows["contacts.csv"][0][2]
    _add_contact(b, "dup-1", "A-0001", "  " + first_email.upper() + " ")  # same person after trim + lowercase
    result = _evaluate(b, tmp_path, settings)
    assert result.alerts == []  # 80 contact IDs, but maybe only 79 people
    assert _codes(result) == ["duplicate_contact_identity", "possible_adoption_held"]
    identity = [r for r in result.review if r["queue"] == "identity_review"]
    assert [(r["subject"], r["reason_code"]) for r in identity] == [(first_email, "duplicate_contact_identity")]
    assert "A-0001-engineering-0, dup-1" in identity[0]["detail"]
    m = _metric(result)
    assert (m["penetration"], m["identity_status"]) == ("untrusted", f"duplicate email: {first_email}")
    assert (result.crm[0]["last_signal"], result.crm[0]["last_signal_date"]) == ("", "")  # nothing parked


def test_eighty_distinct_plus_a_duplicate_is_still_held(tmp_path, settings):
    b = Builder().account().contacts(HOT)
    _add_contact(b, "dup-1", "A-0001", b.rows["contacts.csv"][0][2])
    result = _evaluate(b, tmp_path, settings)
    assert result.alerts == [] and "possible_adoption_held" in _codes(result)  # fail closed until a person resolves it


def test_a_duplicate_email_across_two_accounts_holds_both(tmp_path, settings):
    b = Builder().account("A-0001").contacts(HOT).account("A-0002", owner="AE-2").contacts(HOT, aid="A-0002")
    _add_contact(b, "dup-1", "A-0002", b.rows["contacts.csv"][0][2])  # A-0001's first contact, also on A-0002
    result = _evaluate(b, tmp_path, settings)
    assert result.alerts == []
    for aid in ("A-0001", "A-0002"):
        assert _codes(result, aid) == ["duplicate_contact_identity", "possible_adoption_held"]
    identity = [r for r in result.review if r["queue"] == "identity_review"]
    assert len(identity) == 1 and "A-0001, A-0002" in identity[0]["detail"]


def test_a_duplicate_between_a_known_and_an_unassociated_contact_holds_the_account(tmp_path, settings):
    b = Builder().account().contacts(HOT)
    _add_contact(b, "inbound-1", "", b.rows["contacts.csv"][0][2])
    result = _evaluate(b, tmp_path, settings)
    assert result.alerts == [] and "duplicate_contact_identity" in _codes(result)
    assert _metric(result)["known_contacts"] == "untrusted"  # not presented as a confirmed count


def test_unique_emails_are_not_flagged(tmp_path, settings):
    result = _evaluate(Builder().account().contacts(HOT), tmp_path, settings)
    assert len(result.alerts) == 1 and not [r for r in result.review if r["queue"] == "identity_review"]
    assert _metric(result)["identity_status"] == "ok"


# --- review finding 4: absent rows (complete-coverage assumption) ------------------------------


def test_absent_usage_rows_count_as_no_activity_under_the_coverage_assumption(tmp_path, settings):
    """The evaluator assumes complete coverage: a missing row means no activity that day. These tests
    pin that behavior; they don't make it safe for partial real exports."""
    b = Builder().account(employees="100")
    _add_contact(b, "nine", "A-0001", "nine@a-0001.example", days=range(9))  # no rows on 9..13
    _add_contact(b, "none", "A-0001", "none@a-0001.example", days=[])  # no rows at all
    _add_contact(b, "last-week", "A-0001", "lw@a-0001.example", days=range(3))  # nothing in the earlier interval
    m = _metric(_evaluate(b, tmp_path, settings))
    assert (m["known_contacts"], m["active_contacts_window"], m["top_team_qualifying_contacts"]) == ("3", "2", "0")
    # prior: "nine" on days 7-8 = 2,000; trailing: "nine" days 0-6 (7,000) + "last-week" days 0-2 (3,000).
    assert (m["prior_words"], m["last_words"], m["wow_growth"], m["signal"]) == ("2000", "10000", "4.0000", "yes")
    only_recent = Builder().account()
    _add_contact(only_recent, "r", "A-0001", "r@a-0001.example", days=range(7))
    m = _metric(_evaluate(only_recent, tmp_path / "b", settings))
    assert (m["prior_words"], m["wow_growth"], m["signal"]) == ("0", "", "no")  # absent baseline is not growth


# --- review finding 5: future CRM dates rejected; scheduled assignments allowed ---------------


@pytest.mark.parametrize("column", ["last_signal_date", "signed_date"])
def test_future_crm_dates_are_rejected(tmp_path, settings, column):
    b = _valid()
    index = {"last_signal_date": 3, "signed_date": 4}[column]
    b.rows["mock_salesforce_accounts.csv"][0][index] = _day(-1)
    with pytest.raises(ev.V2DataError, match=f"{column} 2026-12-16 is after as-of 2026-12-15"):
        ev.load_v2_data(b.write(tmp_path / "in"), settings)


def test_crm_dates_on_as_of_are_accepted(tmp_path, settings):
    b = Builder().account(signed=_day(0), last=("earlier note", _day(0))).contacts(2)
    result = _evaluate(b, tmp_path, settings)
    assert (result.crm[0]["signed_date"], result.crm[0]["last_signal"]) == ("2026-12-15", "earlier note")


def test_scheduled_future_owner_assignment_is_valid_input(tmp_path, settings):
    b = Builder().account(owner="AE-1").contacts(HOT)
    b.assign("A-0001", "AE-2", start=-30, end=-60)  # 2027-01-14 to 2027-02-13: scheduled, not yet current
    result = _evaluate(b, tmp_path, settings)
    assert [a["owner_id"] for a in result.alerts] == ["AE-1"]


# --- review finding 6: output location and write-time failure -------------------------------------


@pytest.mark.parametrize("relative", [".", "sub", "sub/deeper"])
def test_outputs_inside_the_input_tree_are_refused(tmp_path, settings, relative):
    folder = _valid().write(tmp_path / "in")
    result = ev.evaluate_v2(ev.load_v2_data(folder, settings), settings)
    before = _snapshot(folder)
    with pytest.raises(gen.OutputCollisionError, match="inside the input folder"):
        ev.write_v2_outputs(result, folder / relative, data_dir=folder)
    assert _snapshot(folder) == before and not (folder / "sub").exists()


def test_an_existing_empty_folder_is_not_a_new_location(tmp_path, settings):
    folder = _valid().write(tmp_path / "in")
    result = ev.evaluate_v2(ev.load_v2_data(folder, settings), settings)
    (tmp_path / "out").mkdir()
    with pytest.raises(gen.OutputCollisionError, match="already exists"):
        ev.write_v2_outputs(result, tmp_path / "out", data_dir=folder)
    assert list((tmp_path / "out").iterdir()) == []


def test_a_write_failure_partway_names_every_created_file_and_deletes_nothing(tmp_path, settings, monkeypatch):
    """Distinct from the collision test: here the disk fails while the third file is half written."""
    folder = _valid().write(tmp_path / "in")
    result = ev.evaluate_v2(ev.load_v2_data(folder, settings), settings)
    (tmp_path / "unrelated.txt").write_text("keep\n")
    inputs = _snapshot(folder)
    real_open = ev._open_new

    class FailsAfterSomeBytes:
        def __init__(self, f):
            self.f = f

        def write(self, text):
            self.f.write(text[:5])
            self.f.flush()
            raise OSError(28, "No space left on device")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.f.close()

    def open_failing(path):
        f = real_open(path)
        return FailsAfterSomeBytes(f) if path.name == "mock_crm_updates.csv" else f

    monkeypatch.setattr(ev, "_open_new", open_failing)
    out = tmp_path / "out"
    with pytest.raises(gen.OutputWriteError) as err:
        ev.write_v2_outputs(result, out, data_dir=folder)
    message = str(err.value)
    assert "can't write mock_crm_updates.csv: No space left on device" in message
    assert "alerts.csv, review_queue.csv, mock_crm_updates.csv (the last may be incomplete)" in message
    assert "nothing was deleted" in message
    assert sorted(p.name for p in out.iterdir()) == ["alerts.csv", "mock_crm_updates.csv", "review_queue.csv"]
    assert len((out / "mock_crm_updates.csv").read_text()) == 5  # the partial file is left for a person
    assert (tmp_path / "unrelated.txt").read_text() == "keep\n" and _snapshot(folder) == inputs


# --- duplicate identities through the CLI: affected values must not look confirmed -----------------

POSSIBLE_HOT_DETAIL = (
    "possible adoption alert held, not routed (duplicate_contact_identity): raw counts may be inflated by contact IDs "
    "that share an email, so the hot threshold is unverified until the identities are resolved"
)
# Listed by hand, not taken from the evaluator's own constant, so a column it forgets to mark fails here.
UNTRUSTED_METRICS = {
    "known_contacts": "untrusted",
    "active_contacts_window": "untrusted",
    "daily_contacts_window": "untrusted",
    "penetration": "untrusted",
    "top_team": "untrusted",
    "top_team_qualifying_contacts": "untrusted",
    "prior_words": "untrusted",
    "last_words": "untrusted",
    "wow_growth": "untrusted",
    "adoption": "untrusted",
    "signal": "untrusted",
}
TRUSTED_METRICS = {
    "account_id",
    "account_name",
    "size_status",
    "size_tier",
    "employees",
    "sales_owner",
    "owner_status",
    "adoption_rule",  # depends only on the size, not on counting people
    "adoption_threshold",
    "identity_status",
}


def _rising(b: Builder, aid: str) -> Builder:
    """Make every usage row of ``aid`` 1,000 words in the earlier interval and 1,250 in the trailing one (+25%)."""
    ids = {row[0] for row in b.rows["contacts.csv"] if row[1] == aid}
    b.rows["usage.csv"] = [
        [cid, day, (1250 if day >= _day(6) else 1000) if cid in ids else words]
        for cid, day, words in b.rows["usage.csv"]
    ]
    return b


def _cli(builder: Builder, tmp_path: Path) -> Path:
    folder = builder.write(tmp_path / "in")
    before = _snapshot(folder)
    out = tmp_path / "out"
    assert main(["evaluate-v2", "--data", str(folder), "--out", str(out), "--config", str(ADOPTION_CONFIG)]) == 0
    assert _snapshot(folder) == before  # inputs untouched
    return out


def _by_account(out: Path, name: str) -> dict[str, dict]:
    return {r["account_id"]: r for r in _read(out, name)}


def _assert_held_and_untrusted(out: Path, aid: str, email: str) -> None:
    assert not [a for a in _read(out, "alerts.csv") if a["account_id"] == aid]
    metrics = _by_account(out, "account_metrics.csv")[aid]
    assert set(metrics) == set(UNTRUSTED_METRICS) | TRUSTED_METRICS  # every column is classified
    assert {k: metrics[k] for k in UNTRUSTED_METRICS} == UNTRUSTED_METRICS
    assert metrics["identity_status"] == f"duplicate email: {email}"
    crm = _by_account(out, "mock_crm_updates.csv")[aid]
    assert (crm["last_signal"], crm["last_signal_date"]) == ("", "")  # no signal parked
    assert "last_signal" not in crm["changed"]
    items = {r["reason_code"]: r["detail"] for r in _read(out, "review_queue.csv") if r["subject"] == aid}
    assert set(items) == {"duplicate_contact_identity", "possible_adoption_held"}
    assert items["possible_adoption_held"] == POSSIBLE_HOT_DETAIL
    assert not any(ch.isdigit() for ch in items["possible_adoption_held"])  # quotes no (possibly inflated) count


def test_cli_same_account_duplicate_crossing_the_hot_threshold(tmp_path):
    b = Builder().account().contacts(HOT - 1)  # 79 people: not hot
    email = b.rows["contacts.csv"][0][2]
    _add_contact(b, "dup-1", "A-0001", email.upper())  # an 80th contact ID that may be the first person again
    _rising(b, "A-0001")  # and +25%, which would otherwise be parked as a signal
    out = _cli(b, tmp_path)
    assert _read(out, "alerts.csv") == []
    _assert_held_and_untrusted(out, "A-0001", email)
    crm = _by_account(out, "mock_crm_updates.csv")["A-0001"]
    assert (crm["size_tier"], crm["changed"]) == ("SMB", "size_tier")  # size doesn't depend on identity
    identity = [r for r in _read(out, "review_queue.csv") if r["queue"] == "identity_review"]
    assert [(r["subject"], r["reason_code"]) for r in identity] == [(email, "duplicate_contact_identity")]


def test_cli_cross_account_duplicate_holds_both_and_leaves_a_clean_account_alone(tmp_path):
    b = Builder().account("A-0001").contacts(HOT - 1)
    email = b.rows["contacts.csv"][0][2]
    b.account("A-0002", owner="AE-2").contacts(HOT - 1, aid="A-0002")
    _add_contact(b, "dup-1", "A-0002", email)  # A-0001's first contact appears on A-0002 too
    _rising(b, "A-0002")
    b.account("A-0003", owner="AE-3").contacts(HOT, aid="A-0003")  # clean: unchanged behavior
    out = _cli(b, tmp_path)
    _assert_held_and_untrusted(out, "A-0002", email)  # crosses 80 only by counting the duplicate
    metrics = _by_account(out, "account_metrics.csv")
    assert {k: metrics["A-0001"][k] for k in UNTRUSTED_METRICS} == UNTRUSTED_METRICS
    a1_items = {r["reason_code"] for r in _read(out, "review_queue.csv") if r["subject"] == "A-0001"}
    assert a1_items == {"duplicate_contact_identity"}  # not near the threshold, so no possible-hot item
    assert [(a["account_id"], a["owner_id"]) for a in _read(out, "alerts.csv")] == [("A-0003", "AE-3")]
    clean = metrics["A-0003"]
    assert (clean["known_contacts"], clean["daily_contacts_window"], clean["adoption"], clean["identity_status"]) == (
        "80",
        "80",
        "yes",
        "ok",
    )


def test_cli_associated_and_unassociated_duplicate(tmp_path):
    b = Builder().account().contacts(HOT - 1)
    email = b.rows["contacts.csv"][0][2]
    _add_contact(b, "dup-known", "A-0001", email)  # crosses 80 only if the duplicate is a different person
    _add_contact(b, "inbound-1", "", email)  # the same email, unassociated
    out = _cli(b, tmp_path)
    assert _read(out, "alerts.csv") == []
    _assert_held_and_untrusted(out, "A-0001", email)
    review = _read(out, "review_queue.csv")
    assert [(r["queue"], r["subject"]) for r in review if r["reason_code"] == "unassociated_contact"] == [
        ("inbound_review", "inbound-1")
    ]
    identity = next(r for r in review if r["queue"] == "identity_review")
    assert "A-0001-engineering-0, dup-known, inbound-1" in identity["detail"] and "unassociated" in identity["detail"]


def test_cli_one_duplicate_well_above_the_threshold_is_still_held_with_honest_wording(tmp_path):
    # 85 qualifying contact IDs with one shared email: at least 84 distinct people, so hot may well be real,
    # but the count is still unverified until the identity is resolved. The text must not claim otherwise.
    b = Builder().account().contacts(HOT + 4)
    email = b.rows["contacts.csv"][0][2]
    _add_contact(b, "dup-1", "A-0001", email)
    out = _cli(b, tmp_path)
    assert _read(out, "alerts.csv") == []
    _assert_held_and_untrusted(out, "A-0001", email)
    held = next(r for r in _read(out, "review_queue.csv") if r["reason_code"] == "possible_adoption_held")
    assert held["detail"] == POSSIBLE_HOT_DETAIL
    assert "only if" not in held["detail"] and "every contact ID" not in held["detail"]


def test_cli_duplicate_keeps_an_existing_crm_signal_and_date(tmp_path):
    b = Builder().account(tier="SMB", last=("earlier manual note", _day(30))).contacts(HOT - 1)
    email = b.rows["contacts.csv"][0][2]
    _add_contact(b, "dup-1", "A-0001", email)
    _rising(b, "A-0001")  # hot by raw count and +25%: neither may be parked
    out = _cli(b, tmp_path)
    assert _read(out, "alerts.csv") == []
    crm = _by_account(out, "mock_crm_updates.csv")["A-0001"]
    assert crm == {
        "account_id": "A-0001",
        "size_tier": "SMB",
        "last_signal": "earlier manual note",  # kept: not cleared, not replaced
        "last_signal_date": "2026-11-15",
        "signed_date": "",
        "changed": "",
    }
    metrics = _by_account(out, "account_metrics.csv")["A-0001"]
    assert {k: metrics[k] for k in UNTRUSTED_METRICS} == UNTRUSTED_METRICS


def test_cli_valid_identity_still_parks_and_alerts(tmp_path):
    b = Builder().account(tier="SMB", last=("earlier manual note", _day(30))).contacts(HOT)
    _rising(b, "A-0001")
    out = _cli(b, tmp_path)
    assert [(a["account_id"], a["owner_id"], a["reason"]) for a in _read(out, "alerts.csv")] == [
        ("A-0001", "AE-1", ACME_REASON + "; words dictated up 25% week over week")
    ]
    crm = _by_account(out, "mock_crm_updates.csv")["A-0001"]
    assert (crm["last_signal"], crm["last_signal_date"], crm["changed"]) == (
        ACME_LAST_SIGNAL,
        "2026-12-15",
        "last_signal;last_signal_date",
    )
    metrics = _by_account(out, "account_metrics.csv")["A-0001"]
    assert (metrics["known_contacts"], metrics["adoption"], metrics["signal"], metrics["identity_status"]) == (
        "80",
        "yes",
        "yes",
        "ok",
    )
