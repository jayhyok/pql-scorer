"""The closed lost pause, new companies and the contact's department (2026-12-31, the user's deck).

Every rule here is a placeholder in config.yaml, not verified Wispr policy. Synthetic data only.

* Closed lost pause: an account whose latest Closed Lost is 0 to its segment's ``closed_lost_pause_days`` (30)
  days before as-of, or within the account owner's own window in the mock CRM, once a manager approved it,
  gets no high-intent, high-fit or adoption alert.
  A new inbound request still routes to the AE (with a stated-need alert for a listed need), and the pause holds.
* New companies: an unknown sender whose domain no account claims routes by the form's company size to a
  round-robin AE of that segment; a second request from the domain gets the same AE. No account is created.
* Department: a field on the contact, display only.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from adoption_on import ADOPTION_CONFIG
from test_v2_context import _base, _context, _data, _live, _route, _where, _write_csv
from test_v2_evaluate import Builder
from test_v2_inbound import REPO_CONFIG, Data, _config_file, _day, _read

from pql_scorer.cli import main
from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2 import generate as gen
from pql_scorer.v2 import high_fit as hf
from pql_scorer.v2 import inbound
from pql_scorer.v2.settings import ConfigError, load_v2_settings

OPPS = ev.OPPORTUNITIES_FILE
CRM = "mock_salesforce_accounts.csv"
SETTINGS = load_v2_settings(REPO_CONFIG)
ADOPTION_ON = load_v2_settings(ADOPTION_CONFIG)  # the adoption alert is off by default since 2026-12-31


# --- the closed lost pause ------------------------------------------------------------------------------------


def _hot_account(
    tmp_path: Path, opps: list[list[str]], window: str | None = None, approved: str | None = "yes"
) -> Path:
    """A-0001: 100 employees (SMB, floor 50) and 50 contacts active every day: an adoption alert unless held."""
    folder = Builder().account(employees="100").contacts(50).write(tmp_path / "data")
    _write_csv(folder / OPPS, ev.OPPORTUNITY_COLUMNS, opps)
    if window is not None:  # the account owner's window and its approval: optional last columns of the mock CRM
        rows = _read(folder, CRM)
        more = [ev.PAUSE_COLUMN] if approved is None else [ev.PAUSE_COLUMN, ev.PAUSE_APPROVED_COLUMN]
        values = [window] if approved is None else [window, approved]
        _write_csv(folder / CRM, [*gen.CRM_COLUMNS, *more], [[r[c] for c in gen.CRM_COLUMNS] + values for r in rows])
    return folder


def _adoption(folder: Path) -> tuple[list[dict], dict[str, str]]:
    """(adoption alerts sent, account -> held detail)."""
    result = ev.evaluate_v2(ev.load_v2_data(folder, ADOPTION_ON), ADOPTION_ON)
    held = {r["subject"]: r["detail"] for r in result.review if r["reason_code"] == "adoption_alert_held"}
    return result.alerts, held


def _lost(days_ago: int, reason: str = "Budget") -> list[str]:
    return ["A-0001", "Closed Lost", _day(days_ago), reason]


@pytest.mark.parametrize(("days_ago", "paused"), [(0, True), (14, True), (30, True), (31, False), (200, False)])
def test_the_default_pause_is_0_to_30_days_inclusive(tmp_path, days_ago, paused):
    alerts, held = _adoption(_hot_account(tmp_path, [_lost(days_ago)]))
    if paused:
        assert alerts == []
        assert f"(closed lost recently: {_day(days_ago)}, Budget)" in held["A-0001"]
    else:
        assert [a["account_id"] for a in alerts] == ["A-0001"] and held == {}


@pytest.mark.parametrize(
    ("days_ago", "window", "paused"),
    [
        (14, "10", False),  # the owner's window is shorter than the default 30
        (14, "", True),  # blank: the default
        (60, "90", True),  # longer than the default
        (60, "", False),
        (90, "90", True),
        (91, "90", False),
        (0, "0", False),  # 0 means no pause for this account (the user's addition, 2026-12-31)
        (5, "0", False),
    ],
)
def test_an_owners_approved_window_replaces_the_default(tmp_path, days_ago, window, paused):
    alerts, held = _adoption(_hot_account(tmp_path, [_lost(days_ago)], window=window))
    assert (alerts == [] and "A-0001" in held) is paused
    assert (len(alerts) == 1 and held == {}) is not paused


@pytest.mark.parametrize("approved", ["", None], ids=["blank", "no-column"])
@pytest.mark.parametrize(
    ("days_ago", "window", "paused"),
    [(14, "10", True), (5, "0", True), (60, "90", False)],  # as with no window: the segment's 30 days
)
def test_a_window_no_manager_approved_is_ignored_and_goes_to_review(tmp_path, days_ago, window, paused, approved):
    folder = _hot_account(tmp_path, [_lost(days_ago)], window=window, approved=approved)
    result = ev.evaluate_v2(ev.load_v2_data(folder, ADOPTION_ON), ADOPTION_ON)
    assert bool(result.alerts) is not paused
    (row,) = [r for r in result.review if r["reason_code"] == "pause_window_not_approved"]
    assert (row["queue"], row["subject"]) == ("account_review", "A-0001")
    assert f"{window}-day closed-lost pause" in row["detail"] and "30 days applies" in row["detail"]


def test_an_approved_or_blank_window_makes_no_review_row(tmp_path):
    for name, window in (("a", "90"), ("b", "")):
        folder = _hot_account(tmp_path / name, [_lost(5)], window=window)
        result = ev.evaluate_v2(ev.load_v2_data(folder, ADOPTION_ON), ADOPTION_ON)
        assert "pause_window_not_approved" not in {r["reason_code"] for r in result.review}


@pytest.mark.parametrize("bad", ["no", "true", "Dana"])
def test_an_approval_is_yes_or_blank(tmp_path, bad):
    folder = _hot_account(tmp_path, [_lost(5)], window="90", approved=bad)
    with pytest.raises(ev.V2DataError, match="closed_lost_pause_approved must be yes or blank"):
        ev.load_v2_data(folder, SETTINGS)


def test_the_default_comes_from_the_accounts_segment(tmp_path):
    def change(v2):
        v2["adoption_alert"] = True
        for g, days in zip(v2["segments"], (10, 20, 40, 60), strict=True):
            g["closed_lost_pause_days"] = days

    settings = load_v2_settings(_config_file(tmp_path / "cfg", change))
    for n, (employees, days) in enumerate(
        (("100", 10), ("", 10), ("900", 20), ("3000", 40), ("20000", 60), ("-5", 30))
    ):
        for ago, paused in ((days, True), (days + 1, False)):
            folder = Builder().account(employees=employees).contacts(1).write(tmp_path / f"d{n}-{ago}")
            _write_csv(folder / OPPS, ev.OPPORTUNITY_COLUMNS, [_lost(ago)])
            data = ev.load_v2_data(folder, settings)
            assert (ev.closed_lost_pause(data, "A-0001", settings) is not None) is paused, (employees, ago)


@pytest.mark.parametrize("bad", ["abc", "-5", "1.5", "30 days", "+3", "٣"])
def test_a_bad_window_stops_the_run(tmp_path, bad):
    folder = _hot_account(tmp_path, [_lost(5)], window=bad)
    with pytest.raises(ev.V2DataError, match="closed_lost_pause_days"):
        ev.load_v2_data(folder, SETTINGS)
    assert main(["evaluate-v2", "--data", str(folder), "--out", str(tmp_path / "out")]) == 2
    assert not (tmp_path / "out").exists()


def test_the_latest_loss_decides_not_an_older_one(tmp_path):
    _, held = _adoption(_hot_account(tmp_path / "a", [_lost(200, "Timing"), _lost(10, "Budget")]))
    assert "closed lost recently: " + _day(10) + ", Budget" in held["A-0001"]
    alerts, held = _adoption(_hot_account(tmp_path / "b", [_lost(10, "Budget"), _lost(5, "Timing")]))
    assert alerts == [] and f"{_day(5)}, Timing" in held["A-0001"]
    alerts, held = _adoption(_hot_account(tmp_path / "c", [_lost(40), _lost(400)]))  # the latest is past 30 days
    assert len(alerts) == 1 and held == {}


def test_open_and_closed_won_come_before_the_pause(tmp_path):
    _, held = _adoption(_hot_account(tmp_path / "a", [_lost(5), ["A-0001", "Open", "2027-02-01", ""]]))
    assert "(open opportunity)" in held["A-0001"] and "closed lost" not in held["A-0001"]
    _, held = _adoption(_hot_account(tmp_path / "b", [_lost(5), ["A-0001", "Closed Won", _day(3), ""]]))
    assert "(Enterprise customer)" in held["A-0001"] and "closed lost" not in held["A-0001"]


def test_without_the_opportunities_file_nothing_is_paused(tmp_path):
    folder = Builder().account(employees="100").contacts(50).write(tmp_path / "data")
    alerts, held = _adoption(folder)
    assert len(alerts) == 1 and held == {}


def test_a_paused_account_that_sends_a_listed_need_routes_with_an_alert_and_says_so(tmp_path):
    folder = _data(tmp_path, _base(), opps=[_lost(10)])
    out = _route(tmp_path, folder, [_live("R1", "alice@a-0001.example", need="SCIM")])
    assert _where(out) == {"R1": "routed"}
    routed = _read(out, "routed.csv")[0]
    assert routed["owner_id"] == "AE-1" and "closed lost recently" in routed["reason"]
    assert [(a["account_id"], a["owner_id"], a["request_ids"]) for a in _read(out, "alerts.csv")] == [
        ("A-0001", "AE-1", "R1")
    ]
    message = _read(out, "mock_messages.csv")[0]["message"]
    assert f"Closed lost recently: {_day(10)}, Budget" in message
    assert "within the 30-day pause" in message and "this request still comes to you" in message
    assert "no high-intent or high-fit alert until" in message and "adoption" not in message


def test_a_paused_accounts_support_request_still_goes_to_support(tmp_path):
    folder = _data(tmp_path, _base(), opps=[_lost(10)])
    row = _live("R1", "alice@a-0001.example", need="Other", other="Our support ticket is still open")
    assert _where(_route(tmp_path, folder, [row])) == {"R1": "support"}


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    folder = tmp_path_factory.mktemp("pause-demo") / "data"
    assert main(["generate-v2-data", "--demo", "--out", str(folder), "--config", str(REPO_CONFIG)]) == 0
    return folder


def test_the_demo_holds_both_paused_accounts_and_sends_no_high_fit_alert(tmp_path, demo):
    alerts, held = _adoption(demo)
    assert not {"A-2018", "A-2019"} & {a["account_id"] for a in alerts}
    assert "(closed lost recently: 2026-12-01, Budget)" in held["A-2018"]  # 14 days: the default 30
    assert "(closed lost recently: 2026-10-16, Timing)" in held["A-2019"]  # 60 days: its rep's 90
    data = ev.load_v2_data(demo, SETTINGS)
    result = ev.evaluate_v2(data, SETTINGS, {})  # the high-intent signals (2026-12-31), nobody having asked
    held = {r["subject"]: r["detail"] for r in result.review if r["reason_code"] == "signal_alert_held"}
    assert "(closed lost recently: 2026-12-01, Budget)" in held["A-2018"]
    assert "(closed lost recently: 2026-10-16, Timing)" in held["A-2019"]
    assert not {"A-2018", "A-2019"} & {a["account_id"] for a in result.alerts}
    for aid in ("A-2018", "A-2019"):  # give each a high-fit contact today, so only the pause stops the alert
        cid = next(c for c, row in data.contacts.items() if row["account_id"] == aid)
        data.contacts[cid] = {**data.contacts[cid], "title": "VP Operations", "signup": SETTINGS.as_of}
    result = hf.high_fit_alerts(data, SETTINGS)
    left = {r["account_id"]: r["reason"].split(";") for r in result.not_alerted}
    assert "closed_lost_recently" in left["A-2018"] and "closed_lost_recently" in left["A-2019"]
    assert not {"A-2018", "A-2019"} & {r["account_id"] for r in result.alerts}


def test_a_request_from_a_paused_account_does_not_lift_the_pause(tmp_path, demo):
    email = next(c["email"] for c in _read(demo, "contacts.csv") if c["account_id"] == "A-2018")
    out = _route(tmp_path, demo, [_live("R1", email, need="SCIM", size="100-499")])
    assert [(r["account_id"], r["owner_id"]) for r in _read(out, "routed.csv")] == [("A-2018", "AE-1")]
    assert [a["account_id"] for a in _read(out, "alerts.csv")] == ["A-2018"]
    data = ev.load_v2_data(demo, SETTINGS)
    cid = next(c for c, row in data.contacts.items() if row["account_id"] == "A-2018")
    data.contacts[cid] = {**data.contacts[cid], "title": "VP Operations", "signup": SETTINGS.as_of}
    stated = hf.load_stated_need_alerts(out, data)
    left = {r["account_id"]: r["reason"].split(";") for r in hf.high_fit_alerts(data, SETTINGS, stated).not_alerted}
    assert left["A-2018"][:2] == ["closed_lost_recently", "stated_need_alert_sent"]
    _, held = _adoption(demo)
    assert "A-2018" in held


# --- new companies ------------------------------------------------------------------------------------------


def _segments() -> Data:
    """A-0001 on AE-1 (SMB), and every AE's segment as in the generator's made-up split."""
    data = _base()
    for owner, role, segment in gen.OWNERS:
        if role == "sales":
            data.owner_segment(owner, segment)
    return data


def _new(rid, email, size="", need="SCIM", received=1, other=""):
    row = _live(rid, email, need=need, other=other, size=size)
    row[1] = _day(received)
    return row


@pytest.mark.parametrize(
    ("size", "segment", "owner"),
    [
        ("100-499", "SMB", "AE-1"),
        ("500-2499", "MM", "AE-5"),
        ("2500-9999", "Enterprise", "AE-8"),
        ("10000+", "Strategic", "AE-11"),
        ("", "SMB", "AE-1"),  # blank: the default segment
    ],
)
def test_a_new_company_goes_to_its_segments_round_robin_ae(tmp_path, size, segment, owner):
    out = _route(tmp_path, _data(tmp_path, _segments()), [_new("R1", "pat@newco.example", size=size)])
    routed = _read(out, "routed.csv")
    assert [(r["request_id"], r["account_id"], r["contact_id"], r["owner_id"]) for r in routed] == [
        ("R1", "", "", owner)
    ]
    assert "new company, no CRM account" in routed[0]["reason"] and "no account created" in routed[0]["reason"]
    alert = _read(out, "alerts.csv")[0]
    assert (alert["account_id"], alert["new_company_domain"], alert["segment"], alert["owner_id"]) == (
        "",
        "newco.example",
        segment,
        owner,
    )
    message = _read(out, "mock_messages.csv")[0]
    assert message["label"] == inbound.NEW_COMPANY and "a person confirms" in message["message"]
    assert "no CRM account" in message["message"]
    summary = {r["metric"]: r["value"] for r in _read(out, "summary.csv")}
    assert summary["new_companies"] == "1"


def test_no_account_is_created_for_a_new_company(tmp_path):
    folder = _data(tmp_path, _segments())
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    _route(tmp_path, folder, [_new("R1", "pat@newco.example", size="100-499")])
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before


def test_the_same_new_domain_twice_gets_the_same_ae_and_one_alert(tmp_path):
    rows = [
        _new("R1", "pat@newco.example", size="100-499", need="SCIM"),
        _new("R2", "sam@newco.example", size="100-499", need="MDM"),
        _new("R3", "kim@other-new.example", size="100-499"),  # another new company: the next SMB turn
    ]
    out = _route(tmp_path, _data(tmp_path, _segments()), rows)
    owners = {r["request_id"]: r["owner_id"] for r in _read(out, "routed.csv")}
    assert owners == {"R1": "AE-1", "R2": "AE-1", "R3": "AE-2"}
    alerts = {a["new_company_domain"]: (a["owner_id"], a["request_ids"]) for a in _read(out, "alerts.csv")}
    assert alerts == {"newco.example": ("AE-1", "R1;R2"), "other-new.example": ("AE-2", "R3")}


def test_different_sizes_from_one_domain_use_the_earliest_request_and_say_so(tmp_path):
    rows = [
        _new("R1", "pat@newco.example", size="500-2499", received=1),  # MM, but later
        _new("R2", "sam@newco.example", size="100-499", received=3),  # SMB, the earliest: it decides
    ]
    out = _route(tmp_path, _data(tmp_path, _segments()), rows)
    routed = {r["request_id"]: r for r in _read(out, "routed.csv")}
    assert {rid: r["owner_id"] for rid, r in routed.items()} == {"R1": "AE-1", "R2": "AE-1"}
    assert "company size 500-2499 here differs from R2's 100-499" in routed["R1"]["reason"]
    assert "the segment and AE come from the earliest request, R2" in routed["R1"]["reason"]
    assert "differs" not in routed["R2"]["reason"]
    assert [a["segment"] for a in _read(out, "alerts.csv")] == ["SMB"]


def test_a_new_companys_support_ticket_goes_to_support_and_unclear_other_to_revops(tmp_path):
    rows = [
        _new("R1", "pat@newco.example", need="Other", other="My support ticket is still open"),
        _new("R2", "sam@second-new.example", need="Other", other="Can someone call me?"),
        _new("R3", "kim@third-new.example", need="Not a listed need"),
        _new("R4", "lee@fourth-new.example", need="Other", other="We want a quote for 50 seats"),
    ]
    out = _route(tmp_path, _data(tmp_path, _segments()), rows)
    assert _where(out) == {
        "R1": "support",
        "R2": "inbound_review",
        "R3": "inbound_review",
        "R4": "routed",  # sales-facing Other: an AE, with no alert
    }
    review = {r["request_id"]: r["reason_code"] for r in _read(out, "inbound_review.csv")}
    assert review == {"R2": "need_unclear", "R3": "need_unclear"}
    assert _read(out, "alerts.csv") == []
    assert _read(out, "routed.csv")[0]["owner_id"] == "AE-1"  # the first SMB turn: R1 to R3 took none


def test_other_unknown_senders_still_go_to_revops(tmp_path):
    data = _segments().account("A-0002", owner="AE-2", domains=("shared.example",))
    data.account("A-0003", owner="AE-3", domains=("shared.example",))
    data.contact("C-9", "", "loose@nolink.example")  # a contact with no account link
    data.contact("C-10", "A-0001", "twin@a-0001.example").contact("C-11", "A-0002", "Twin@a-0001.example")
    rows = [
        _new("P1", "someone@gmail.com"),
        _new("S1", "new@shared.example"),
        _new("U1", "loose@nolink.example"),
        _new("D1", "twin@a-0001.example"),
        _new("M1", "bad@@newco.example"),
    ]
    out = _route(tmp_path, _data(tmp_path, data), rows)
    review = {r["request_id"]: r["reason_code"] for r in _read(out, "inbound_review.csv")}
    assert review == {
        "P1": "personal_domain",
        "S1": "ambiguous_domain",
        "U1": "unassociated_contact",
        "D1": "duplicate_identity",
        "M1": "malformed_email",
    }
    assert _read(out, "routed.csv") == []


def test_new_company_routing_can_be_turned_off(tmp_path):
    config = _config_file(tmp_path / "cfg", lambda v2: v2.update(route_new_company=False))
    out = _route(tmp_path, _data(tmp_path, _segments()), [_new("R1", "pat@newco.example")], config=config)
    assert {r["request_id"]: r["reason_code"] for r in _read(out, "inbound_review.csv")} == {"R1": "no_match"}


def test_the_high_fit_command_reads_new_company_alerts_and_the_older_alerts_header(tmp_path, demo):
    out = _route(tmp_path, demo, [_new("R1", "pat@newco.example", size="100-499")])
    assert main(["high-fit-alerts-v2", "--data", str(demo), "--inbound", str(out), "--out", str(tmp_path / "g")]) == 0
    old = tmp_path / "old-inbound"
    old.mkdir()
    _write_csv(old / "alerts.csv", inbound.ALERT_COLUMNS_BEFORE_NEW_COMPANIES, [])
    assert main(["high-fit-alerts-v2", "--data", str(demo), "--inbound", str(old), "--out", str(tmp_path / "g2")]) == 0
    bad = tmp_path / "bad-inbound"
    bad.mkdir()
    _write_csv(bad / "alerts.csv", inbound.ALERT_COLUMNS, [["stated_need", "", "AE-1", "SMB", "", "", "R1", "x", ""]])
    assert main(["high-fit-alerts-v2", "--data", str(demo), "--inbound", str(bad), "--out", str(tmp_path / "g3")]) == 2


# --- department ----------------------------------------------------------------------------------------------


def _with_departments(folder: Path, departments: dict[str, str]) -> Path:
    """Rewrite the builder's contacts.csv (the older header) with the department column."""
    rows = _read(folder, "contacts.csv")
    _write_csv(
        folder / "contacts.csv",
        gen.CONTACTS_COLUMNS,
        [[{**r, "department": departments.get(r["contact_id"], "")}[c] for c in gen.CONTACTS_COLUMNS] for r in rows],
    )
    return folder


