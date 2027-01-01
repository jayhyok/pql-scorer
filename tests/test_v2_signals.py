"""High-intent signals from existing workspaces and users (2026-12-31). Every value is a placeholder in config.yaml.

* ``admin_clicks``: a workspace admin clicked an Enterprise feature in the last 14 days, and nobody from the account
  sent a Talk to Sales request since that click (dates only: the same day counts as since).
* ``workspaces``: 2 or more workspaces with 3 or more people active in the 14-day window each. Requests don't matter.
* ``adoption_spread``: 3 or more people signed up outside the first workspace in the last 14 days.
* ``champion_move``: a heavy user or admin of another account signed up here with a new work email in the last 14 days.
* ``usage_dip``: a workspace of 5 or more people dictated 30% or more fewer words than the week before.

One alert per account, to its AE, unless something holds it. Expected values are written out by hand.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml
from adoption_on import ADOPTION_CONFIG, REPO_CONFIG
from test_v2_context import LIVE, _live, _write_csv
from test_v2_evaluate import Builder, _day, _read

from pql_scorer.cli import main
from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2.settings import load_v2_settings, parse_v2_settings

SETTINGS = load_v2_settings(REPO_CONFIG)
RAW = yaml.safe_load(REPO_CONFIG.read_text())
AID = "A-0001"
CONTACT = "A-0001-engineering-0"  # the first contact the builder adds, who is Main's admin
EMAIL = "a-0001-engineering-0@a-0001.example"
WINDOW = f"{_day(13)} to {_day(0)}"


class Signals:
    """One account (400 employees, SMB, AE-1) with workspaces, admins and clicks."""

    def __init__(self, employees="400", owner="AE-1"):
        self.b = Builder().account(employees=employees, owner=owner)
        self.spaces, self.admins, self.clicks, self.opps = [], [], [], []
        self.n = 0

    def space(self, name: str, people: int, days=(1, 8)) -> Signals:
        """A workspace with ``people`` contacts, each active on ``days``; the first one is its admin."""
        first = self.n
        self.b.contacts(people, days=days, prefix=f"{AID}-engineering-{first or ''}") if first else self.b.contacts(
            people, days=days
        )
        cids = [r[0] for r in self.b.rows["contacts.csv"]][first:]
        self.n += people
        wid = f"W-{name}"
        self.spaces += [[cid, AID, wid, name] for cid in cids]
        self.admins.append([wid, cids[0]])
        return self

    def click(self, days_ago: int, feature="SCIM", who=CONTACT) -> Signals:
        self.clicks.append([who, _day(days_ago), feature])
        return self

    def write(self, folder: Path, skip=()) -> Path:
        self.b.write(folder)
        files = {
            "workspaces.csv": (ev.WORKSPACE_COLUMNS, self.spaces),
            "workspace_admins.csv": (ev.ADMIN_COLUMNS, self.admins),
            "click_events.csv": (["contact_id", "date", "feature"], self.clicks),
        }
        for name, (columns, rows) in files.items():
            if name not in skip:
                _write_csv(folder / name, columns, rows)
        if self.opps:
            _write_csv(folder / ev.OPPORTUNITIES_FILE, ev.OPPORTUNITY_COLUMNS, self.opps)
        return folder


def _run(tmp_path: Path, x: Signals, requests=(), config=REPO_CONFIG, skip=()) -> tuple[list[dict], list[dict], Path]:
    """(alerts, review rows, output folder) from the real command. ``requests``: live-form rows, or None for no file."""
    folder = x.write(tmp_path / "data", skip)
    args = ["evaluate-v2", "--data", str(folder), "--out", str(tmp_path / "out"), "--config", str(config)]
    if requests is not None:
        args += ["--requests", str(_write_csv(tmp_path / "req" / "requests.csv", LIVE, list(requests)))]
    assert main(args) == 0
    out = tmp_path / "out"
    return _read(out, "alerts.csv"), _read(out, "review_queue.csv"), out


def _request(email: str, days_ago: int, **more) -> list[str]:
    row = _live("R1", email, **more)
    row[1] = _day(days_ago)
    return row


# --- admin clicks -------------------------------------------------------------------------------------------


def test_an_admin_click_makes_one_alert_with_its_evidence_and_date(tmp_path):
    alerts, review, out = _run(tmp_path, Signals().space("Main", 5).click(3))
    assert alerts == [
        {
            "account_id": AID,
            "account_name": "Account A-0001",
            "alert": "meaningful_signal",
            "owner_id": "AE-1",
            "segment": "SMB",
            "reason": f"admin_clicks: admin {EMAIL} clicked SCIM on {_day(3)}; no Talk to Sales request since",
            "as_of": "2026-12-15",
        }
    ]
    assert review == []
    crm = _read(out, "mock_crm_updates.csv")[0]
    assert (crm["last_signal"], crm["last_signal_date"]) == ("meaningful signal: admin_clicks", _day(3))


@pytest.mark.parametrize(("days_ago", "alerts"), [(0, 1), (13, 1), (14, 0), (40, 0)])
def test_the_click_window_is_14_days_inclusive(tmp_path, days_ago, alerts):
    assert len(_run(tmp_path, Signals().space("Main", 5).click(days_ago))[0]) == alerts


@pytest.mark.parametrize("feature", ["SCIM", "Audit logs", "MDM", "Usage by person", "scim"])
def test_every_enterprise_feature_counts(tmp_path, feature):
    alerts, _, _ = _run(tmp_path, Signals().space("Main", 5).click(3, feature))
    assert len(alerts) == 1 and feature.casefold() in alerts[0]["reason"].casefold()


def test_another_feature_or_a_click_by_a_member_is_no_signal(tmp_path):
    x = Signals().space("Main", 5).click(3, "Custom dictionary").click(3, "SCIM", who="A-0001-engineering-1")
    assert _run(tmp_path, x)[0] == []


@pytest.mark.parametrize(
    ("clicked", "asked", "alerts"),
    [
        (3, 4, 1),  # the request came before the click: nobody has asked since
        (3, 3, 0),  # the same day: there are no times, so it counts as since
        (3, 2, 0),
        (3, 0, 0),
    ],
)
def test_a_request_on_or_after_the_click_stops_it(tmp_path, clicked, asked, alerts):
    x = Signals().space("Main", 5).click(clicked)
    assert len(_run(tmp_path, x, [_request(EMAIL, asked)])[0]) == alerts


def test_only_the_clicks_after_the_latest_request_are_named(tmp_path):
    x = Signals().space("Main", 5).click(9, "MDM").click(5, "Audit logs").click(2, "SCIM")
    alerts, _, out = _run(tmp_path, x, [_request(EMAIL, 5)])
    assert (
        alerts[0]["reason"] == f"admin_clicks: admin {EMAIL} clicked SCIM on {_day(2)}; no Talk to Sales request since"
    )
    assert [(r["first_date"], r["last_date"]) for r in _read(out, "signals.csv")] == [(_day(2), _day(2))]


@pytest.mark.parametrize(
    ("email", "more", "alerts"),
    [
        ("a-0001-engineering-3@a-0001.example", {}, 0),  # a colleague
        ("new.person@a-0001.example", {}, 0),  # no contact, but only this account claims the domain
        (EMAIL, {"need": "Other", "other": "Our support ticket is still open"}, 0),  # any request, whatever it asks
        ("someone@gmail.com", {}, 1),  # the inbound matcher can't place a personal address
        ("pat@elsewhere.example", {}, 1),  # another company
    ],
)
def test_requests_are_matched_as_the_inbound_matcher_does(tmp_path, email, more, alerts):
    assert len(_run(tmp_path, Signals().space("Main", 5).click(3), [_request(email, 1, **more)])[0]) == alerts


# --- workspaces ---------------------------------------------------------------------------------------------


def test_two_active_workspaces_make_one_alert_and_a_request_doesnt_stop_it(tmp_path):
    want = f"workspaces: 2 workspaces with 3+ people active {WINDOW}: Main (5 people), Sales (3 people)"
    for name, requests in (("none", []), ("asked", [_request(EMAIL, 0)])):
        alerts, _, _ = _run(tmp_path / name, Signals().space("Main", 5).space("Sales", 3), requests)
        assert [a["reason"] for a in alerts] == [want], name


@pytest.mark.parametrize(
    ("people", "days", "alerts"),
    [
        (3, (1, 8), 1),
        (2, (1, 8), 0),  # one person short
        (3, (13,), 1),  # the first day of the window, once each
        (3, (14,), 0),  # active the day before the window only
        (3, (), 0),  # in the workspace, never active
    ],
)
def test_a_workspace_needs_three_people_active_in_the_window(tmp_path, people, days, alerts):
    x = Signals().space("Main", 5).space("Sales", people, days)
    assert len(_run(tmp_path, x)[0]) == alerts


def test_one_workspace_is_no_signal_however_big(tmp_path):
    assert _run(tmp_path, Signals().space("Main", 40))[0] == []


def test_both_signals_are_one_alert(tmp_path):
    alerts, _, out = _run(tmp_path, Signals().space("Main", 5).space("Sales", 3).click(3))
    assert len(alerts) == 1
    assert alerts[0]["reason"].startswith("admin_clicks: ") and "; workspaces: 2 workspaces" in alerts[0]["reason"]
    rows = [(r["signal"], r["first_date"], r["last_date"], r["alert"]) for r in _read(out, "signals.csv")]
    assert rows == [("admin_clicks", _day(3), _day(3), "sent"), ("workspaces", _day(13), _day(0), "sent")]


def test_the_same_click_alerts_again_in_a_second_run(tmp_path):
    """The limit the demo states: no history is kept between runs."""
    x = Signals().space("Main", 5).click(3)
    first, second = _run(tmp_path / "a", x)[0], _run(tmp_path / "b", x)[0]
    assert len(first) == 1 and first == second


# --- held ---------------------------------------------------------------------------------------------------


def _held(review: list[dict], code="signal_alert_held") -> str:
    return next(r["detail"] for r in review if r["reason_code"] == code)


@pytest.mark.parametrize(
    ("opps", "why"),
    [
        ([[AID, "Open", "2027-02-01", ""]], "open opportunity"),
        ([[AID, "Closed Won", _day(100), ""]], "Enterprise customer"),
        ([[AID, "Closed Lost", _day(30), "Budget"]], f"closed lost recently: {_day(30)}, Budget"),
    ],
)
@pytest.mark.parametrize("signal", ["admin_clicks", "workspaces"])
def test_an_opportunity_or_the_pause_holds_each_signal(tmp_path, signal, opps, why):
    x = Signals().space("Main", 5)
    x = x.click(3) if signal == "admin_clicks" else x.space("Sales", 3)
    x.opps = opps
    alerts, review, out = _run(tmp_path, x)
    assert alerts == []
    assert _held(review).startswith(f"high-intent alert held, not routed ({why}): {signal}: ")
    assert [(r["signal"], r["alert"], r["held_because"]) for r in _read(out, "signals.csv")] == [(signal, "held", why)]


def test_a_loss_past_the_pause_holds_nothing(tmp_path):
    x = Signals().space("Main", 5).click(3)
    x.opps = [[AID, "Closed Lost", _day(31), "Budget"]]
    assert len(_run(tmp_path, x)[0]) == 1


@pytest.mark.parametrize(
    ("employees", "owner", "why"),
    [("400", "", "sales_owner_missing"), ("400", "two", "sales_owner_conflict"), ("-20", "AE-1", "size_invalid")],
)
def test_no_clear_owner_or_an_invalid_size_holds_it(tmp_path, employees, owner, why):
    x = Signals(employees, "" if owner == "two" else owner).space("Main", 5).click(3)
    if owner == "two":
        x.b.assign(AID, "AE-1", 300).assign(AID, "AE-2", 100)
    alerts, review, _ = _run(tmp_path, x)
    assert alerts == [] and f"({why})" in _held(review)


def test_a_missing_size_uses_the_default_segment_and_alerts(tmp_path):
    alerts, review, _ = _run(tmp_path, Signals("").space("Main", 5).click(3))
    assert [(a["segment"], a["owner_id"]) for a in alerts] == [("SMB", "AE-1")] and review == []


def test_a_duplicate_identity_holds_it_and_quotes_no_counts(tmp_path):
    x = Signals().space("Main", 5).space("Sales", 3)
    x.b.rows["contacts.csv"][1][2] = EMAIL.upper()  # two contact IDs, one address once normalized
    alerts, review, out = _run(tmp_path, x)
    detail = _held(review, "possible_signal_held")
    assert alerts == [] and "duplicate_contact_identity" in detail
    assert "people)" not in detail and {r["evidence"] for r in _read(out, "signals.csv")} == {"untrusted"}


# --- adoption_spread, champion_move and usage_dip (2026-12-31) ---------------------------------------------------


def _found(folder: Path, s=SETTINGS) -> dict[str, dict]:
    return {f["signal"]: f for f in ev.evaluate_v2(ev.load_v2_data(folder, s), s, {}).signals}


def _joined(x: Signals, *days_ago: int) -> Signals:
    """The last contacts signed up this many days ago (their usage starts then or later)."""
    rows = x.b.rows["contacts.csv"][-len(days_ago) :]
    for row, days in zip(rows, days_ago, strict=True):
        row[5] = _day(days)
    first = {row[0]: row[5] for row in rows}
    x.b.rows["usage.csv"] = [u for u in x.b.rows["usage.csv"] if u[1] >= first.get(u[0], "")]
    return x


@pytest.mark.parametrize(
    ("days_ago", "found"),
    [((0, 5, 13), True), ((0, 5, 14), False), ((0, 5), False), ((1, 2, 3, 4), True)],
)
def test_adoption_spreads_when_3_people_join_outside_the_first_workspace_in_14_days(tmp_path, days_ago, found):
    x = _joined(Signals().space("Main", 5).space("Art", len(days_ago), days=(0,)), *days_ago)
    got = _found(x.write(tmp_path / "data"))
    assert ("adoption_spread" in got) is found
    if found:
        assert got["adoption_spread"]["evidence"].startswith(
            f"{len(days_ago)} people signed up outside Main, its first workspace: "
        )
        assert got["adoption_spread"]["first_date"] == _day(max(days_ago))


def test_new_people_in_the_first_workspace_are_not_spreading(tmp_path):
    x = _joined(Signals().space("Main", 8), 1, 2, 3)
    x.space("Art", 1).b.rows["contacts.csv"][-1][5] = _day(300)  # later than Main's first
    assert "adoption_spread" not in _found(x.write(tmp_path / "data"))


def _moved(tmp_path: Path, days: range, joined: int = 3, admin: bool = False) -> dict[str, dict]:
    """A-0002's person, active on ``days``, signed up at A-0001 with a new work email ``joined`` days ago."""
    x = Signals().space("Main", 2)
    x.b.account("A-0002", employees="300", owner="AE-2").contacts(1, days=days, aid="A-0002")
    old = x.b.rows["contacts.csv"][-1][0]
    if admin:
        x.spaces.append([old, "A-0002", "W-Old", "Old"])
        x.admins.append(["W-Old", old])
    x.b.rows["contacts.csv"].append(["C-NEW", AID, "sam@a-0001.example", "engineering", "", _day(joined)])
    folder = x.write(tmp_path / "data")
    _write_csv(folder / "person_moves.csv", ["old_contact_id", "new_contact_id"], [[old, "C-NEW"]])
    return _found(folder)


