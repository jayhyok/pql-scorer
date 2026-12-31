"""v2 weekly growth list (2026-12-29): growth alone never makes an alert; it puts an account on its AE's list.

Change = active people now (the evaluator's active contacts: active at least once in the 14-day window) minus
active people in the oldest snapshot at most ``growth_lookback_days`` (90, a placeholder; since 2026-12-30 the
maximum comparison) old: with less history that is the first snapshot; with none that recent, the account is
left off (``no_recent_snapshot``). An account with an adoption alert in the same run is left off
(``adoption_alert_sent``). Ranked by people gained, then account_id, per AE and segment, up to the
segment's ``growth_list.max_accounts`` (10 in the repo config since 2026-12-31, a placeholder;
tests of the cutoff set their own). Expected values are written out here by hand.
"""

from __future__ import annotations

import copy
import csv
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from pql_scorer.cli import main
from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2 import generate as gen
from pql_scorer.v2 import growth
from pql_scorer.v2.settings import load_v2_settings, parse_v2_settings

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
RAW = yaml.safe_load(REPO_CONFIG.read_text())
AS_OF = date(2026, 12, 15)
GROWTH_COLUMNS = [
    "owner_id",
    "segment",
    "rank",
    "account_id",
    "active_people_now",
    "change",
    "days_compared",
    "share_of_employees",
    "adoption_alert",
    "owner_segment_mismatch",
]
LEFT_OFF_COLUMNS = ["account_id", "owner_id", "segment", "reason"]
AE_SEGMENT = {oid: seg for oid, role, seg in gen.OWNERS if role == "sales"}  # AE-1/2 SMB, AE-4/5 MM, AE-8 Enterprise


@pytest.fixture(scope="module")
def settings():
    s = load_v2_settings(REPO_CONFIG)
    assert s.as_of == AS_OF and s.growth_lookback_days == 90
    return s


def _day(offset: int) -> str:
    return (AS_OF - timedelta(days=offset)).isoformat()


def _read(folder: Path, name: str) -> list[dict]:
    with (folder / name).open(newline="") as f:
        return list(csv.DictReader(f))


def _config(change):
    raw = copy.deepcopy(RAW)
    change(raw["v2"])
    return parse_v2_settings(raw)


def _seg(v2: dict, label: str) -> dict:
    return next(g for g in v2["segments"] if g["label"] == label)