def _lookup(tmp_path: Path, rows: list[list[str]]) -> Path:
    from pql_scorer.v2 import context as ctx

    return _write_csv(tmp_path / "lookup" / "enrichment.csv", ctx.ENRICHMENT_COLUMNS, rows)


def test_department_comes_from_the_contact_first_then_the_lookup(tmp_path):
    data = _base().contact("C-2", "A-0001", "bob@a-0001.example")
    folder = _with_departments(_data(tmp_path, data), {"C-1": "Finance"})
    lookup = _lookup(
        tmp_path,
        [[rid, "Lead", "IT", "", "", "", ""] for rid in ("R1", "R2", "R3")],
    )
    rows = [
        _live("R1", "alice@a-0001.example"),  # a contact with a department
        _live("R2", "bob@a-0001.example"),  # a contact without one: the lookup's
        _live("R3", "new@a-0001.example"),  # a domain match, no contact: the lookup's
    ]
    out = _route(tmp_path, folder, rows, enrichment=lookup)
    context = _context(out)
    assert {rid: (c["department"], c["department_source"]) for rid, c in context.items()} == {
        "R1": ("Finance", "contact record"),
        "R2": ("IT", "lookup"),
        "R3": ("IT", "lookup"),
    }
    messages = {m["request_id"]: m["message"] for m in _read(out, "mock_messages.csv")}
    assert "Finance (from the contact record)" in messages["R1"] and ", IT," not in messages["R1"]
    assert "IT (from the lookup)" in messages["R2"]