@pytest.mark.parametrize(
    ("days", "joined", "admin", "was"),
    [
        (range(10), 3, False, "heavy user, active on 10 dates"),
        (range(9), 3, False, None),  # 9 dates: not a heavy user
        (range(2), 3, True, "workspace admin"),
        (range(10), 13, True, "heavy user, active on 10 dates and workspace admin"),
        (range(10), 14, False, None),  # outside the window
    ],
)
def test_a_heavy_user_or_admin_who_moves_company_is_a_signal_there(tmp_path, days, joined, admin, was):
    found = _moved(tmp_path, days, joined, admin)
    if was is None:
        assert "champion_move" not in found
    else:
        assert found["champion_move"]["account_id"] == AID
        assert found["champion_move"]["evidence"] == (
            f"sam@a-0001.example signed up on {_day(joined)}, moved from Account A-0002 ({was})"
        )


@pytest.mark.parametrize(
    ("people", "last", "found"),
    [(5, 70, True), (5, 71, False), (4, 0, False), (6, 0, True), (5, 130, False)],
)
def test_a_dip_is_30_percent_or_more_in_a_workspace_of_5_or_more(tmp_path, people, last, found):
    x = Signals().space("Main", people)
    for row in x.b.rows["usage.csv"]:  # 100 words each the week before (day 8), ``last`` each this week (day 1)
        row[2] = last if row[1] == _day(1) else 100
    got = _found(x.write(tmp_path / "data"))
    assert ("usage_dip" in got) is found
    if found:
        evidence = got["usage_dip"]["evidence"]
        assert evidence.startswith(f"Main words down {100 - last}% from {people * 100:,} to {people * last:,} in the ")
        assert evidence.count("@") == 3  # the three largest drops, by person


