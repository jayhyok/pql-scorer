"""Form, lookup, plans and opportunities on inbound requests (2026-12-30, later).

The mock opportunities change routing: an Open one is an existing sales conversation, a Closed Won (with no
Open one) an Enterprise customer, who reaches an AE only with an expansion request. Either way whoever already has
the account gets an alert and a mock message (2027-01-01). Plans, the lookup and the
other form fields are display only. Synthetic data only."""

from __future__ import annotations

import csv
import re
import shutil
from pathlib import Path

import pytest
from adoption_on import ADOPTION_CONFIG
from test_v2_inbound import AS_OF, REPO_CONFIG, Data, _config_file, _day, _read

from pql_scorer.cli import main
from pql_scorer.v2 import context as ctx
from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2 import generate as gen
from pql_scorer.v2 import inbound, show

ROOT = Path(__file__).resolve().parents[1]
DEMO_REQUESTS = ROOT / "demo" / "v2_requests" / "requests.csv"
DEMO_ENRICHMENT = ROOT / "demo" / "v2_requests" / "enrichment.csv"
LIVE = inbound.LIVE_FORM_COLUMNS
OPPS = ev.OPPORTUNITIES_FILE
PLANS = ev.PLANS_FILE


def _live(rid, email, need="SCIM", other="", topic="Learn about security & privacy", anything="", size="", users=""):
    """One request in the live form's columns (request_id ... other_text)."""
    return [rid, _day(1), email, "", "Pat Lee", size, users, "IT", topic, anything, need, other]


