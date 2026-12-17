"""Tests for the four product-signal alerts and their ranking (``pql-scorer alerts``)."""

from __future__ import annotations

import copy
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from pql_scorer import alerts_data
from pql_scorer.alerts import (
    Company,
    evaluate,
    format_report,
    load_alert_settings,
    load_companies,
    parse_alert_settings,
    write_alerts,
)
from pql_scorer.cli import main
from pql_scorer.config import ConfigError

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
AS_OF = date(2026, 12, 15)


@pytest.fixture(scope="module")
def settings():
    return load_alert_settings(REPO_CONFIG)


@pytest.fixture(scope="module")
def demo(tmp_path_factory, settings):
    out = tmp_path_factory.mktemp("alerts")
    alerts_data.generate(out)
    return evaluate(load_companies(out, settings), settings)


def _by_domain(result):
    return {r.domain: r for bucket in (result.named, result.ae_queue, result.self_serve) for r in bucket}


# --- hand-built companies ----------------------------------------------------------


def _user(uid, dept="engineering", title="Engineer", plan="free", paid_by="none", signup_days_ago=200):
    return {
        "user_id": uid,
        "email": f"{uid}@co.example",
        "department": dept,
        "title": title,
        "plan": plan,
        "paid_by": paid_by,
        "workspace_id": "w1",
        "signup_date": AS_OF - timedelta(days=signup_days_ago),
    }


def _active(uid, days, app="slack", product="flow", words=1000):
    """Usage on ``days`` distinct days, counting back from AS_OF."""
    return [
        {"user_id": uid, "date": AS_OF - timedelta(days=i), "product": product, "app": app, "words_dictated": words}
        for i in range(days)
    ]


def _company(n_daily=0, dept="engineering", employees=500, named_ae="", n_weekly=0, **kwargs):
    c = Company("co.example", "Co", employees, named_ae)
    for i in range(n_daily):
        c.users.append(_user(f"d{i}", dept))
        c.usage += _active(f"d{i}", 10)
    for i in range(n_weekly):
        c.users.append(_user(f"w{i}", dept))
        c.usage += _active(f"w{i}", 4)
    for key, value in kwargs.items():
        setattr(c, key, value)
    return c


def _run(settings, *companies):
    return evaluate({c.domain if i == 0 else f"{i}.example": c for i, c in enumerate(companies)}, settings, AS_OF)


# --- the four alerts ------------------------------------------------------------------


def test_daily_means_ten_of_fourteen_days(settings):
    assert settings.daily_min_days == 10
    c = _company(n_daily=15)
    c.usage = [u for u in c.usage if not (u["user_id"] == "d0" and u["date"] == AS_OF)]  # d0 now has 9 days
    assert _run(settings, c).ae_queue == []
    assert _run(settings, _company(n_daily=15)).ae_queue[0].alerts == ["team_adoption"]


def test_weekly_users_never_fire_team_adoption(settings):
    assert _run(settings, _company(n_weekly=40)).ae_queue == []


def test_team_adoption_needs_fifteen_on_one_team(settings):
    c = _company(n_daily=14)
    for i in range(14):  # 14 more daily users on another team: 28 daily, 14 per team, 5.6% of 500
        c.users.append(_user(f"s{i}", "sales"))
        c.usage += _active(f"s{i}", 10)
    assert _run(settings, c).ae_queue == []
    c.users.append(_user("d99", "engineering"))
    c.usage += _active("d99", 10)
    r = _run(settings, c).ae_queue[0]
    assert r.alert_facts["team_adoption"] == "15 daily users on Engineering"


def test_small_company_rule_and_penetration_rule(settings):
    small = _company(n_daily=15, employees=99, dept="sales")
    for i, u in enumerate(small.users):  # spread over teams so no single team reaches 15
        u["department"] = ("sales", "finance", "operations")[i % 3]
    r = _run(settings, small).ae_queue[0]
    assert r.alert_facts["team_adoption"].startswith("15 daily users company-wide")

    pen = _company(n_daily=12, employees=120)
    assert _run(settings, pen).ae_queue[0].alert_facts["team_adoption"].startswith("10% of employees daily")
    assert _run(settings, _company(n_daily=11, employees=120)).ae_queue == []


def test_under_fifty_employees_goes_self_serve(settings):
    result = _run(settings, _company(n_daily=15, employees=49))
    assert result.ae_queue == [] and len(result.self_serve) == 1
    assert "lifecycle" in result.self_serve[0].reason
    assert _run(settings, _company(n_daily=15, employees=50)).self_serve == []


def test_consolidation(settings):
    ws = [
        {"workspace_id": "w1", "plan": "pro", "billing_owner": "a@co.example", "created_date": AS_OF},
        {"workspace_id": "w2", "plan": "team", "billing_owner": "b@co.example", "created_date": AS_OF},
    ]
    c = _company(n_daily=2, workspaces=copy.deepcopy(ws))
    assert _run(settings, c).ae_queue[0].alerts == ["consolidation"]
    c = _company(n_daily=2, workspaces=copy.deepcopy(ws[:1]))
    assert _run(settings, c).ae_queue == []
    with_company_plan = copy.deepcopy(ws) + [{"plan": "enterprise", "billing_owner": "", "created_date": AS_OF}]
    assert _run(settings, _company(n_daily=2, workspaces=with_company_plan)).ae_queue == []