def test_department_changes_no_routing(tmp_path):
    rows = [_live("R1", "alice@a-0001.example", need="SCIM")]
    plain = _route(tmp_path / "a", _data(tmp_path / "a", _base()), rows)
    folder = _with_departments(_data(tmp_path / "b", _base()), {"C-1": "Legal"})
    with_dept = _route(tmp_path / "b", folder, rows)
    for name in ("routed.csv", "alerts.csv", "inbound_review.csv"):
        assert (plain / name).read_bytes() == (with_dept / name).read_bytes(), name


def test_contacts_with_and_without_the_department_column_both_load(tmp_path):
    folder = _data(tmp_path, _base())
    with (folder / "contacts.csv").open(newline="") as f:
        assert next(csv.reader(f)) == ev.ALSO_ACCEPTED["contacts.csv"][0]  # the older header
    assert ev.load_v2_data(folder, SETTINGS).contacts["C-1"]["department"] == ""
    _with_departments(folder, {"C-1": "Legal"})
    assert ev.load_v2_data(folder, SETTINGS).contacts["C-1"]["department"] == "Legal"


# --- config -------------------------------------------------------------------------------------------------


def test_the_repo_config_holds_the_new_placeholders():
    assert SETTINGS.route_new_company
    rules = [g.rules for g in SETTINGS.segments] + [SETTINGS.invalid_count_rules]
    assert [r.closed_lost_pause_days for r in rules] == [30] * 5


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (lambda v2: v2["segments"][0].pop("closed_lost_pause_days"), "SMB.*closed_lost_pause_days"),
        (lambda v2: v2["segments"][1].update(closed_lost_pause_days=-1), "MM.*closed_lost_pause_days"),
        (lambda v2: v2["segments"][2].update(closed_lost_pause_days="30"), "Enterprise.*closed_lost_pause_days"),
        (lambda v2: v2["invalid_count_rules"].pop("closed_lost_pause_days"), "invalid_count_rules"),
        (lambda v2: v2.update(closed_lost_pause_days=30), "closed_lost_pause_days.*replaced"),  # one for all
        (lambda v2: v2.pop("route_new_company"), "route_new_company"),
        (lambda v2: v2.update(route_new_company="yes"), "route_new_company"),
    ],
)
def test_bad_new_settings_are_rejected(tmp_path, change, words):
    with pytest.raises(ConfigError, match=words):
        load_v2_settings(_config_file(tmp_path / "cfg", change))