def _write_csv(path: Path, header: list[str], rows: list[list]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    return path


def _data(tmp_path: Path, data: Data, opps=None, plans=None) -> Path:
    folder = data.write(tmp_path / "data")
    if opps is not None:
        _write_csv(folder / OPPS, ev.OPPORTUNITY_COLUMNS, opps)
    if plans is not None:
        _write_csv(folder / PLANS, ev.PLAN_COLUMNS, plans)
    return folder


def _route(tmp_path: Path, folder: Path, rows, header=LIVE, enrichment=None, config=REPO_CONFIG, code=0) -> Path:
    req = _write_csv(tmp_path / "req" / "requests.csv", header, rows)
    out = tmp_path / "out"
    args = ["route-inbound-v2", "--data", str(folder), "--requests", str(req), "--as-of", AS_OF.isoformat()]
    if enrichment is not None:
        args += ["--enrichment", str(enrichment)]
    assert main([*args, "--out", str(out), "--config", str(config)]) == code
    return out


def _where(out: Path) -> dict[str, str]:
    """request_id -> which file it landed in."""
    got: dict[str, str] = {}
    for name in (
        "routed.csv",
        "support.csv",
        "existing_conversations.csv",
        "customer_requests.csv",
        "self_serve.csv",
        "inbound_review.csv",
    ):
        for r in _read(out, name):
            if r.get("reason_code") in ("owner_segment_mismatch", "alert_owner_missing"):
                continue  # rows about an account, beside each request's own outcome
            assert r["request_id"] not in got, r["request_id"]
            got[r["request_id"]] = name.removesuffix(".csv")
    return got


def _base() -> Data:
    return Data().account("A-0001", owner="AE-1").contact("C-1", "A-0001", "alice@a-0001.example")


def _context(out: Path) -> dict[str, dict]:
    return {r["request_id"]: r for r in _read(out, "request_context.csv")}


# --- account status ---------------------------------------------------------------------------------------


def test_an_open_opportunity_with_a_future_close_is_an_existing_conversation(tmp_path):
    folder = _data(tmp_path, _base(), opps=[["A-0001", "Open", "2027-01-29", ""]])
    out = _route(tmp_path, folder, [_live("R1", "alice@a-0001.example")])
    assert _where(out) == {"R1": "existing_conversations"}
    row = _read(out, "existing_conversations.csv")[0]
    assert (row["account_id"], row["owner_id"], row["stated_need"], row["expected_close_date"]) == (
        "A-0001",
        "AE-1",
        "SCIM",
        "2027-01-29",
    )
    assert "expected close 2027-01-29" in row["detail"]
    assert row["detail"].endswith("; no new assignment or opportunity; AE-1 gets an alert")
    (alert,) = _read(out, "alerts.csv")  # 2027-01-01: whoever already has the account hears about it
    assert (alert["alert_type"], alert["account_id"], alert["owner_id"]) == ("stated_need", "A-0001", "AE-1")
    assert alert["reason"] == (
        "request on A-0001 (SMB), open opportunity, expected close 2027-01-29: SCIM (2026-12-14; R1)"
    )
    (message,) = _read(out, "mock_messages.csv")
    assert (message["owner_id"], message["alert"], message["sent"]) == ("AE-1", "yes", "no")
    assert "\nWhy you: you have the open opportunity on A-0001 (expected close 2027-01-29)\n" in message["message"]
    assert "\nNeed: SCIM (stated-need alert)\n" in message["message"]
    assert _read(out, "routed.csv") == [] and _read(out, "inbound_review.csv") == []


def test_an_overdue_open_opportunity_is_still_an_existing_conversation(tmp_path):
    folder = _data(tmp_path, _base(), opps=[["A-0001", "Open", "2026-10-01", ""]])
    out = _route(tmp_path, folder, [_live("R1", "alice@a-0001.example")])
    assert _where(out) == {"R1": "existing_conversations"}
    assert "overdue close 2026-10-01" in _read(out, "existing_conversations.csv")[0]["detail"]
    assert "open opportunity, overdue close 2026-10-01: SCIM" in _read(out, "alerts.csv")[0]["reason"]


def test_an_open_opportunity_comes_before_an_older_closed_won(tmp_path):
    opps = [["A-0001", "Closed Won", "2025-05-01", ""], ["A-0001", "Open", "2027-02-01", ""]]
    out = _route(tmp_path, _data(tmp_path, _base(), opps=opps), [_live("R1", "alice@a-0001.example")])
    assert _where(out) == {"R1": "existing_conversations"}


def test_won_plus_lost_is_an_enterprise_customer_and_shows_the_loss(tmp_path):
    data = _base().assign("A-0001", "CSM-1", 200, role="cs")
    opps = [["A-0001", "Closed Lost", "2024-03-01", "Timing"], ["A-0001", "Closed Won", "2025-05-01", ""]]
    out = _route(tmp_path, _data(tmp_path, data, opps=opps), [_live("R1", "alice@a-0001.example")])
    assert _where(out) == {"R1": "customer_requests"}
    row = _read(out, "customer_requests.csv")[0]
    assert (row["cs_owner_id"], row["owner_id"], row["won_date"], row["stated_need"]) == (
        "CSM-1",
        "AE-1",
        "2025-05-01",
        "SCIM",
    )
    assert _context(out)["R1"]["last_closed_lost"] == "2024-03-01, Timing"
    assert row["detail"].endswith("; no new assignment or opportunity; CSM-1 gets an alert")
    (alert,) = _read(out, "alerts.csv")  # 2027-01-01: the CSM, not the AE
    assert (alert["alert_type"], alert["account_id"], alert["owner_id"]) == ("customer_request", "A-0001", "CSM-1")
    assert alert["reason"] == (
        "request on A-0001 (SMB), Closed Won 2025-05-01, not an expansion request: SCIM (2026-12-14; R1)"
    )
    (message,) = _read(out, "mock_messages.csv")
    assert message["owner_id"] == "CSM-1" and "to CSM-1]" in message["message"]
    assert "\nWhy you: you are A-0001's CSM (Closed Won 2025-05-01, " in message["message"]
    assert "\nNeed: SCIM (CSM alert)\n" in message["message"]


def test_lost_only_still_routes_and_shows_the_latest_loss(tmp_path):
    opps = [
        ["A-0001", "Closed Lost", "2026-08-14", "Budget"],
        ["A-0001", "Closed Lost", "2025-02-01", "Timing"],
    ]
    out = _route(tmp_path, _data(tmp_path, _base(), opps=opps), [_live("R1", "alice@a-0001.example")])
    assert _where(out) == {"R1": "routed"}
    assert [a["account_id"] for a in _read(out, "alerts.csv")] == ["A-0001"]  # SCIM still alerts
    assert _context(out)["R1"]["last_closed_lost"] == "2026-08-14, Budget"
    assert "Last closed lost: 2026-08-14, Budget" in _read(out, "mock_messages.csv")[0]["message"]


def test_without_an_opportunities_file_routing_is_as_before(tmp_path):
    out = _route(tmp_path, _data(tmp_path, _base()), [_live("R1", "alice@a-0001.example")])
    assert _where(out) == {"R1": "routed"}
    assert _context(out)["R1"]["last_closed_lost"] == "none"
    assert _context(out)["R1"]["account_status"] == "can be sold to"


# --- bad data stops the run ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("row", "message"),
    [
        (["A-0001", "Closed Won", "2026-12-16", ""], "after as-of"),
        (["A-0001", "Closed Lost", "2027-01-02", "Budget"], "after as-of"),
        (["A-0001", "Closed Lost", "2026-08-14", ""], "needs a loss_reason"),
        (["A-0001", "Closed Lost", "2026-08-14", "Too pricey"], "needs a loss_reason"),
        (["A-0001", "Closed Won", "2026-08-14", "Budget"], "must be blank"),
        (["A-0001", "Won", "2026-08-14", ""], "outcome must be one of"),
        (["A-9999", "Open", "2027-01-01", ""], "A-9999"),
    ],
)
def test_bad_opportunities_stop_the_run_and_write_nothing(tmp_path, capsys, row, message):
    folder = _data(tmp_path, _base(), opps=[row])
    out = _route(tmp_path, folder, [_live("R1", "alice@a-0001.example")], code=2)
    assert message in capsys.readouterr().err and not out.exists()


def test_an_unknown_plan_stops_the_run(tmp_path, capsys):
    folder = _data(tmp_path, _base(), plans=[["C-1", "Platinum"]])
    out = _route(tmp_path, folder, [_live("R1", "alice@a-0001.example")], code=2)
    assert "plan must be one of" in capsys.readouterr().err and not out.exists()