class Builder:
    """A minimal v2 input folder. Days are offsets back from AS_OF (0 = as-of). Owners and their segments are
    the generator's (AE-1 and AE-2 cover SMB, AE-4 and AE-5 MM, AE-8 Enterprise). Each account's active
    contacts are active on two dates in the window with the same words, so nothing is hot and nothing signals
    unless a test says so."""

    def __init__(self):
        self.rows = {name: [] for name in ev.INPUT_FILES}
        self.rows["owners.csv"] = [list(o) for o in gen.OWNERS]

    def account(self, aid, employees="400", owner="AE-1", active=10, history=None, start=300):
        """``history``: {days before as-of: active people}; the as-of snapshot (``active``) is added unless
        ``history`` already has offset 0 or is None (no snapshots at all)."""
        self.rows["accounts.csv"].append([aid, f"Account {aid}", employees])
        self.rows["account_domains.csv"].append([aid, f"{aid.lower()}.example", "primary"])
        self.rows["mock_salesforce_accounts.csv"].append([aid, "", "", "", ""])
        for o in [owner] if isinstance(owner, str) and owner else owner or []:
            self.assign(aid, o, start)
        for i in range(active):
            cid = f"{aid}-c{i}"
            self.contact(cid, aid, f"{cid.lower()}@{aid.lower()}.example")
        if history is not None:
            snaps = {0: active, **history}
            for offset in sorted(snaps, reverse=True):
                self.rows["account_snapshots.csv"].append([aid, _day(offset), snaps[offset]])
        return self

    def assign(self, aid, owner, start):
        self.rows["owner_assignments.csv"].append([aid, owner, "sales", _day(start), "", ""])
        return self

    def contact(self, cid, aid, email):
        self.rows["contacts.csv"].append([cid, aid, email, "engineering", "", _day(400)])
        for d in (1, 8):  # one date in each week-over-week interval, same words: no growth signal
            self.rows["usage.csv"].append([cid, _day(d), 100])
        return self

    def snapshot(self, aid, offset, value):
        self.rows["account_snapshots.csv"].append([aid, _day(offset), value])
        return self

    def write(self, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        for name, columns in ev.INPUT_FILES.items():
            if name == "contacts.csv":  # these rows have no department: the older header, which still loads
                columns = ev.ALSO_ACCEPTED[name][0]
            with (folder / name).open("w", newline="") as f:
                writer = csv.writer(f, lineterminator="\n")
                writer.writerow(columns)
                writer.writerows(self.rows[name])
        return folder


def _growth(b: Builder, tmp_path: Path, s) -> growth.GrowthResult:
    folder = b.write(tmp_path / "in")
    return growth.growth_list(ev.load_v2_data(folder, s), s)


def _row(result, aid):
    return next(r for r in result.listed if r["account_id"] == aid)


# --- the change -----------------------------------------------------------------------------------


def test_a_90_day_change_uses_the_oldest_snapshot_within_90_days(tmp_path, settings):
    b = Builder().account("A-0101", active=10, history={120: 1, 100: 2, 90: 5, 80: 9, 7: 9})
    row = _row(_growth(b, tmp_path, settings), "A-0101")
    assert (row["active_people_now"], row["change"], row["days_compared"]) == ("10", "5", "90")


def test_90_days_is_the_most_ever_compared(tmp_path, settings):
    """2026-12-30: 90 days is the maximum comparison. A 91-day snapshot is never used; the 89-day one is."""
    b = Builder().account("A-0101", active=10, history={91: 1, 89: 4, 7: 9})
    row = _row(_growth(b, tmp_path, settings), "A-0101")
    assert (row["change"], row["days_compared"]) == ("6", "89")


def test_with_only_snapshots_older_than_90_days_the_account_is_left_off(tmp_path, settings):
    b = Builder().account("A-0101", active=10, history={120: 1, 91: 2})
    b.rows["account_snapshots.csv"] = [r for r in b.rows["account_snapshots.csv"] if r[1] != _day(0)]
    result = _growth(b, tmp_path, settings)
    assert result.listed == []
    assert result.left_off == [
        {"account_id": "A-0101", "owner_id": "AE-1", "segment": "SMB", "reason": "no_recent_snapshot"}
    ]


def test_an_account_with_an_adoption_alert_this_run_is_left_off(tmp_path, settings):
    """2026-12-30: the AE already has an adoption alert for it in this run (the matcher keeps no history)."""
    b = Builder().account("A-0101", employees="400", active=10, history={90: 4, 0: 90})  # 10 + 80 below
    for i in range(80):  # 80 daily users = 20% of 400: an adoption alert
        cid = f"A-0101-d{i}"
        b.rows["contacts.csv"].append([cid, "A-0101", f"d{i}@a-0101.example", "engineering", "", _day(400)])
        for d in range(10):
            b.rows["usage.csv"].append([cid, _day(d), 100])
    result = _growth(b, tmp_path, settings)
    assert result.listed == []
    assert result.left_off == [
        {"account_id": "A-0101", "owner_id": "AE-1", "segment": "SMB", "reason": "adoption_alert_sent"}
    ]


def test_with_less_history_the_first_snapshot_is_used_and_the_days_are_shown(tmp_path, settings):
    b = Builder().account("A-0101", active=10, history={89: 3, 42: 6, 7: 9})
    b.account("A-0102", active=8, history={42: 2, 35: 3})
    result = _growth(b, tmp_path, settings)
    assert (_row(result, "A-0101")["change"], _row(result, "A-0101")["days_compared"]) == ("7", "89")
    assert (_row(result, "A-0102")["change"], _row(result, "A-0102")["days_compared"]) == ("6", "42")


def test_the_lookback_comes_from_config(tmp_path):
    s = _config(lambda v2: v2.update(growth_lookback_days=30))
    b = Builder().account("A-0101", active=10, history={90: 1, 35: 4, 28: 8})
    row = _row(_growth(b, tmp_path, s), "A-0101")
    assert (row["change"], row["days_compared"]) == ("2", "28")  # the oldest within 30 days


def test_active_people_now_is_the_evaluators_active_contacts(tmp_path, settings):
    b = Builder().account("A-0101", active=10, history={90: 4})
    b.contact("A-0101-quiet", "A-0101", "quiet@a-0101.example")  # active only before the window: not counted
    b.rows["usage.csv"] = [r for r in b.rows["usage.csv"] if r[0] != "A-0101-quiet"]
    b.rows["usage.csv"].append(["A-0101-quiet", _day(20), 100])
    folder = b.write(tmp_path / "in")
    data = ev.load_v2_data(folder, settings)
    metrics = ev.evaluate_v2(data, settings).metrics
    assert metrics[0]["active_contacts_window"] == "10"
    assert _row(growth.growth_list(data, settings), "A-0101")["active_people_now"] == "10"


# --- who is listed, and in what order ----------------------------------------------------------------


GAINS = {"A-0101": 3, "A-0102": 5, "A-0103": 5, "A-0104": 1, "A-0105": 7, "A-0106": 2, "A-0107": 4}


def _limit(n: int):
    """The repo config with every segment's growth_list.max_accounts set to ``n``: tests of the cutoff set their
    own limit, so they don't depend on the repo's placeholder (10)."""
    return _config(lambda v2: [g["growth_list"].update(max_accounts=n) for g in v2["segments"]])


def _seven_growing(b: Builder) -> Builder:
    for aid, gain in GAINS.items():
        b.account(aid, active=10, history={90: 10 - gain})
    return b


def test_an_ae_with_seven_growing_accounts_gets_five_ranked_by_gain_then_account(tmp_path):
    result = _growth(_seven_growing(Builder()), tmp_path, _limit(5))  # a limit of 5, set here
    assert [(r["owner_id"], r["segment"], r["rank"], r["account_id"], r["change"]) for r in result.listed] == [
        ("AE-1", "SMB", "1", "A-0105", "7"),
        ("AE-1", "SMB", "2", "A-0102", "5"),  # a tie on gain: account_id decides
        ("AE-1", "SMB", "3", "A-0103", "5"),
        ("AE-1", "SMB", "4", "A-0107", "4"),
        ("AE-1", "SMB", "5", "A-0101", "3"),
    ]
    assert result.past_limit == ["A-0106", "A-0104"]  # counted in the summary, not listed
    assert result.left_off == [] and result.not_grown == []


def test_a_different_max_accounts_for_one_segment_by_config_only(tmp_path):
    b = _seven_growing(Builder())
    for aid, gain in (("A-0201", 2), ("A-0202", 4), ("A-0203", 1)):  # MM, AE-4 (at or above MM's 1,250 minimum)
        b.account(aid, employees="1500", owner="AE-4", active=6, history={90: 6 - gain})
    folder = b.write(tmp_path / "in")
    default = _limit(5)  # every segment at 5, set here
    strict = _config(
        lambda v2: [g["growth_list"].update(max_accounts=2 if g["label"] == "SMB" else 5) for g in v2["segments"]]
    )
    before = growth.growth_list(ev.load_v2_data(folder, default), default)
    after = growth.growth_list(ev.load_v2_data(folder, strict), strict)
    assert [r["account_id"] for r in after.listed if r["segment"] == "SMB"] == ["A-0105", "A-0102"]
    assert after.past_limit == ["A-0103", "A-0107", "A-0101", "A-0106", "A-0104"]
    mm = [r for r in before.listed if r["segment"] == "MM"]
    assert mm == [r for r in after.listed if r["segment"] == "MM"]  # the other segment is unchanged
    assert [(r["account_id"], r["rank"]) for r in mm] == [("A-0202", "1"), ("A-0201", "2"), ("A-0203", "3")]


def test_flat_and_shrinking_accounts_are_counted_not_listed(tmp_path, settings):
    b = Builder().account("A-0101", active=10, history={90: 10}).account("A-0102", active=4, history={90: 9})
    b.account("A-0103", active=5, history={90: 4})
    result = _growth(b, tmp_path, settings)
    assert [r["account_id"] for r in result.listed] == ["A-0103"]
    assert result.not_grown == ["A-0101", "A-0102"]


def test_a_missing_employee_count_is_left_off_with_its_own_reason_and_stays_smb_elsewhere(tmp_path, settings):
    # Size filter (2026-12-29): a missing count can't show the account is near the top of its segment.
    b = Builder().account("A-0101", employees="", owner="AE-2", active=6, history={90: 2})
    b.account("A-0102", employees="300", owner="AE-2", active=6, history={90: 2})
    result = _growth(b, tmp_path, settings)
    assert result.left_off == [
        {"account_id": "A-0101", "owner_id": "AE-2", "segment": "SMB", "reason": "missing_employee_count"}
    ]
    assert _row(result, "A-0102")["share_of_employees"] == "0.0200"  # 6 of 300
    metrics = ev.evaluate_v2(ev.load_v2_data(tmp_path / "in", settings), settings).metrics
    m = next(m for m in metrics if m["account_id"] == "A-0101")
    assert (m["size_status"], m["size_tier"]) == ("missing", "SMB")  # still SMB everywhere else


def test_a_mismatched_account_stays_on_its_current_aes_list_and_is_marked(tmp_path, settings):
    b = Builder().account("A-0101", employees="1500", owner="AE-2", active=10, history={90: 4})  # MM, AE covers SMB
    folder = b.write(tmp_path / "in")
    data = ev.load_v2_data(folder, settings)
    row = _row(growth.growth_list(data, settings), "A-0101")
    assert (row["owner_id"], row["segment"], row["rank"]) == ("AE-2", "MM", "1")
    assert row["owner_segment_mismatch"] == "AE-2 covers SMB"
    assert ev.current_sales_owner(data.assignments, "A-0101", AS_OF)[0] == "AE-2"  # never reassigned


def test_columns_and_one_full_row(tmp_path, settings):
    b = Builder().account("A-0101", active=10, history={90: 4})
    row = _row(_growth(b, tmp_path, settings), "A-0101")
    assert list(row) == GROWTH_COLUMNS
    assert row == {
        "owner_id": "AE-1",
        "segment": "SMB",
        "rank": "1",
        "account_id": "A-0101",
        "active_people_now": "10",
        "change": "6",
        "days_compared": "90",
        "share_of_employees": "0.0250",  # 10 of 400
        "adoption_alert": "no",
        "owner_segment_mismatch": "",
    }


# --- left off --------------------------------------------------------------------------------------


def test_each_left_off_reason(tmp_path, settings):
    b = Builder()
    b.account("A-0101", employees="-5", owner="AE-2", active=6, history={90: 2})
    b.account("A-0102", owner="", active=6, history={90: 2})  # no Sales owner
    b.account("A-0103", owner=["AE-1", "AE-5"], active=6, history={90: 2})  # two current Sales owners
    b.account("A-0104", active=6, history={90: 2})
    b.contact("A-0104-dup", "A-0104", "a-0104-c0@a-0104.example")  # shares an email with A-0104-c0
    b.account("A-0105", active=6, history={})  # only the as-of snapshot
    b.account("A-0106", active=6, history=None)  # no snapshot at all
    b.rows["account_snapshots.csv"] = [r for r in b.rows["account_snapshots.csv"] if r[0] != "A-0104"]
    b.snapshot("A-0104", 90, 2).snapshot("A-0104", 0, 7)  # the evaluator counts 7 contact IDs
    result = _growth(b, tmp_path, settings)
    assert result.listed == []
    assert result.left_off == [
        {"account_id": "A-0101", "owner_id": "AE-2", "segment": "", "reason": "invalid_employee_count"},
        {"account_id": "A-0102", "owner_id": "", "segment": "SMB", "reason": "no_clear_owner"},
        {"account_id": "A-0103", "owner_id": "", "segment": "SMB", "reason": "no_clear_owner"},
        {"account_id": "A-0104", "owner_id": "AE-1", "segment": "SMB", "reason": "duplicate_identity"},
        {"account_id": "A-0105", "owner_id": "AE-1", "segment": "SMB", "reason": "only_one_snapshot"},
        {"account_id": "A-0106", "owner_id": "AE-1", "segment": "SMB", "reason": "only_one_snapshot"},
    ]


def test_an_account_with_several_reasons_gets_one_row_naming_them_all(tmp_path, settings):
    b = Builder().account("A-0101", employees="abc", owner="", active=3, history={})
    result = _growth(b, tmp_path, settings)
    assert result.left_off == [
        {
            "account_id": "A-0101",
            "owner_id": "",
            "segment": "",
            "reason": "invalid_employee_count;no_clear_owner;only_one_snapshot",
        }
    ]


# --- size filter (2026-12-29): only accounts near the top of their segment (a placeholder share) -------------


@pytest.mark.parametrize(
    ("employees", "owner", "segment", "listed"),
    [
        ("249", "AE-1", "SMB", False),  # SMB minimum: half of 499, rounded up = 250
        ("250", "AE-1", "SMB", True),
        ("1249", "AE-4", "MM", False),  # MM minimum: half of 2,499 = 1,250
        ("1250", "AE-4", "MM", True),
        ("4999", "AE-8", "Enterprise", False),  # Enterprise minimum: half of 9,999 = 5,000
        ("5000", "AE-8", "Enterprise", True),
        ("10000", "AE-10", "Strategic", True),  # Strategic has no max, so no minimum
    ],
)
def test_just_under_and_exactly_at_each_minimum(tmp_path, settings, employees, owner, segment, listed):
    result = _growth(Builder().account("A-0101", employees=employees, owner=owner, history={90: 4}), tmp_path, settings)
    if listed:
        assert [(r["account_id"], r["segment"]) for r in result.listed] == [("A-0101", segment)]
        assert result.left_off == []
    else:
        assert result.listed == []
        assert result.left_off == [
            {"account_id": "A-0101", "owner_id": owner, "segment": segment, "reason": "below_segment_minimum_size"}
        ]


def test_the_minimum_follows_a_moved_cutoff(tmp_path, settings):
    def move(v2):
        _seg(v2, "SMB")["max"] = 999
        _seg(v2, "MM")["min"] = 1000

    b = Builder().account("A-0101", employees="400", history={90: 4})  # Acme's size
    assert [r["account_id"] for r in _growth(b, tmp_path / "a", settings).listed] == ["A-0101"]
    moved = _growth(b, tmp_path / "b", _config(move))  # SMB minimum is now 500
    assert moved.listed == [] and [r["reason"] for r in moved.left_off] == ["below_segment_minimum_size"]


def test_small_accounts_that_didnt_grow_are_counted_not_left_off(tmp_path, settings):
    b = Builder().account("A-0101", employees="60", history={90: 10}).account("A-0102", employees="", history={90: 12})
    result = _growth(b, tmp_path, settings)
    assert (result.listed, result.left_off, result.not_grown) == ([], [], ["A-0101", "A-0102"])


def test_the_size_minimum_is_applied_before_the_limit(tmp_path):
    s = _limit(1)
    b = (
        Builder()
        .account("A-0101", employees="100", history={90: 1})
        .account("A-0102", employees="300", history={90: 9})
    )
    result = _growth(b, tmp_path, s)  # A-0101 gained more but is under the minimum, so A-0102 takes the one place
    assert [r["account_id"] for r in result.listed] == ["A-0102"] and result.past_limit == []


def test_a_mismatched_account_is_measured_against_its_own_segment(tmp_path, settings):
    b = Builder().account("A-0101", employees="1200", owner="AE-1", history={90: 4})  # MM by size, AE-1 covers SMB
    result = _growth(b, tmp_path, settings)
    assert result.left_off == [
        {"account_id": "A-0101", "owner_id": "AE-1", "segment": "MM", "reason": "below_segment_minimum_size"}
    ]


def test_the_size_filter_changes_no_alert_routing_or_review(tmp_path, settings):
    def no_filter(v2):
        for g in v2["segments"]:
            g["growth_list"]["min_share_of_segment_max"] = None

    data = tmp_path / "data"
    assert main(["generate-v2-data", "--out", str(data), "--config", str(REPO_CONFIG)]) == 0
    raw = copy.deepcopy(RAW)
    no_filter(raw["v2"])
    other = tmp_path / "cfg" / "config.yaml"
    other.parent.mkdir()
    other.write_text(yaml.safe_dump(raw, sort_keys=False))
    requests = tmp_path / "req" / "requests.csv"
    requests.parent.mkdir()
    requests.write_text(
        "request_id,received_date,email,company_name,stated_need\n"
        "R1,2026-12-14,user0001@acme.example,,SCIM\nR2,2026-12-14,user0021@birch.example,,\n"
        "R3,2026-12-14,user0028@elm.example,,Audit logs\nR4,2026-12-14,new@nowhere.example,,\n"
    )
    outputs = {}
    for name, config in (("filter", REPO_CONFIG), ("none", other)):
        ev_out, in_out, gr_out = (tmp_path / name / k for k in ("ev", "in", "gr"))
        assert main(["evaluate-v2", "--data", str(data), "--out", str(ev_out), "--config", str(config)]) == 0
        args = ["route-inbound-v2", "--data", str(data), "--requests", str(requests), "--as-of", "2026-12-15"]
        assert main([*args, "--out", str(in_out), "--config", str(config)]) == 0
        assert main(["growth-list-v2", "--data", str(data), "--out", str(gr_out), "--config", str(config)]) == 0
        outputs[name] = {f"{d.name}/{f.name}": f.read_bytes() for d in (ev_out, in_out) for f in sorted(d.iterdir())}
        outputs[name + "_listed"] = len(_read(gr_out, "growth_list.csv"))
    assert outputs["filter"] == outputs["none"]  # every alert, routing, review, CRM and metrics file, byte for byte
    # Only the list changes: 1 listed with the filter, 5 without (Fir's missing count and Acme's adoption alert
    # leave them off either way).
    assert (outputs["filter_listed"], outputs["none_listed"]) == (1, 5)


# --- growth alone never makes an alert -----------------------------------------------------------------


def test_growth_alone_adds_no_alert(tmp_path, settings):
    """A big gain below the adoption threshold: listed, with no adoption alert, and the evaluator's alerts,
    review queue and mock CRM updates are identical with and without the snapshot history."""
    with_history = Builder().account("A-0101", active=40, history={90: 1})  # +39, but 40 < 80 (20% of 400)
    without = Builder().account("A-0101", active=40, history=None)
    a = ev.evaluate_v2(ev.load_v2_data(with_history.write(tmp_path / "a"), settings), settings)
    b = ev.evaluate_v2(ev.load_v2_data(without.write(tmp_path / "b"), settings), settings)
    assert a.alerts == [] and (a.alerts, a.review, a.crm, a.metrics) == (b.alerts, b.review, b.crm, b.metrics)
    row = _row(growth.growth_list(ev.load_v2_data(tmp_path / "a", settings), settings), "A-0101")
    assert (row["change"], row["adoption_alert"]) == ("39", "no")


def test_the_command_writes_only_the_two_lists(tmp_path, capsys):
    data = Builder().account("A-0101", active=10, history={90: 4}).write(tmp_path / "in")
    out = tmp_path / "out"
    assert main(["growth-list-v2", "--data", str(data), "--out", str(out), "--config", str(REPO_CONFIG)]) == 0
    assert sorted(p.name for p in out.iterdir()) == ["growth_list.csv", "left_off.csv"]  # no alerts file
    assert list(_read(out, "growth_list.csv")[0]) == GROWTH_COLUMNS
    with (out / "left_off.csv").open() as f:
        assert next(csv.reader(f)) == LEFT_OFF_COLUMNS
    printed = capsys.readouterr().out
    assert "1 listed" in printed and "0 didn't grow" in printed and "0 past the limit" in printed
    assert "0 left off" in printed and "no alert" in printed
    assert main(["growth-list-v2", "--data", str(data), "--out", str(out), "--config", str(REPO_CONFIG)]) == 2
    assert "already exists" in capsys.readouterr().err  # never replaced


# --- the snapshots file ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda b: b.snapshot("A-9999", 7, 1), "account_id 'A-9999' doesn't exist"),
        (lambda b: b.snapshot("A-0101", -1, 10), "after as-of"),
        (lambda b: b.snapshot("A-0101", 90, 5), "duplicate snapshot for A-0101 on 2026-09-16"),
        (lambda b: b.snapshot("A-0101", 30, "3.5"), "active_people must be a whole number"),
        (lambda b: b.snapshot("A-0101", 30, "-1"), "active_people must be a whole number"),
        (lambda b: b.snapshot("A-0101", 30, "abc"), "active_people must be a whole number"),
        (lambda b: b.rows["account_snapshots.csv"].append(["A-0101", "15/12/2026", 2]), "snapshot_date"),
    ],
)
def test_bad_snapshot_rows_stop_the_run(tmp_path, settings, change, message):
    b = Builder().account("A-0101", active=10, history={90: 4})
    change(b)
    with pytest.raises(ev.V2DataError, match=message):
        ev.load_v2_data(b.write(tmp_path / "in"), settings)