def test_the_new_signals_thresholds_come_from_the_segment(tmp_path):
    raw = copy.deepcopy(RAW)
    smb = next(g for g in raw["v2"]["segments"] if g["label"] == "SMB")["meaningful_signal"]
    smb["adoption_spread"].update(min_new_people=2)
    smb["usage_dip"].update(min_drop=0.1)
    x = _joined(Signals().space("Main", 5).space("Art", 2, days=(0,)), 1, 2)
    for row in x.b.rows["usage.csv"]:
        row[2] = 80 if row[1] <= _day(0) and row[1] > _day(7) else 100
    folder = x.write(tmp_path / "data")
    assert not {"adoption_spread", "usage_dip"} & set(_found(folder))
    assert {"adoption_spread", "usage_dip"} <= set(_found(folder, parse_v2_settings(raw)))


ALL_FILES = ("workspaces.csv", "workspace_admins.csv", "click_events.csv")
BY_WORKSPACE = ("workspaces", "adoption_spread", "usage_dip")


# --- missing files and requests: the signal doesn't run, and the command says so --------------------------------


@pytest.mark.parametrize(
    ("skip", "requests", "signals", "said"),
    [
        (ALL_FILES, [], [], ("admin_clicks", *BY_WORKSPACE, "champion_move")),
        (("workspace_admins.csv",), [], ["workspaces"], ("admin_clicks", "champion_move")),
        (("click_events.csv",), [], ["workspaces"], ("admin_clicks", "champion_move")),
        ((), None, ["workspaces"], ("admin_clicks", "champion_move")),  # no --requests: nobody can tell who has asked
        ((), [], ["admin_clicks", "workspaces"], ("champion_move",)),
    ],
)
def test_a_signal_without_its_inputs_does_not_run(tmp_path, capsys, skip, requests, signals, said):
    x = Signals().space("Main", 5).space("Sales", 3).click(3)
    _, _, out = _run(tmp_path, x, requests, skip=skip)
    assert [r["signal"] for r in _read(out, "signals.csv")] == signals
    printed = [line for line in capsys.readouterr().out.splitlines() if "not run" in line]
    assert len(printed) == len(said) and all(any(name in line for line in printed) for name in said)