def test_a_contact_with_no_plan_stops_the_run(tmp_path, capsys):
    data = _base().contact("C-2", "A-0001", "bob@a-0001.example")
    out = _route(tmp_path, _data(tmp_path, data, plans=[["C-1", "Pro"]]), [_live("R1", "alice@a-0001.example")], code=2)
    assert "no plan for 1 contact" in capsys.readouterr().err and not out.exists()


@pytest.mark.parametrize(
    ("column", "value"),
    [("company_size", "50-100"), ("number_of_users", "lots"), ("role", "CEO"), ("help_topic", "Other")],
)
def test_an_unknown_form_option_stops_the_run(tmp_path, capsys, column, value):
    row = _live("R1", "alice@a-0001.example")
    row[LIVE.index(column)] = value
    out = _route(tmp_path, _data(tmp_path, _base()), [row], code=2)
    err = capsys.readouterr().err
    assert f"{column} {value!r} is not an option on the form" in err and "requests.csv:2" in err
    assert not out.exists()


def test_enrichment_links_must_be_on_example_hosts(tmp_path, capsys):
    bad = _write_csv(
        tmp_path / "enr" / "enrichment.csv",
        ctx.ENRICHMENT_COLUMNS,
        [["R1", "IT Manager", "IT", "Software", "Spain", "https://www.linkedin.com/in/someone", ""]],
    )
    out = _route(tmp_path, _data(tmp_path, _base()), [_live("R1", "alice@a-0001.example")], enrichment=bad, code=2)
    assert ".example host" in capsys.readouterr().err and not out.exists()


# --- expansion ------------------------------------------------------------------------------------------------


def _customer(tmp_path: Path, rows, owner="AE-1", opps=None) -> Path:
    """A-0001 is an Enterprise customer (Closed Won), with CSM-1 as its CSM."""
    data = Data().account("A-0001", owner=owner).contact("C-1", "A-0001", "alice@a-0001.example")
    data.assign("A-0001", "CSM-1", 200, role="cs")
    folder = _data(tmp_path, data, opps=opps or [["A-0001", "Closed Won", "2025-05-01", ""]])
    return _route(tmp_path, folder, rows)


@pytest.mark.parametrize(
    "row",
    [
        _live("R1", "alice@a-0001.example", topic="Inquire about enterprise pricing"),
        _live("R1", "alice@a-0001.example", need="Other", other="We want to add seats for finance"),
        _live("R1", "alice@a-0001.example", anything="Another team wants it too"),
        _live("R1", "alice@a-0001.example", need="SCIM; More users"),  # an unlisted part, read for the keyword
    ],
    ids=["help topic", "other text", "anything else", "stated need"],
)
def test_each_expansion_trigger_routes_an_enterprise_customer_to_its_ae(tmp_path, row):
    out = _customer(tmp_path, [row])
    assert _where(out) == {"R1": "routed"}
    message = _read(out, "mock_messages.csv")[0]
    assert message["label"] == "Expansion" and message["message"].split("\n")[0].count("Expansion: ") == 1
    assert "expansion request" in _read(out, "routed.csv")[0]["reason"]
    (alert,) = _read(out, "alerts.csv")  # 2026-12-31: every expansion request alerts its AE
    assert (alert["alert_type"], alert["account_id"], alert["owner_id"]) == ("stated_need", "A-0001", "AE-1")
    assert alert["request_ids"] == "R1" and alert["stated_needs"].startswith("Expansion: ")
    assert alert["reason"].startswith("expansion request from a Closed Won account, A-0001 (SMB): ")
    words = {"stated need": "More users", "anything else": "Another team wants it too"}
    words |= {"other text": "We want to add seats for finance", "help topic": "Inquire about enterprise pricing"}
    assert any(text in alert["reason"] for text in words.values())
    assert message["alert"] == "yes" and "(stated-need alert)" in message["message"]


def test_the_expansion_alert_gives_the_requests_own_words(tmp_path):
    text = "Pricing for 300 more seats; an annual contract"
    row = _live("R1", "alice@a-0001.example", need="SCIM; Other", other=text, anything="For finance")
    (alert,) = _read(_customer(tmp_path, [row]), "alerts.csv")
    assert f"{text}" in alert["reason"] and "SCIM" in alert["reason"] and "For finance" in alert["reason"]
    assert text in alert["stated_needs"]


def test_expansion_requests_and_another_one_make_one_alert_each_to_the_ae_and_the_csm(tmp_path):
    rows = [
        _live("R1", "alice@a-0001.example", need="Other", other="We want to add seats for finance"),
        _live("R2", "alice@a-0001.example", need="Other", other="Another team wants it too"),
        _live("R3", "alice@a-0001.example", need="SCIM"),  # not an expansion: the CSM's
    ]
    out = _customer(tmp_path, rows)
    assert _where(out) == {"R1": "routed", "R2": "routed", "R3": "customer_requests"}
    csm, ae = _read(out, "alerts.csv")
    assert (ae["alert_type"], ae["owner_id"], ae["request_ids"]) == ("stated_need", "AE-1", "R1;R2")
    assert "add seats for finance" in ae["reason"] and "Another team wants it too" in ae["reason"]
    assert "SCIM" not in ae["reason"]
    assert (csm["alert_type"], csm["owner_id"], csm["request_ids"]) == ("customer_request", "CSM-1", "R3")
    assert "SCIM" in csm["reason"] and "finance" not in csm["reason"]
    sent_to = {m["request_id"]: m["owner_id"] for m in _read(out, "mock_messages.csv")}
    assert sent_to == {"R1": "AE-1", "R2": "AE-1", "R3": "CSM-1"}