def test_an_as_of_snapshot_must_equal_the_evaluators_active_contacts(tmp_path, settings):
    b = Builder().account("A-0101", active=10, history={90: 4, 0: 11})
    with pytest.raises(ev.V2DataError, match="A-0101 on 2026-12-15: 11 active people, but 10 active contacts"):
        ev.load_v2_data(b.write(tmp_path / "in"), settings)


def test_a_header_only_snapshots_file_is_valid(tmp_path, settings):
    b = Builder().account("A-0101", active=10, history=None)
    result = _growth(b, tmp_path, settings)
    assert result.left_off[0]["reason"] == "only_one_snapshot"


# --- on the generated data, through the CLI --------------------------------------------------------------


@pytest.fixture(scope="module")
def fixture_run(tmp_path_factory):
    root = tmp_path_factory.mktemp("growth")
    data, out, ev_out = root / "data", root / "out", root / "evaluate"
    assert main(["generate-v2-data", "--out", str(data), "--config", str(REPO_CONFIG)]) == 0
    assert main(["growth-list-v2", "--data", str(data), "--out", str(out), "--config", str(REPO_CONFIG)]) == 0
    assert main(["evaluate-v2", "--data", str(data), "--out", str(ev_out), "--config", str(REPO_CONFIG)]) == 0
    return data, out, ev_out


