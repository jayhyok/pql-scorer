"""The small-org rule and the example Talk to Sales requests (2026-12-31).

SMB companies under ``v2.small_orgs.under_employees`` (100) never reach a rep from Talk to Sales, to protect AE time: a
sales question goes to a sales agent (automated, proposed), anything else to self-serve. ``null`` turns it off. The
example requests have an email and a request type. Expected values are written out by hand.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from small_orgs_off import SMALL_ORGS_OFF
from test_v2_context import _base, _data, _live, _route, _where, _write_csv
from test_v2_high_fit import Builder as Fit
from test_v2_inbound import REPO_CONFIG, _config_file, _day, _read

from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2 import high_fit as hf
from pql_scorer.v2 import inbound
from pql_scorer.v2.settings import load_v2_settings

TWELVE = Path(__file__).resolve().parents[1] / "demo" / "v2_requests_12" / "requests.csv"


def _sized(tmp_path: Path, employees: str, **more) -> Path:
    data = _base()
    data.rows["accounts.csv"][0][2] = employees
    return _data(tmp_path, data, **more)


@pytest.mark.parametrize(
    ("employees", "goes"),
    [
        ("1", "self_serve"),
        ("99", "self_serve"),
        ("100", "routed"),
        ("", "routed"),
        ("-5", "routed"),
        ("3000", "routed"),
    ],
)
def test_a_known_account_under_100_employees_never_reaches_the_ae(tmp_path, employees, goes):
    """A missing or invalid count is not known to be small, so the request still goes to the AE."""
    out = _route(tmp_path, _sized(tmp_path, employees), [_live("R1", "alice@a-0001.example", need="SCIM")])
    assert _where(out) == {"R1": goes}
    if goes == "self_serve":
        assert _read(out, "alerts.csv") == _read(out, "mock_messages.csv") == []


@pytest.mark.parametrize(
    ("size", "goes"), [("1-50", "self_serve"), ("51-99", "self_serve"), ("100-499", "routed"), ("", "routed")]
)
def test_a_new_company_goes_by_the_size_on_the_form(tmp_path, size, goes):
    out = _route(tmp_path, _data(tmp_path, _base()), [_live("R1", "pat@newco.example", need="SCIM", size=size)])
    assert _where(out) == {"R1": goes}


@pytest.mark.parametrize(
    ("need", "other", "handled_by"),
    [
        ("SCIM", "", "sales agent"),
        ("Other", "We want a quote for 20 seats", "sales agent"),
        ("Other", "Can someone show us around?", "self-serve"),
    ],
)
def test_a_sales_question_goes_to_the_sales_agent_and_the_rest_to_self_serve(tmp_path, need, other, handled_by):
    out = _route(tmp_path, _sized(tmp_path, "60"), [_live("R1", "alice@a-0001.example", need=need, other=other)])
    assert [r["handled_by"] for r in _read(out, "self_serve.csv")] == [handled_by]


def test_support_an_open_opportunity_and_a_customer_come_before_the_rule(tmp_path):
    ticket = _live("R1", "alice@a-0001.example", need="Other", other="My support ticket is still open")
    assert _where(_route(tmp_path / "a", _sized(tmp_path / "a", "60"), [ticket])) == {"R1": "support"}
    asks = [_live("R1", "alice@a-0001.example", need="SCIM")]
    for name, opp, goes in (
        ("b", ["A-0001", "Open", "2027-02-01", ""], "existing_conversations"),
        ("c", ["A-0001", "Closed Won", _day(90), ""], "customer_requests"),
    ):
        folder = _sized(tmp_path / name, "60", opps=[opp])
        assert _where(_route(tmp_path / name, folder, asks)) == {"R1": goes}


def test_the_rule_is_config_only(tmp_path):
    rows = [_live("R1", "alice@a-0001.example", need="SCIM")]
    off = _route(tmp_path / "off", _sized(tmp_path / "off", "60"), rows, config=SMALL_ORGS_OFF)
    assert _where(off) == {"R1": "routed"}
    config = _config_file(tmp_path / "cfg", lambda v2: v2["small_orgs"].update(under_employees=50))
    assert _where(_route(tmp_path / "50", _sized(tmp_path / "50", "60"), rows, config=config)) == {"R1": "routed"}


@pytest.mark.parametrize(("employees", "alerts"), [("99", False), ("100", True), ("", True)])
def test_a_high_fit_contact_at_a_small_org_makes_no_alert(tmp_path, employees, alerts):
    folder = Fit().account("A-0101", employees=employees).signup("A-0101", title="VP Sales").write(tmp_path / "in")
    for config, want in ((REPO_CONFIG, alerts), (SMALL_ORGS_OFF, True)):
        s = load_v2_settings(config)
        result = hf.high_fit_alerts(ev.load_v2_data(folder, s), s)
        assert [r["account_id"] for r in result.alerts] == (["A-0101"] if want else [])
        assert [r["reason"] for r in result.not_alerted] == ([] if want else ["small_org"])


# --- the two-field form ----------------------------------------------------------------------------------------------


def _page_one(tmp_path: Path, change=None) -> list[dict]:
    with TWELVE.open(newline="") as f:
        rows = list(csv.DictReader(f))
    if change:
        change(rows)
    return rows


def test_every_example_request_has_an_email_and_a_request_type():
    rows = _page_one(None)
    assert list(rows[0]) == inbound.MULTI_PAGE_COLUMNS
    assert all(r["email"] and r["request_type"] for r in rows)
    bare = [r["request_id"] for r in rows if not (r["company_name"] or r["company_size"] or r["details"])]
    assert "T06" in bare and "T07" in bare  # nothing more was asked


def test_a_size_is_asked_only_when_it_cant_be_looked_up():
    asked = {r["request_id"] for r in _page_one(None) if r["company_size"]}
    assert asked == {"T08", "T09", "T10", "T11", "T12"}  # a personal, a shared, and three new domains


def test_the_request_type_is_kept_and_an_unknown_one_stops_the_run(tmp_path):
    folder = _data(tmp_path, _base())
    row = ["R1", _day(1), "alice@a-0001.example", "Security feature request", "", "", "", "SCIM", ""]
    out = _route(tmp_path, folder, [row], header=inbound.MULTI_PAGE_COLUMNS)
    assert _where(out) == {"R1": "routed"}
    message = _read(out, "mock_messages.csv")[0]["message"]
    assert "Form answers: request type Security feature request" in message and "page" not in message
    bad = _write_csv(tmp_path / "bad" / "requests.csv", inbound.MULTI_PAGE_COLUMNS, [[*row[:3], "Hello", *row[4:]]])
    from pql_scorer.cli import main

    args = ["route-inbound-v2", "--data", str(folder), "--requests", str(bad), "--as-of", "2026-12-15"]
    assert main([*args, "--out", str(tmp_path / "bad-out"), "--config", str(REPO_CONFIG)]) == 2
    assert not (tmp_path / "bad-out").exists()