def test_a_non_expansion_request_from_an_enterprise_customer_goes_to_its_csm(tmp_path):
    out = _customer(tmp_path, [_live("R1", "alice@a-0001.example", anything="Please expedite")])
    assert _where(out) == {"R1": "customer_requests"}
    (alert,) = _read(out, "alerts.csv")
    assert alert["owner_id"] == "CSM-1" and "SCIM; Please expedite (2026-12-14; R1)" in alert["reason"]


def test_expansion_plus_another_need_is_expansion(tmp_path):
    row = _live("R1", "alice@a-0001.example", need="Audit logs; SCIM", anything="We need more licenses as well")
    out = _customer(tmp_path, [row])
    assert _where(out) == {"R1": "routed"} and len(_read(out, "alerts.csv")) == 1


def test_a_billing_question_alone_is_not_expansion(tmp_path):
    row = _live("R1", "alice@a-0001.example", need="Other", other="Question about our invoice", topic="Billing issue")
    out = _customer(tmp_path, [row])
    assert _where(out) == {"R1": "customer_requests"}


def test_expansion_with_an_open_opportunity_is_an_existing_conversation(tmp_path):
    opps = [["A-0001", "Closed Won", "2025-05-01", ""], ["A-0001", "Open", "2027-03-01", ""]]
    out = _customer(
        tmp_path, [_live("R1", "alice@a-0001.example", topic="Inquire about enterprise pricing")], opps=opps
    )
    assert _where(out) == {"R1": "existing_conversations"}


def test_expansion_with_no_ae_uses_round_robin(tmp_path):
    out = _customer(tmp_path, [_live("R1", "alice@a-0001.example", topic="Inquire about enterprise pricing")], owner="")
    assert _where(out) == {"R1": "routed"}
    routed = _read(out, "routed.csv")[0]
    assert routed["owner_id"] in ("AE-1", "AE-2", "AE-3") and "round robin" in routed["reason"]
    assert _read(out, "mock_messages.csv")[0]["label"] == "Expansion"
    assert [a["owner_id"] for a in _read(out, "alerts.csv")] == [routed["owner_id"]]


def test_expansion_is_only_for_enterprise_customers(tmp_path):
    out = _route(
        tmp_path,
        _data(tmp_path, _base()),
        [_live("R1", "alice@a-0001.example", topic="Inquire about enterprise pricing")],
    )
    assert _where(out) == {"R1": "routed"} and _read(out, "mock_messages.csv")[0]["label"] == ""
    (alert,) = _read(out, "alerts.csv")  # a sellable account's SCIM still alerts, not as an expansion
    assert "xpansion" not in alert["reason"] + alert["stated_needs"]


# --- Support, and requests that already have an owner but nobody assigned -------------------------------------


@pytest.mark.parametrize(
    "opps",
    [[["A-0001", "Open", "2027-01-29", ""]], [["A-0001", "Closed Won", "2025-05-01", ""]], []],
    ids=["open opportunity", "enterprise customer", "sellable"],
)
def test_a_support_request_goes_to_support_whatever_the_status(tmp_path, opps):
    row = _live("R1", "alice@a-0001.example", need="Other", other="Our support ticket about a crash")
    out = _route(tmp_path, _data(tmp_path, _base(), opps=opps), [row])
    assert _where(out) == {"R1": "support"}


def _owner_missing(out: Path, *ids: str) -> str:
    """Nobody was alerted or messaged, and RevOps has one row naming every request; returns its detail."""
    assert _read(out, "alerts.csv") == [] and _read(out, "mock_messages.csv") == [] and _read(out, "routed.csv") == []
    (row,) = _read(out, "inbound_review.csv")
    assert (row["request_id"], row["reason_code"]) == (";".join(ids), "alert_owner_missing")
    assert row["candidate_accounts"] == "A-0001"
    return row["detail"]


def test_an_existing_conversation_with_no_ae_goes_to_revops_too(tmp_path):
    data = Data().account("A-0001", owner="").contact("C-1", "A-0001", "alice@a-0001.example")
    out = _route(
        tmp_path,
        _data(tmp_path, data, opps=[["A-0001", "Open", "2027-01-29", ""]]),
        [_live("R1", "alice@a-0001.example"), _live("R2", "alice@a-0001.example", need="MDM")],
    )
    assert _where(out) == {"R1": "existing_conversations", "R2": "existing_conversations"}
    row = _read(out, "existing_conversations.csv")[0]
    assert row["owner_id"] == "" and row["detail"].endswith("RevOps review (alert_owner_missing)")
    assert "no Sales assignment" in _owner_missing(out, "R1", "R2")  # one row; no round robin