def test_the_base_data_has_no_signal_files_and_no_alert(tmp_path):
    data, out = tmp_path / "data", tmp_path / "out"
    assert main(["generate-v2-data", "--out", str(data), "--config", str(REPO_CONFIG)]) == 0
    assert not (data / "workspaces.csv").exists()
    assert main(["evaluate-v2", "--data", str(data), "--out", str(out), "--config", str(REPO_CONFIG)]) == 0
    assert _read(out, "alerts.csv") == _read(out, "signals.csv") == []
    acme = _read(out, "account_metrics.csv")[0]  # Acme's 80 daily users are context now, with no adoption alert
    assert (acme["daily_contacts_window"], acme["adoption"]) == ("80", "off")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda x: x.spaces.append(["C-none", AID, "W-Main", "Main"]), "C-none"),
        (lambda x: x.spaces.append([CONTACT, AID, "W-Other", "Other"]), "already in a workspace"),
        (lambda x: x.spaces[0].__setitem__(1, "A-9999"), "A-9999"),
        (lambda x: x.spaces[0].__setitem__(3, "Renamed"), "W-Main"),
        (lambda x: x.spaces[0].__setitem__(3, " "), "workspace_name"),
        (lambda x: x.admins.append(["W-none", CONTACT]), "W-none"),
        (lambda x: x.admins.append(["W-Main", CONTACT]), "second admin row"),
        (lambda x: x.click(-1), "after as-of"),
        (lambda x: x.click(3, " "), "feature"),
        (lambda x: x.click(3, who="C-none"), "C-none"),
        (lambda x: x.clicks.append([CONTACT, "15/12/2026", "SCIM"]), "date"),
    ],
)
def test_bad_rows_stop_the_run(tmp_path, change, message):
    x = Signals().space("Main", 5)
    change(x)
    with pytest.raises(ev.V2DataError, match=message):
        ev.load_v2_data(x.write(tmp_path / "data"), SETTINGS)