def _listed(out: Path) -> dict[str, dict]:
    return {r["account_id"]: r for r in _read(out, "growth_list.csv")}


def test_generated_snapshots_are_weekly_for_90_days_and_end_on_the_evaluators_count(fixture_run):
    data, _, ev_out = fixture_run
    snaps: dict[str, list[tuple[str, int]]] = {}
    for r in _read(data, "account_snapshots.csv"):
        snaps.setdefault(r["account_id"], []).append((r["snapshot_date"], int(r["active_people"])))
    weekly = [_day(d) for d in [*range(90, 0, -7), 0]]  # 90, 83, ..., 6, then as-of (2026-12-30)
    assert len(weekly) == 14
    hazel = [_day(d) for d in range(42, -1, -7)]
    accounts = [a["account_id"] for a in _read(data, "accounts.csv")]
    assert sorted(snaps) == sorted(accounts)
    for aid, rows in snaps.items():
        assert [d for d, _ in rows] == (hazel if aid == "A-0007" else weekly), aid
    active = {m["account_id"]: int(m["active_contacts_window"]) for m in _read(ev_out, "account_metrics.csv")}
    assert {aid: rows[-1][1] for aid, rows in snaps.items()} == active


def test_hazel_is_a_42_day_old_mm_account_growing_on_ae5(fixture_run):
    data, out, ev_out = fixture_run
    hazel = next(a for a in _read(data, "accounts.csv") if a["account_id"] == "A-0007")
    assert (hazel["account_name"], hazel["employee_count"]) == ("Hazel Systems", "2000")
    sales = [a for a in _read(data, "owner_assignments.csv") if a["account_id"] == "A-0007"]
    assert [(a["owner_id"], a["role"], a["start_date"], a["end_date"]) for a in sales] == [
        ("AE-5", "sales", _day(42), "")  # AE-8 (Enterprise) until the cutoffs changed, 2026-12-29
    ]
    contacts = [c for c in _read(data, "contacts.csv") if c["account_id"] == "A-0007"]
    assert contacts and {c["signup_date"] for c in contacts} == {_day(42)}
    assert _listed(out)["A-0007"] == {
        "owner_id": "AE-5",
        "segment": "MM",
        "rank": "1",
        "account_id": "A-0007",
        "active_people_now": "6",
        "change": "4",
        "days_compared": "42",
        "share_of_employees": "0.0030",  # 6 of 2,000
        "adoption_alert": "no",
        "owner_segment_mismatch": "",
    }
    assert "A-0007" not in {a["account_id"] for a in _read(ev_out, "alerts.csv")}  # growth alone: no alert