def test_an_existing_conversation_with_two_aes_picks_neither(tmp_path):
    data = _base().assign("A-0001", "AE-2", 50)
    folder = _data(tmp_path, data, opps=[["A-0001", "Open", "2027-01-29", ""]])
    out = _route(tmp_path, folder, [_live("R1", "alice@a-0001.example")])
    assert _where(out) == {"R1": "existing_conversations"}
    assert "2 Sales owners on 2026-12-15 (AE-1, AE-2)" in _owner_missing(out, "R1")


def test_a_customer_request_with_two_csms_picks_neither(tmp_path):
    data = _base().assign("A-0001", "CSM-1", 200, role="cs").assign("A-0001", "CSM-2", 20, role="cs")
    data.rows["owners.csv"].append(["CSM-2", "cs", ""])
    folder = _data(tmp_path, data, opps=[["A-0001", "Closed Won", "2025-05-01", ""]])
    out = _route(tmp_path, folder, [_live("R1", "alice@a-0001.example")])
    assert _where(out) == {"R1": "customer_requests"}
    assert "2 current CSMs on 2026-12-15 (CSM-1, CSM-2)" in _owner_missing(out, "R1")


def test_a_customer_request_with_no_csm_goes_to_revops_not_the_ae(tmp_path):
    folder = _data(tmp_path, _base(), opps=[["A-0001", "Closed Won", "2025-05-01", ""]])
    out = _route(tmp_path, folder, [_live("R1", "alice@a-0001.example")])
    row = _read(out, "customer_requests.csv")[0]
    assert (row["cs_owner_id"], row["owner_id"]) == ("", "AE-1")
    assert "no current CSM on 2026-12-15" in _owner_missing(out, "R1")


def test_an_open_opportunity_alerts_on_an_unlisted_other_in_its_own_words(tmp_path):
    """Needs that would go to RevOps, or make no alert, on any other account: an unclear Other, an unlisted need."""
    rows = [
        _live("R1", "alice@a-0001.example", need="Other", other="Can someone walk me through our account?"),
        _live("R2", "alice@a-0001.example", need="Dark mode"),
    ]
    out = _route(tmp_path, _data(tmp_path, _base(), opps=[["A-0001", "Open", "2027-01-29", ""]]), rows)
    assert _where(out) == {"R1": "existing_conversations", "R2": "existing_conversations"}
    (alert,) = _read(out, "alerts.csv")  # two requests on one opportunity: one alert naming both
    assert (alert["owner_id"], alert["request_ids"]) == ("AE-1", "R1;R2")
    assert alert["reason"] == (
        "requests on A-0001 (SMB), open opportunity, expected close 2027-01-29: Can someone walk me through our "
        "account? (2026-12-14; R1); Dark mode (2026-12-14; R2)"
    )
    assert "Other" not in alert["reason"] + alert["stated_needs"]
    assert [(m["request_id"], m["owner_id"]) for m in _read(out, "mock_messages.csv")] == [
        ("R1", "AE-1"),
        ("R2", "AE-1"),
    ]


def test_an_open_opportunity_alerts_on_a_need_its_segment_does_not(tmp_path):
    def no_needs(v2):
        for g in v2["segments"]:
            g["stated_need_alerts"] = ["MDM"]

    config = _config_file(tmp_path / "cfg", no_needs)
    folder = _data(tmp_path, _base(), opps=[["A-0001", "Open", "2027-01-29", ""]])
    out = _route(tmp_path, folder, [_live("R1", "alice@a-0001.example", need="SCIM")], config=config)
    assert [a["request_ids"] for a in _read(out, "alerts.csv")] == ["R1"]


@pytest.mark.parametrize(("picked", "shown"), [("", "not given"), ("Demo request", "Demo request")])
def test_a_blank_request_type_is_shown_as_not_given(tmp_path, capsys, picked, shown):
    """No need and no details either: the alert gives what was picked on the form, or says no need was given."""
    row = ["R1", _day(1), "alice@a-0001.example", picked, "", "", "", "", ""]
    folder = _data(tmp_path, _base(), opps=[["A-0001", "Open", "2027-01-29", ""]])
    out = _route(tmp_path, folder, [row], header=inbound.MULTI_PAGE_COLUMNS)
    (alert,) = _read(out, "alerts.csv")
    assert alert["stated_needs"] == f"{picked or 'no need given'} (2026-12-14)"
    assert "\nNeed: not given (stated-need alert)\n" in _read(out, "mock_messages.csv")[0]["message"]
    capsys.readouterr()
    assert show.main(["outcomes", "--inbound", str(out)]) == 0
    printed = capsys.readouterr().out
    assert re.search(r"^  R1 .* AE-1 +open opportunity +stated-need alert$", printed, flags=re.M), printed
    assert "1 requests: 1 to an AE. 1 of them made an alert: 1 to an AE, 0 to a CSM." in printed
    assert show.main(["to-csm", "--inbound", str(out)]) == 0
    assert capsys.readouterr().out == "  (none)\n"  # it went to an AE, not elsewhere
    args = ["table", str(out / "existing_conversations.csv"), "--request-types", str(out)]
    assert show.main([*args, "--cols", "request_id,request_type"]) == 0
    assert re.search(rf"^  R1 +{shown}$", capsys.readouterr().out, flags=re.M)


