"""v2 high-fit signals: real-time alerts for new sign-ups at high-fit accounts or by high-fit contacts (2026-12-31).

High-fit account = the top 20% of the segment's accounts by employee count (valid counts only, the number rounded up).
High-fit contact = a listed word in the title. Only sign-ups on the as-of day ("today") alert; there is no list. The
upper market alerts on contacts only. Every number is a placeholder in config.yaml. Expected values are written out by
hand.
"""

from __future__ import annotations

import copy
import csv
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml
from adoption_on import ADOPTION_CONFIG

from pql_scorer.cli import main
from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2 import generate as gen
from pql_scorer.v2 import high_fit as hf
from pql_scorer.v2.settings import load_v2_settings, parse_v2_settings

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
RAW = yaml.safe_load(REPO_CONFIG.read_text())
AS_OF = date(2026, 12, 15)


@pytest.fixture(scope="module")
def settings():
    s = load_v2_settings(REPO_CONFIG)
    assert s.as_of == AS_OF and s.rules_for("SMB").account_signups and not s.rules_for("Enterprise").account_signups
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
    unless a test says so. They signed up 400 days ago, so nobody alerts without ``signup``."""

    def __init__(self):
        self.rows = {name: [] for name in ev.INPUT_FILES}
        self.rows["owners.csv"] = [list(o) for o in gen.OWNERS]
        self.spaces = []  # workspaces.csv, written only when a test adds one

    def account(self, aid, employees="400", owner="AE-1", active=2, history=None, start=300):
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

    def signup(self, aid, days_ago=0, title="VP Operations", email="") -> Builder:
        """One more contact, who signed up ``days_ago`` and has never used the product."""
        n = len(self.rows["contacts.csv"])
        email = email or f"new{n}@{aid.lower()}.example"
        self.rows["contacts.csv"].append([f"{aid}-n{n}", aid, email, "operations", title, _day(days_ago)])
        return self

    def space(self, aid, name, *cids) -> Builder:
        self.spaces += [[cid, aid, f"W-{aid}-{name}", name] for cid in cids]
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
        if self.spaces:
            with (folder / "workspaces.csv").open("w", newline="") as f:
                csv.writer(f, lineterminator="\n").writerows([ev.WORKSPACE_COLUMNS, *self.spaces])
        return folder


def _run(b: Builder, tmp_path: Path, s, **more) -> hf.HighFitResult:
    folder = b.write(tmp_path / "in")
    return hf.high_fit_alerts(ev.load_v2_data(folder, s), s, **more)


def _ids(result) -> list[str]:
    return [r["account_id"] for r in result.alerts]


def _reasons(result) -> dict[str, str]:
    return {r["account_id"]: r["reason"] for r in result.not_alerted}


# --- the triggers: sign-ups today ------------------------------------------------------------------------------


@pytest.mark.parametrize(("days_ago", "alerts"), [(0, True), (1, False), (6, False)])
@pytest.mark.parametrize("trigger", ["high_fit_contact", "new_account_user"])
def test_only_a_signup_today_alerts(tmp_path, settings, trigger, days_ago, alerts):
    first = trigger == "new_account_user"
    b = Builder().account("A-0101", active=0 if first else 2)
    b.signup("A-0101", days_ago, "Analyst" if first else "VP Operations")
    result = _run(b, tmp_path, settings)
    assert [(r["account_id"], r["triggers"], r["signup_date"]) for r in result.alerts] == (
        [("A-0101", trigger, _day(0))] if alerts else []
    )
    assert result.not_alerted == [] and result.quiet == (0 if alerts else 1)


def test_the_alert_goes_to_the_accounts_ae_and_names_the_person(tmp_path, settings):
    b = Builder().account("A-0101").signup("A-0101", email="pat@a-0101.example")
    assert _run(b, tmp_path, settings).alerts == [
        {
            "account_id": "A-0101",
            "account_name": "Account A-0101",
            "alert": "high_fit_signal",
            "owner_id": "AE-1",
            "segment": "SMB",
            "employees": "400",
            "high_fit_account": "yes",
            "triggers": "high_fit_contact",
            "signup_date": "2026-12-15",
            "people": "pat@a-0101.example, VP Operations",
            "reason": "high-fit contact signed up today: pat@a-0101.example, VP Operations "
            "(high-fit account: top 20% of SMB by employees)",
            "owner_segment_mismatch": "",
        }
    ]


def test_one_more_ordinary_user_is_no_trigger(tmp_path, settings):
    b = Builder().account("A-0101").signup("A-0101", title="Analyst")
    b.space("A-0101", "Main", "A-0101-c0", "A-0101-c1", "A-0101-n2")  # joined a workspace that was already there
    result = _run(b, tmp_path, settings)
    assert result.alerts == result.not_alerted == [] and result.quiet == 1


def test_a_new_workspace_today_alerts_at_a_high_fit_account(tmp_path, settings):
    b = Builder().account("A-0101").signup("A-0101", title="Analyst", email="pat@a-0101.example")
    b.space("A-0101", "Main", "A-0101-c0", "A-0101-c1").space("A-0101", "Field", "A-0101-n2")
    (row,) = _run(b, tmp_path, settings).alerts
    assert (row["triggers"], row["people"]) == ("new_workspace", "pat@a-0101.example, Analyst")
    assert row["reason"].startswith("new workspace Field started today by pat@a-0101.example, Analyst")


def test_several_signups_today_make_one_alert_naming_each(tmp_path, settings):
    b = Builder().account("A-0101", active=0).signup("A-0101", title="Analyst", email="a@a-0101.example")
    b.signup("A-0101", title="Head of IT", email="b@a-0101.example").signup("A-0101", title="CFO, VP Finance")
    (row,) = _run(b, tmp_path, settings).alerts
    assert row["triggers"] == "high_fit_contact;new_account_user"
    assert row["people"].count("@") == 3


def test_a_high_fit_contact_alerts_at_an_ordinary_account_and_an_ordinary_user_does_not(tmp_path, settings):
    b = Builder().account("A-0101", employees="400")  # the one high-fit account of two
    b.account("A-0102", employees="100").signup("A-0102")
    (row,) = _run(b, tmp_path / "vp", settings).alerts
    assert (row["account_id"], row["high_fit_account"]) == ("A-0102", "no")
    assert "(not a high-fit account)" in row["reason"]
    b = Builder().account("A-0101", employees="400")
    b.account("A-0102", employees="100", active=0).signup("A-0102", title="Analyst")
    result = _run(b, tmp_path / "analyst", settings)
    assert result.alerts == result.not_alerted == []


def test_the_upper_market_alerts_on_contacts_only(tmp_path, settings):
    b = Builder().account("A-0301", "3000", "AE-8", active=0).signup("A-0301", title="Analyst")
    b.account("A-0401", "12000", "AE-11", active=0).signup("A-0401", title="Chief Data Officer")
    result = _run(b, tmp_path / "a", settings)
    assert _reasons(result) == {"A-0301": "upper_market_contacts_only"}
    assert [(r["account_id"], r["triggers"]) for r in result.alerts] == [("A-0401", "high_fit_contact")]
    on = _config(lambda v2: _seg(v2, "Enterprise")["high_fit"].update(account_signups=True))
    assert _ids(_run(b, tmp_path / "b", on)) == ["A-0301", "A-0401"]


@pytest.mark.parametrize(
    ("title", "yes"),
    [
        ("Chief of Staff", True),
        ("VP of Engineering", True),
        ("vp, sales", True),
        ("Head of Data", True),
        ("Managing Director", True),
        ("IT", True),
        ("IT/Operations", True),
        ("Procurement Lead", True),
        ("Information Security Analyst", True),
        ("Audit Manager", False),  # "it" is inside the word
        ("Digital Editor", False),
        ("Overhead Planner", False),
        ("Directory Admin", False),
        ("Program Coordinator", False),  # "coo" is inside the word
        ("Vice Principal", False),  # only half of "vice president"
        ("Vice President", True),  # this and the rest: added 2026-12-31, the user's decision
        ("Senior Vice President, Sales", True),
        ("SVP Sales", True),
        ("EVP", True),
        ("CEO", True),
        ("CFO", True),
        ("CIO", True),
        ("CISO", True),
        ("COO", True),
        ("CRO", True),
        ("Co-founder & CTO", True),
        ("", False),
    ],
)
def test_titles_match_whole_words_ignoring_case(settings, title, yes):
    assert hf.is_high_fit_contact(title, settings) is yes


# --- a high-fit account: the top 20% of the segment by employee count --------------------------------------------


def _new_everywhere(sizes: list[str], owner="AE-1") -> Builder:
    """A-0100, A-0101, ... with these employee counts, each with its first user, an analyst, today."""
    b = Builder()
    for i, employees in enumerate(sizes):
        b.account(f"A-01{i:02d}", employees=employees, owner=owner, active=0).signup(f"A-01{i:02d}", title="Analyst")
    return b


@pytest.mark.parametrize(("accounts", "places"), [(1, 1), (4, 1), (5, 1), (6, 2), (10, 2), (11, 3)])
def test_the_number_of_high_fit_accounts_is_rounded_up(tmp_path, settings, accounts, places):
    result = _run(_new_everywhere([str(400 - i) for i in range(accounts)]), tmp_path, settings)
    assert _ids(result) == [f"A-01{i:02d}" for i in range(places)] and result.quiet == accounts - places


def test_only_valid_counts_are_ranked(tmp_path, settings):
    result = _run(_new_everywhere(["400", "399", "398", "397", "396", "", "-20"]), tmp_path, settings)
    assert _ids(result) == ["A-0100"]  # 5 ranked, so 1 place; counting the other two would have made it 2


def test_a_high_fit_contact_without_a_valid_count(tmp_path, settings):
    b = Builder().account("A-0101", employees="").signup("A-0101").account("A-0102", employees="-20").signup("A-0102")
    result = _run(b, tmp_path, settings)
    assert _ids(result) == ["A-0101"]  # a missing count takes the default segment's rules
    assert _reasons(result) == {"A-0102": "invalid_employee_count"}


def test_an_account_the_size_of_the_last_one_in_is_in_too(tmp_path, settings):
    sizes = ["400", "300", "300", "300", "200", "100"]  # 6 accounts, so 2 places: 400 and a 300
    assert _ids(_run(_new_everywhere(sizes), tmp_path, settings)) == ["A-0100", "A-0101", "A-0102", "A-0103"]


def test_a_moved_cutoff_and_a_different_share_come_from_config(tmp_path):
    b = _new_everywhere(["400", "300"])

    def move(v2):
        _seg(v2, "SMB")["max"], _seg(v2, "MM")["min"] = 349, 350

    moved = _run(b, tmp_path / "a", _config(move))  # each is now the largest of its own segment
    assert [(r["account_id"], r["segment"]) for r in moved.alerts] == [("A-0100", "MM"), ("A-0101", "SMB")]
    assert moved.alerts[0]["owner_segment_mismatch"] == "AE-1 covers SMB"
    all_in = _config(lambda v2: _seg(v2, "SMB")["high_fit"].update(account_share=1.0))
    assert _ids(_run(b, tmp_path / "b", all_in)) == ["A-0100", "A-0101"]


# --- no alert, and why --------------------------------------------------------------------------------------------


def test_every_reason_not_to_alert(tmp_path, settings):
    b = Builder()
    for i in range(8):
        b.account(f"A-010{i}", owner="" if i == 1 else "AE-1").signup(f"A-010{i}")
    b.assign("A-0102", "AE-2", 100)  # two current owners
    b.rows["contacts.csv"][-1][2] = "A-0107-c0@a-0107.example"  # A-0107's new contact shares an address
    folder = b.write(tmp_path / "in")
    with (folder / ev.OPPORTUNITIES_FILE).open("w", newline="") as f:
        rows = [["A-0103", "Open", "2027-02-01", ""], ["A-0104", "Closed Won", _day(90), ""]]
        rows += [["A-0105", "Closed Lost", _day(30), "Budget"], ["A-0106", "Closed Lost", _day(31), "Budget"]]
        csv.writer(f, lineterminator="\n").writerows([ev.OPPORTUNITY_COLUMNS, *rows])
    result = hf.high_fit_alerts(ev.load_v2_data(folder, settings), settings)
    assert _ids(result) == ["A-0100", "A-0106"]  # a loss 31 days ago is past the pause
    assert _reasons(result) == {
        "A-0101": "no_clear_owner",
        "A-0102": "no_clear_owner",
        "A-0103": "open_opportunity",
        "A-0104": "enterprise_customer",
        "A-0105": "closed_lost_recently",
        "A-0107": "duplicate_identity",
    }


def test_a_high_intent_alert_in_the_same_run_comes_first(tmp_path, settings):
    folder = Builder().account("A-0101", active=3).signup("A-0101").write(tmp_path / "in")
    files = {
        "workspaces.csv": ["contact_id,account_id,workspace_id,workspace_name", "A-0101-c0,A-0101,W-1,Main"],
        "workspace_admins.csv": ["workspace_id,contact_id", "W-1,A-0101-c0"],
        "click_events.csv": ["contact_id,date,feature", f"A-0101-c0,{_day(3)},SCIM"],
    }
    for name, lines in files.items():
        (folder / name).write_text("\n".join(lines) + "\n")
    data = ev.load_v2_data(folder, settings)
    assert _reasons(hf.high_fit_alerts(data, settings, requests={})) == {"A-0101": "high_intent_alert_sent"}
    # somebody asked after the click: no high-intent alert, so the sign-up alerts
    assert _ids(hf.high_fit_alerts(data, settings, requests={"A-0101": [AS_OF]})) == ["A-0101"]
    without = hf.high_fit_alerts(data, settings)  # no requests: the click signal can't run, and the result says so
    assert _ids(without) == ["A-0101"] and "admin_clicks" in without.not_run


def test_with_adoption_on_an_adoption_alert_comes_first(tmp_path, settings):
    b = Builder().account("A-0101").signup("A-0101")
    _adoption(b, "A-0101")
    assert _reasons(_run(b, tmp_path / "on", load_v2_settings(ADOPTION_CONFIG))) == {"A-0101": "adoption_alert_sent"}
    assert _ids(_run(b, tmp_path / "off", settings)) == ["A-0101"]


# --- the command ----------------------------------------------------------------------------------------------------


def test_the_command_writes_only_the_two_files_and_never_replaces_them(tmp_path, capsys):
    data = Builder().account("A-0101").signup("A-0101").write(tmp_path / "in")
    out = tmp_path / "out"
    args = ["high-fit-alerts-v2", "--data", str(data), "--out", str(out), "--config", str(REPO_CONFIG)]
    assert main(args) == 0
    assert sorted(p.name for p in out.iterdir()) == ["high_fit_alerts.csv", "not_alerted.csv"]
    printed = capsys.readouterr().out
    assert "1 alert(s)" in printed and "0 sign-up(s) with no alert" in printed and "nothing is sent" in printed
    assert main(args) == 2
    assert "already exists" in capsys.readouterr().err


def test_a_new_signup_adds_no_high_intent_alert_or_review_row(tmp_path, settings):
    result = ev.evaluate_v2(
        ev.load_v2_data(Builder().account("A-0101").signup("A-0101").write(tmp_path), settings), settings, {}
    )
    assert result.alerts == result.review == []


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


# --- on the generated data, through the CLI --------------------------------------------------------------


@pytest.fixture(scope="module")
def fixture_run(tmp_path_factory):
    root = tmp_path_factory.mktemp("high-fit")
    data, out, ev_out = root / "data", root / "out", root / "evaluate"
    assert main(["generate-v2-data", "--out", str(data), "--config", str(REPO_CONFIG)]) == 0
    assert main(["high-fit-alerts-v2", "--data", str(data), "--out", str(out), "--config", str(REPO_CONFIG)]) == 0
    assert main(["evaluate-v2", "--data", str(data), "--out", str(ev_out), "--config", str(REPO_CONFIG)]) == 0
    return data, out, ev_out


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


def test_the_base_data_has_no_signup_today(fixture_run):
    _, out, _ = fixture_run
    assert _read(out, "high_fit_alerts.csv") == _read(out, "not_alerted.csv") == []


# --- a stated-need alert comes first too (decided 2026-12-30) ---------------------------------------------
# high-fit-alerts-v2 --inbound <route-inbound-v2 output>: an account with a stated_need alert in that run's
# alerts.csv gets no second alert (stated_need_alert_sent). A request that made no alert changes nothing.

ALERT_HEADER = "alert_type,account_id,owner_id,segment,stated_needs,received_date,request_ids,reason"
REQUEST_HEADER = (
    "request_id,received_date,email,company_name,requester_name,job_title,department,stated_need,other_text"
)


def _inbound_run(tmp_path: Path, data: Path, rows: list[str]) -> Path:
    """A real route-inbound-v2 run on ``rows`` (form-format request lines), in its own folders."""
    (tmp_path / "req").mkdir()
    req = tmp_path / "req" / "requests.csv"
    req.write_text("\n".join([REQUEST_HEADER, *rows]) + "\n")
    out = tmp_path / "inbound"
    args = ["route-inbound-v2", "--data", str(data), "--requests", str(req), "--as-of", AS_OF.isoformat()]
    assert main([*args, "--out", str(out), "--config", str(REPO_CONFIG)]) == 0
    return out


def _cli(tmp_path: Path, data: Path, inbound: Path | None, name="high-fit") -> tuple[int, Path]:
    out = tmp_path / name
    args = ["high-fit-alerts-v2", "--data", str(data), "--out", str(out), "--config", str(REPO_CONFIG)]
    return main([*args, *(["--inbound", str(inbound)] if inbound else [])]), out


def _adoption(b: Builder, aid: str) -> Builder:
    """80 daily users on a 400-employee account: an adoption alert when that alert is on."""
    for i in range(80):
        cid = f"{aid}-d{i}"
        b.rows["contacts.csv"].append([cid, aid, f"d{i}@{aid.lower()}.example", "engineering", "", _day(400)])
        for d in range(10):
            b.rows["usage.csv"].append([cid, _day(d), 100])
    return b


def test_a_stated_need_alert_comes_first_and_a_request_without_one_changes_nothing(tmp_path):
    b = Builder()
    for aid in ("A-0101", "A-0102", "A-0103"):
        b.account(aid).signup(aid)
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
    code, out = _cli(tmp_path, data, inbound)
    assert code == 0
    assert [r["account_id"] for r in _read(out, "high_fit_alerts.csv")] == ["A-0102", "A-0103"]
    left = [(r["account_id"], r["reason"]) for r in _read(out, "not_alerted.csv")]
    assert left == [("A-0101", "stated_need_alert_sent")]


def test_a_customer_request_alert_is_accepted_and_changes_nothing(tmp_path):
    """A CSM's alert (2027-01-01) isn't a stated-need one: the same outputs as with no --inbound."""
    data = Builder().account("A-0101").signup("A-0101").write(tmp_path / "in")
    (tmp_path / "inb").mkdir()
    row = "customer_request,A-0101,CSM-1,SMB,SCIM (2026-12-14),2026-12-14,R1,why"
    (tmp_path / "inb" / "alerts.csv").write_text(f"{ALERT_HEADER}\n{row}\n")
    _, without = _cli(tmp_path, data, None, "without")
    code, out = _cli(tmp_path, data, tmp_path / "inb")
    assert code == 0 and len(_read(out, "high_fit_alerts.csv")) == 1
    for name in ("high_fit_alerts.csv", "not_alerted.csv"):
        assert (without / name).read_bytes() == (out / name).read_bytes(), name


def test_without_inbound_or_with_no_alerts_the_output_is_unchanged(tmp_path):
    data = Builder().account("A-0101").signup("A-0101").write(tmp_path / "in")
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "alerts.csv").write_text(ALERT_HEADER + "\n")
    _, without = _cli(tmp_path, data, None, "without")
    _, empty = _cli(tmp_path, data, tmp_path / "empty", "with-empty-inbound")
    for name in ("high_fit_alerts.csv", "not_alerted.csv"):
        assert (without / name).read_bytes() == (empty / name).read_bytes(), name
    assert len(_read(without, "high_fit_alerts.csv")) == 1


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
    code, out = _cli(tmp_path, data, tmp_path / "bad")
    assert code == 2 and not out.exists()
    err = capsys.readouterr().err
    assert "error:" in err and message in err and "nothing written" in err


def test_the_output_may_not_go_inside_the_inbound_folder(tmp_path):
    data = Builder().account("A-0101", active=10, history={90: 4}).write(tmp_path / "in")
    (tmp_path / "inb").mkdir()
    (tmp_path / "inb" / "alerts.csv").write_text(ALERT_HEADER + "\n")
    code, out = _cli(tmp_path / "inb", data, tmp_path / "inb")
    assert code == 2 and not out.exists()