def test_fixture_rows_on_the_generated_data(fixture_run):
    _, out, _ = fixture_run
    listed = _listed(out)
    # Size filter (2026-12-29): only Acme (400, SMB minimum 250) and Hazel (2,000, MM minimum 1,250) are big
    # enough; Acme has an adoption alert this run, so since 2026-12-30 it is left off and only Hazel is listed.
    assert sorted(listed) == ["A-0007"]
    below = "below_segment_minimum_size"
    assert _read(out, "left_off.csv") == [
        {"account_id": "A-0001", "owner_id": "AE-1", "segment": "SMB", "reason": "adoption_alert_sent"},  # +30
        {"account_id": "A-0002", "owner_id": "AE-2", "segment": "SMB", "reason": below},  # Birch, 60
        {"account_id": "A-0005", "owner_id": "AE-3", "segment": "SMB", "reason": "missing_employee_count"},  # Fir
        {"account_id": "A-0006", "owner_id": "AE-2", "segment": "", "reason": "invalid_employee_count"},  # Gorse
        {"account_id": "A-1001", "owner_id": "AE-3", "segment": "SMB", "reason": below},  # 18
        {"account_id": "A-1004", "owner_id": "AE-9", "segment": "Enterprise", "reason": below},  # 4,906 < 5,000
        {"account_id": "A-1007", "owner_id": "AE-3", "segment": "SMB", "reason": below},  # 116
    ]