def test_the_csm_table_shows_a_blank_request_type_as_not_given(tmp_path, capsys):
    data = _base().assign("A-0001", "CSM-1", 200, role="cs")
    folder = _data(tmp_path, data, opps=[["A-0001", "Closed Won", "2025-05-01", ""]])
    row = ["R1", _day(1), "alice@a-0001.example", "", "", "", "", "", ""]
    out = _route(tmp_path, folder, [row], header=inbound.MULTI_PAGE_COLUMNS)
    capsys.readouterr()
    assert show.main(["to-csm", "--inbound", str(out)]) == 0
    printed = capsys.readouterr().out
    assert re.search(r"^  R1 +Account A-0001 +not given +CSM-1 \(CSM\) .* CSM alert$", printed, flags=re.M), printed


def test_an_open_opportunity_with_no_single_ae_is_not_counted_as_sent_to_an_ae(tmp_path, capsys):
    data = Data().account("A-0001", owner="").contact("C-1", "A-0001", "alice@a-0001.example")
    folder = _data(tmp_path, data, opps=[["A-0001", "Open", "2027-01-29", ""]])
    out = _route(tmp_path, folder, [_live("R1", "alice@a-0001.example")])
    _owner_missing(out, "R1")  # the demo's RevOps table shows this row
    capsys.readouterr()
    assert show.main(["outcomes", "--inbound", str(out)]) == 0
    printed = capsys.readouterr().out
    assert re.search(r"^  R1 .* No single current AE +open opportunity +no alert$", printed, flags=re.M), printed
    assert "1 requests: 1 with no single current AE. 0 of them made an alert" in printed


def test_a_customer_request_with_no_owners_has_blank_owners(tmp_path):
    data = Data().account("A-0001", owner="").contact("C-1", "A-0001", "alice@a-0001.example")
    out = _route(
        tmp_path,
        _data(tmp_path, data, opps=[["A-0001", "Closed Won", "2025-05-01", ""]]),
        [_live("R1", "alice@a-0001.example")],
    )
    row = _read(out, "customer_requests.csv")[0]
    assert (row["cs_owner_id"], row["owner_id"]) == ("", "")
    _owner_missing(out, "R1")


# --- display only: the form, the lookup, the plans ---------------------------------------------------------------


def _plans_data(tmp_path: Path) -> Path:
    """Three domains, one per plan mix, plus a domain nobody signed up on."""
    data = Data()
    for aid in ("A-0001", "A-0002", "A-0003", "A-0004"):
        data.account(aid, owner="AE-1")
    plans = []
    mixes = {
        "A-0001": ["Growth Full"] * 3,
        "A-0002": ["Growth Limited", "Free", "Free"],
        "A-0003": ["Pro"] + ["Free"] * 4,
    }
    n = 0
    for aid, mix in mixes.items():
        for plan in mix:
            n += 1
            data.contact(f"C-{n}", aid, f"user{n}@{aid.lower()}.example")
            plans.append([f"C-{n}", plan])
    return _data(tmp_path, data, plans=plans)


def test_each_plan_mix_is_shown_in_the_config_order(tmp_path):
    rows = [
        _live("R1", "user1@a-0001.example"),
        _live("R2", "user4@a-0002.example"),
        _live("R3", "user7@a-0003.example"),
        _live("R4", "new@a-0004.example"),  # a domain match on an account with nobody signed up
        _live("R5", "someone@gmail.com"),
        _live("R6", "bad@@a-0001.example"),
    ]
    got = {rid: r["plans_on_domain"] for rid, r in _context(_route(tmp_path, _plans_data(tmp_path), rows)).items()}
    assert got == {
        "R1": "Growth Full - 3 users",
        "R2": "Growth Limited - 1 user, Free - 2 users",
        "R3": "Pro - 1 user, Free - 4 users",
        "R4": "none",
        "R5": "not available",
        "R6": "not available",
    }


def test_missing_enrichment_shows_not_found_and_no_file_shows_not_looked_up(tmp_path):
    enrichment = _write_csv(
        tmp_path / "enr" / "enrichment.csv",
        ctx.ENRICHMENT_COLUMNS,
        [["R1", "CISO", "Security", "Software", "Spain", "https://linkedin.example/in/a", "https://a-0001.example"]],
    )
    rows = [_live("R1", "alice@a-0001.example"), _live("R2", "alice@a-0001.example")]
    found = _context(_route(tmp_path / "a", _data(tmp_path / "a", _base()), rows, enrichment=enrichment))
    assert (found["R1"]["lookup"], found["R1"]["job_title"], found["R2"]["lookup"]) == ("found", "CISO", "not found")
    none = _context(_route(tmp_path / "b", _data(tmp_path / "b", _base()), rows))
    assert {r["lookup"] for r in none.values()} == {"not looked up"}
    message = _read(tmp_path / "a" / "out", "mock_messages.csv")
    assert "https://linkedin.example/in/a" in message[0]["message"]