# --- config -------------------------------------------------------------------------------------------------


def test_the_rules_come_from_the_accounts_segment(tmp_path):
    raw = copy.deepcopy(RAW)
    smb = next(g for g in raw["v2"]["segments"] if g["label"] == "SMB")["meaningful_signal"]
    smb["admin_clicks"].update(window_days=5, features=["MDM"])
    smb["workspaces"].update(min_workspaces=3, min_active_people=2)
    s = parse_v2_settings(raw)
    x = Signals().space("Main", 5).space("Sales", 2).space("Legal", 2).click(3).click(6, "MDM")
    data = ev.load_v2_data(x.write(tmp_path / "data"), s)
    found = ev.evaluate_v2(data, s, {}).signals
    assert [f["signal"] for f in found] == ["workspaces"]  # SCIM isn't on SMB's list now, and the MDM click is too old
    assert "3 workspaces with 2+ people" in found[0]["evidence"]
    assert [f["signal"] for f in ev.evaluate_v2(data, SETTINGS, {}).signals] == ["admin_clicks"]


def test_the_adoption_alert_can_be_turned_back_on_beside_the_signal(tmp_path):
    x = Signals("100").space("Main", 50, range(14)).click(3)  # 50 daily users: SMB's floor
    assert [a["alert"] for a in _run(tmp_path / "off", x)[0]] == ["meaningful_signal"]
    on = _run(tmp_path / "on", x, config=ADOPTION_CONFIG)[0]
    assert sorted(a["alert"] for a in on) == ["adoption", "meaningful_signal"]