def test_every_listed_account_grew_and_is_ranked_within_its_ae_and_segment(fixture_run):
    _, out, _ = fixture_run
    rows = _read(out, "growth_list.csv")
    assert all(int(r["change"]) > 0 for r in rows)
    lists: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        lists.setdefault((r["owner_id"], r["segment"]), []).append(r)
    for key, group in lists.items():
        assert [r["rank"] for r in group] == [str(i) for i in range(1, len(group) + 1)], key
        assert len(group) <= 10  # the repo config's placeholder limit
        order = [(-int(r["change"]), r["account_id"]) for r in group]
        assert order == sorted(order), key
        assert all(AE_SEGMENT[r["owner_id"]] == r["segment"] or r["owner_segment_mismatch"] for r in group)


# --- stated-need alerts leave an account off too (decided 2026-12-30) -------------------------------------
# growth-list-v2 --inbound <route-inbound-v2 output>: an account with a stated_need alert in that run's
# alerts.csv is left off as stated_need_alert_sent. A request that made no alert removes nothing.

ALERT_HEADER = "alert_type,account_id,owner_id,segment,stated_needs,received_date,request_ids,reason"
REQUEST_HEADER = (
    "request_id,received_date,email,company_name,requester_name,job_title,department,stated_need,other_text"
)