def test_a_form_size_that_disagrees_with_the_count_shows_both(tmp_path):
    row = _live("R1", "alice@a-0001.example", size="500-2499")  # the helper's accounts have 400 employees
    got = _context(_route(tmp_path, _data(tmp_path, _base()), [row]))["R1"]
    assert (got["company_size"], got["company_size_check"]) == ("500-2499", "differs: 400 employees in our data")


def test_every_request_header_still_loads(tmp_path):
    for i, (header, row) in enumerate(
        [
            (inbound.REQUEST_COLUMNS, ["R1", _day(1), "alice@a-0001.example", "", "SCIM"]),
            (inbound.FORM_COLUMNS, ["R1", _day(1), "alice@a-0001.example", "", "Pat", "CISO", "IT", "SCIM", ""]),
            (LIVE, _live("R1", "alice@a-0001.example")),
        ]
    ):
        out = _route(tmp_path / str(i), _data(tmp_path / str(i), _base()), [row], header=header)
        assert _where(out) == {"R1": "routed"}
    older = _context(tmp_path / "1" / "out")["R1"]
    assert (older["lookup"], older["job_title"]) == ("from the request", "CISO")


ROUTING_FILES = [
    "routed.csv",
    "inbound_review.csv",
    "alerts.csv",
    "support.csv",
    "existing_conversations.csv",
    "customer_requests.csv",
    "self_serve.csv",
]


@pytest.fixture(scope="module")
def demo_data(tmp_path_factory):
    folder = tmp_path_factory.mktemp("demo") / "data"
    assert main(["generate-v2-data", "--demo", "--out", str(folder), "--config", str(REPO_CONFIG)]) == 0
    return folder


NEW_COMPANY_REQUESTS = {"D16"}  # unknownco.example: no account claims it (a new company since 2026-12-31)