def test_security_interest_counts_only_recent_security_events(settings):
    recent = [{"date": AS_OF - timedelta(days=2), "event": "scim_page"}]
    r = _run(settings, _company(n_daily=1, web_events=recent)).ae_queue[0]
    assert r.alerts == ["security_interest"]
    assert "SCIM page" in r.reason and "security pack" in r.reason
    old = [{"date": AS_OF - timedelta(days=20), "event": "scim_page"}]
    assert _run(settings, _company(n_daily=1, web_events=old)).ae_queue == []
    pricing = [{"date": AS_OF, "event": "pricing_page"}]
    assert _run(settings, _company(n_daily=1, web_events=pricing)).ae_queue == []


def test_explicit_request_goes_to_a_person_not_an_alert(settings):
    result = _run(settings, _company(n_daily=1, web_events=[{"date": AS_OF, "event": "talk_to_sales"}]))
    assert result.requests == [("Co", "co.example", "talk to sales")]
    assert not result.ae_queue and not result.named


def test_named_account_fires_on_any_new_signup_and_goes_to_its_ae(settings):
    c = _company(n_weekly=1, named_ae="Riley Park")
    assert _run(settings, c).named == []
    c.users.append(_user("new", "ai_ml", "Head of AI", signup_days_ago=2))
    r = _run(settings, c).named[0]
    assert r.owner == "Riley Park" and r.alerts == ["named_account"]
    assert "Head of AI signed up" in r.reason


# --- ranking ----------------------------------------------------------------------------


def test_ranking_factors_order_but_never_create_alerts(settings):
    # Lots of self-paid Pro users and work apps, but under every threshold: no alert.
    c = _company(n_daily=5)
    for u in c.users:
        u["plan"], u["paid_by"] = "pro", "self"
    assert _run(settings, c).ae_queue == []


def test_work_apps_both_products_and_self_paid_rank_higher(settings):
    weak = _company(n_daily=15, dept="marketing")
    for u in weak.usage:
        u["app"] = "messages"
    strong = _company(n_daily=15)
    strong.domain = "strong.example"
    strong.users[0]["plan"], strong.users[0]["paid_by"] = "pro", "self"
    strong.usage += _active("d1", 5, app="zoom", product="notetaker", words=0)
    result = evaluate({"weak.example": weak, "strong.example": strong}, settings, AS_OF)
    assert [r.domain for r in result.ae_queue] == ["strong.example", "co.example"]
    assert "mostly personal apps" in result.ae_queue[1].reason


def test_weights_must_add_up_to_one():
    raw = yaml.safe_load(REPO_CONFIG.read_text())
    raw["alerts"]["ranking_weights"]["daily_habit"] = 0.9
    with pytest.raises(ConfigError, match="add up to 1"):
        parse_alert_settings(raw)
    del raw["alerts"]
    with pytest.raises(ConfigError, match="missing the alerts block"):
        parse_alert_settings(raw)


# --- the scripted demo data ---------------------------------------------------------------


def test_generator_is_deterministic(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    alerts_data.generate(a)
    alerts_data.generate(b)
    for name in ("accounts.csv", "users.csv", "usage.csv", "workspaces.csv", "web_events.csv"):
        assert (a / name).read_bytes() == (b / name).read_bytes()


EXPECTED = {
    "acme.example": ("named_ae", ["named_account", "team_adoption"]),
    "wren-capital.example": ("named_ae", ["named_account"]),
    "kestrel-analytics.example": ("ae_queue", ["team_adoption"]),
    "juniper-media.example": ("ae_queue", ["team_adoption"]),
    "cobalt-systems.example": ("ae_queue", ["team_adoption"]),
    "summit-research.example": ("ae_queue", ["team_adoption"]),
    "umbrella-health.example": ("ae_queue", ["consolidation"]),
    "globex.example": ("ae_queue", ["security_interest"]),
    "initech.example": ("ae_queue", ["consolidation", "security_interest"]),
    "pebble-dental.example": ("self_serve", ["team_adoption"]),
}


def test_every_scripted_company_lands_where_the_deck_says(demo):
    got = {d: (r.route, r.alerts) for d, r in _by_domain(demo).items()}
    assert got == EXPECTED  # filler, Lantern Legal (weekly) and Harbor Logistics (a request) fire nothing
    assert demo.requests == [("Harbor Logistics", "harbor-logistics.example", "talk to sales")]


def test_same_threshold_different_rank(demo):
    order = [r.domain for r in demo.ae_queue]
    assert order.index("kestrel-analytics.example") < order.index("juniper-media.example")
    assert order[0] == "kestrel-analytics.example"


def test_every_reason_is_one_line_with_a_next_step(demo):
    for r in _by_domain(demo).values():
        assert "\n" not in r.reason and "Next: " in r.reason
    acme = _by_domain(demo)["acme.example"]
    assert "18 daily users on Engineering" in acme.reason and "Head of AI" in acme.reason


def test_report_and_run_file(demo, tmp_path):
    text = format_report(demo)
    assert "Kestrel Analytics" in text and "Lantern Legal" not in text
    path = write_alerts(demo, tmp_path)
    lines = path.read_text().splitlines()
    assert len(lines) == 1 + len(EXPECTED)


def test_cli_end_to_end(tmp_path, capsys):
    data = tmp_path / "data"
    assert main(["generate-alerts-data", "--out", str(data)]) == 0
    code = main(["alerts", "--data", str(data), "--config", str(REPO_CONFIG), "--runs", str(tmp_path / "runs")])
    assert code == 0
    assert "AE queue, ranked" in capsys.readouterr().out
    assert main(["alerts", "--data", str(tmp_path / "missing"), "--config", str(REPO_CONFIG)]) == 2