def _adoption(b: Builder, aid: str) -> Builder:
    """80 more daily users on a 400-employee account: an adoption alert (the as-of snapshot counts them)."""
    for i in range(80):
        cid = f"{aid}-d{i}"
        b.rows["contacts.csv"].append([cid, aid, f"d{i}@{aid.lower()}.example", "engineering", "", _day(400)])
        for d in range(10):
            b.rows["usage.csv"].append([cid, _day(d), 100])
    return b


def _inbound_run(tmp_path: Path, data: Path, rows: list[str]) -> Path:
    """A real route-inbound-v2 run on ``rows`` (form-format request lines), in its own folders."""
    (tmp_path / "req").mkdir()
    req = tmp_path / "req" / "requests.csv"
    req.write_text("\n".join([REQUEST_HEADER, *rows]) + "\n")
    out = tmp_path / "inbound"
    args = ["route-inbound-v2", "--data", str(data), "--requests", str(req), "--as-of", AS_OF.isoformat()]
    assert main([*args, "--out", str(out), "--config", str(REPO_CONFIG)]) == 0
    return out


def _growth_cli(tmp_path: Path, data: Path, inbound: Path | None, name="growth") -> tuple[int, Path]:
    out = tmp_path / name
    args = ["growth-list-v2", "--data", str(data), "--out", str(out), "--config", str(REPO_CONFIG)]
    return main([*args, *(["--inbound", str(inbound)] if inbound else [])]), out