def _strip_display(src: Path, dst: Path) -> Path:
    """The demo requests with the display-only form fields blanked (help_topic and anything_else stay: they can
    change routing, but only for an Enterprise customer; requester_name stays: it is written to the outcome files).
    company_size stays on a new company's request: since 2026-12-31 it sets a new company's segment."""
    with src.open(newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for key in ("company_size", "number_of_users", "role"):  # requester_name is in support.csv and the rest
            if not (key == "company_size" and r["request_id"] in NEW_COMPANY_REQUESTS):
                r[key] = ""
    return _write_csv(dst, LIVE, [[r[k] for k in LIVE] for r in rows])


def test_display_fields_change_no_routing_or_alert(tmp_path, demo_data):
    """With and without the plans file, the lookup and the display-only form fields: the same routing, the same
    alerts, the same review and the same high-fit alerts."""
    bare = tmp_path / "bare-data"
    shutil.copytree(demo_data, bare)
    (bare / PLANS).unlink()
    runs = {}
    for name, data, requests, enrichment in (
        ("full", demo_data, DEMO_REQUESTS, DEMO_ENRICHMENT),
        ("bare", bare, _strip_display(DEMO_REQUESTS, tmp_path / "bare-req" / "requests.csv"), None),
    ):
        out = tmp_path / name
        args = ["route-inbound-v2", "--data", str(data), "--requests", str(requests), "--as-of", AS_OF.isoformat()]
        args += ["--enrichment", str(enrichment)] if enrichment else []
        assert main([*args, "--out", str(out / "inbound"), "--config", str(REPO_CONFIG)]) == 0
        assert (
            main(["evaluate-v2", "--data", str(data), "--out", str(out / "evaluate"), "--config", str(REPO_CONFIG)])
            == 0
        )
        high_fit = ["high-fit-alerts-v2", "--data", str(data), "--inbound", str(out / "inbound")]
        assert main([*high_fit, "--out", str(out / "high-fit"), "--config", str(REPO_CONFIG)]) == 0
        runs[name] = out
    for name in ROUTING_FILES:
        assert (runs["full"] / "inbound" / name).read_bytes() == (runs["bare"] / "inbound" / name).read_bytes(), name
    for name in ("alerts.csv", "review_queue.csv"):
        assert (runs["full"] / "evaluate" / name).read_bytes() == (runs["bare"] / "evaluate" / name).read_bytes()
    for name in ("high_fit_alerts.csv", "not_alerted.csv"):
        assert (runs["full"] / "high-fit" / name).read_bytes() == (runs["bare"] / "high-fit" / name).read_bytes()
    full = {m["request_id"]: m["owner_id"] for m in _read(runs["full"] / "inbound", "mock_messages.csv")}
    bare_ = {m["request_id"]: m["owner_id"] for m in _read(runs["bare"] / "inbound", "mock_messages.csv")}
    assert full == bare_  # the same messages to the same AEs; only their context lines differ


def test_the_demo_opportunities_set_each_status(demo_data):
    rows = _read(demo_data, OPPS)
    assert {(r["account_id"], r["outcome"], r["close_date"], r["loss_reason"]) for r in rows} >= {
        ("A-2002", "Open", "2027-01-29", ""),
        ("A-2004", "Closed Won", "2026-03-16", ""),
        ("A-0004", "Closed Lost", "2026-08-14", "Budget"),
    }
    crm = {r["account_id"]: r["signed_date"] for r in _read(demo_data, "mock_salesforce_accounts.csv")}
    dunlin_won = next(r["close_date"] for r in rows if r["account_id"] == "A-0003")
    assert crm["A-0003"] == dunlin_won and crm["A-2004"] == "2026-03-16" and crm["A-0002"] == ""
    oak = sorted((r["close_date"], r["loss_reason"]) for r in rows if r["account_id"] == "A-2006")
    assert len(oak) == 2 and oak[0][1] != oak[1][1]
    cs = {(r["account_id"], r["owner_id"]) for r in _read(demo_data, "owner_assignments.csv") if r["role"] == "cs"}
    assert ("A-2004", "CSM-1") in cs and ("A-0002", "CSM-1") not in cs


@pytest.mark.parametrize(
    ("config", "code", "words"),
    [(ADOPTION_CONFIG, "adoption_alert_held", "adoption"), (REPO_CONFIG, "signal_alert_held", "high-intent")],
)
def test_the_secondary_alert_is_held_for_open_and_enterprise_accounts(tmp_path, demo_data, config, code, words):
    """The adoption alert (off by default since 2026-12-31) and the meaningful signal are held the same way."""
    out = tmp_path / "evaluate"
    requests = ["--requests", str(DEMO_REQUESTS.parents[1] / "v2_requests_10" / "requests.csv")]
    args = ["evaluate-v2", "--data", str(demo_data), *requests, "--out", str(out), "--config", str(config)]
    assert main(args) == 0
    alerted = {a["account_id"] for a in _read(out, "alerts.csv")}
    extra = {"A-2043", "A-2070", "A-2078"}  # adoption_spread, champion_move and usage_dip (2026-12-31)
    assert alerted == {"A-0001", "A-2001", "A-2003", "A-2005", "A-2006", "A-2007"} | extra
    held = {r["subject"]: r["detail"] for r in _read(out, "review_queue.csv") if r["reason_code"] == code}
    assert held["A-2002"].startswith(f"{words} alert held, not routed (open opportunity)")
    assert held["A-2004"].startswith(f"{words} alert held, not routed (Enterprise customer)")


def test_no_high_fit_alert_for_open_and_enterprise_accounts_with_a_new_high_fit_contact(tmp_path, demo_data):
    data = Path(shutil.copytree(demo_data, tmp_path / "data"))
    rows = _read(data, "contacts.csv")
    for i, aid in enumerate(("A-2002", "A-2004")):  # Kestrel and Maple, each with a VP who signed up today
        rows.append(dict.fromkeys(rows[0], "") | {"contact_id": f"C-N{i}", "account_id": aid})
        rows[-1] |= {"email": f"vp@new{i}.example", "title": "VP Operations", "signup_date": _day(0)}
    _write_csv(data / "contacts.csv", list(rows[0]), [list(r.values()) for r in rows])
    demo_data = data
    for name in ("contact_plans.csv", "workspaces.csv", "workspace_admins.csv", "click_events.csv"):
        (data / name).unlink()  # one row per contact there; not needed here
    out = tmp_path / "high-fit"
    args = ["high-fit-alerts-v2", "--data", str(demo_data), "--out", str(out), "--config", str(REPO_CONFIG)]
    assert main(args) == 0
    left = {r["account_id"]: r["reason"].split(";") for r in _read(out, "not_alerted.csv")}
    assert not {"A-2002", "A-2004"} & {r["account_id"] for r in _read(out, "high_fit_alerts.csv")}
    assert "open_opportunity" in left["A-2002"] and "enterprise_customer" in left["A-2004"]
    assert "A-0003" not in left  # Dunlin has no sign-up today: reasons are named only for accounts with one


def test_the_demo_plans_follow_the_users_list(demo_data):
    contacts = {c["contact_id"]: c["email"].lower().rpartition("@")[2] for c in _read(demo_data, "contacts.csv")}
    by_domain: dict[str, set[str]] = {}
    for r in _read(demo_data, PLANS):
        by_domain.setdefault(contacts[r["contact_id"]], set()).add(r["plan"])
    assert by_domain["dunlin.example"] == by_domain["maple.example"] == {"Enterprise"}
    assert by_domain["birch.example"] == {"Growth Full"}
    assert by_domain["elm.example"] == {"Pro", "Free"}
    assert by_domain["violet.example"] == {"Growth Limited", "Free"}
    others = {d for d, plans in by_domain.items() if "Enterprise" in plans}
    assert others == {"dunlin.example", "maple.example"}  # no other domain has Enterprise


def test_data_without_demo_has_no_opportunities_or_plans(tmp_path):
    folder = tmp_path / "base"
    assert main(["generate-v2-data", "--out", str(folder), "--config", str(REPO_CONFIG)]) == 0
    assert sorted(p.name for p in folder.iterdir()) == sorted(gen.FILES)