def test_a_stated_need_alert_leaves_the_account_off_and_a_request_without_one_does_not(tmp_path):
    b = Builder().account("A-0101", active=10, history={90: 4})
    b.account("A-0102", active=10, history={90: 4}).account("A-0103", active=10, history={90: 4})
    data = b.write(tmp_path / "in")
    inbound = _inbound_run(
        tmp_path,
        data,
        [
            "R1,2026-12-14,a-0101-c0@a-0101.example,,,,,SCIM,",  # a stated-need alert
            "R2,2026-12-14,a-0102-c0@a-0102.example,,,,,Other,Pricing for 50 more seats",  # routed, no alert
            "R3,2026-12-14,a-0103-c0@a-0103.example,,,,,Other,My support ticket is still open",  # Support
        ],
    )
    assert [a["account_id"] for a in _read(inbound, "alerts.csv")] == ["A-0101"]
    code, out = _growth_cli(tmp_path, data, inbound)
    assert code == 0
    assert [r["account_id"] for r in _read(out, "growth_list.csv")] == ["A-0102", "A-0103"]
    assert _read(out, "left_off.csv") == [
        {"account_id": "A-0101", "owner_id": "AE-1", "segment": "SMB", "reason": "stated_need_alert_sent"}
    ]


def test_both_alerts_give_both_reasons(tmp_path):
    data = _adoption(Builder().account("A-0101", active=10, history={90: 4, 0: 90}), "A-0101").write(tmp_path / "in")
    inbound = _inbound_run(tmp_path, data, ["R1,2026-12-14,a-0101-c0@a-0101.example,,,,,MDM,"])
    code, out = _growth_cli(tmp_path, data, inbound)
    assert code == 0 and _read(out, "growth_list.csv") == []
    assert _read(out, "left_off.csv") == [
        {
            "account_id": "A-0101",
            "owner_id": "AE-1",
            "segment": "SMB",
            "reason": "adoption_alert_sent;stated_need_alert_sent",
        }
    ]


def test_without_inbound_or_with_no_alerts_the_output_is_unchanged(tmp_path):
    data_dir = tmp_path / "data"
    assert main(["generate-v2-data", "--demo", "--out", str(data_dir), "--config", str(REPO_CONFIG)]) == 0
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "alerts.csv").write_text(ALERT_HEADER + "\n")
    _, without = _growth_cli(tmp_path, data_dir, None, "without")
    _, empty = _growth_cli(tmp_path, data_dir, tmp_path / "empty", "with-empty-inbound")
    for name in ("growth_list.csv", "left_off.csv"):
        assert (without / name).read_bytes() == (empty / name).read_bytes(), name
    assert "A-0007" in {r["account_id"] for r in _read(without, "growth_list.csv")}  # Hazel, no inbound read


@pytest.mark.parametrize(
    ("alerts", "message"),
    [
        (None, "alerts.csv"),  # no file
        ("alert_type,account_id\nstated_need,A-0101\n", "columns"),
        (ALERT_HEADER + "\nstated_need,A-0101,AE-1\n", "fields"),
        (ALERT_HEADER + "\nstated_need,,AE-1,SMB,SCIM (2026-12-14),2026-12-14,R1,why\n", "account_id"),
        (ALERT_HEADER + "\nstated_need,A-9999,AE-1,SMB,SCIM (2026-12-14),2026-12-14,R1,why\n", "A-9999"),
        (ALERT_HEADER + "\nadoption,A-0101,AE-1,SMB,SCIM (2026-12-14),2026-12-14,R1,why\n", "adoption"),
    ],
)
def test_a_bad_inbound_folder_stops_and_writes_nothing(tmp_path, capsys, alerts, message):
    data = Builder().account("A-0101", active=10, history={90: 4}).write(tmp_path / "in")
    (tmp_path / "bad").mkdir()
    if alerts is not None:
        (tmp_path / "bad" / "alerts.csv").write_text(alerts)
    code, out = _growth_cli(tmp_path, data, tmp_path / "bad")
    assert code == 2 and not out.exists()
    err = capsys.readouterr().err
    assert "error:" in err and message in err and "nothing written" in err


def test_the_output_may_not_go_inside_the_inbound_folder(tmp_path):
    data = Builder().account("A-0101", active=10, history={90: 4}).write(tmp_path / "in")
    (tmp_path / "inb").mkdir()
    (tmp_path / "inb" / "alerts.csv").write_text(ALERT_HEADER + "\n")
    code, out = _growth_cli(tmp_path / "inb", data, tmp_path / "inb")
    assert code == 2 and not out.exists()
