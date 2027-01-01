"""v2 settings: the placeholder values, segment validation, the one segment lookup, and size boundaries."""

from __future__ import annotations

import copy
import re
from datetime import date
from fractions import Fraction
from pathlib import Path

import pytest
import yaml

from pql_scorer.alerts import load_alert_settings
from pql_scorer.config import ConfigError, load_config
from pql_scorer.v2.settings import (
    SIZE_INVALID,
    SIZE_MISSING,
    SIZE_OK,
    classify_employee_count,
    hot_threshold,
    load_v2_settings,
    parse_v2_settings,
    segment_for,
)

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
RAW = yaml.safe_load(REPO_CONFIG.read_text())
SRC = Path(__file__).resolve().parents[1] / "src" / "pql_scorer" / "v2"
ALERT_NEEDS = [
    "SCIM",
    "Audit logs",
    "MDM",
    "Enforced data policy",
    "PO or invoice terms",
    "App blocking",
    "Named-member usage",
]


@pytest.fixture(scope="module")
def settings():
    return load_v2_settings(REPO_CONFIG)


def _raw(**v2_overrides):
    raw = copy.deepcopy(RAW)
    raw["v2"].update(v2_overrides)
    return raw


def _edit(change):
    """The repo config with ``change(v2_block)`` applied: how every rule test changes rules, by config only."""
    raw = copy.deepcopy(RAW)
    change(raw["v2"])
    return raw


def _seg(v2: dict, label: str) -> dict:
    return next(s for s in v2["segments"] if s["label"] == label)


def test_repo_config_holds_the_placeholders(settings):
    # These are prototype placeholders, not facts; this test pins them so a change is deliberate.
    assert settings.as_of == date(2026, 12, 15)
    assert settings.active_window_days == 14  # inclusive window ending on as_of, same as v1
    assert settings.daily_active_min_days == 10  # same as v1's 5 days a week over 14 days
    assert settings.wow_interval_days == 7
    assert settings.history_days == 14
    assert settings.adoption_alert is False  # the daily-use alert is off since 2026-12-31 (the user's decision)
    titles = (
        "chief",
        "vp",
        "vice president",
        "svp",
        "evp",
        "ceo",
        "cfo",
        "cio",
        "ciso",
        "coo",
        "cro",
        "cto",
        "head",
        "director",
        "it",
        "procurement",
        "security",
    )
    assert settings.high_fit_titles == titles  # lower-cased; whole words
    assert "gmail.com" in settings.personal_domains
    # Segments (2026-12-29): every alert rule belongs to one. All four start with the same values.
    assert [(g.label, g.min_employees, g.max_employees) for g in settings.segments] == [
        ("SMB", 1, 499),  # cutoffs since 2026-12-29: the Talk to Sales form's sizes (still an assumption)
        ("MM", 500, 2499),
        ("Enterprise", 2500, 9999),
        ("Strategic", 10000, None),
    ]
    for g in settings.segments:
        r = g.rules
        assert (r.label, r.share, r.floor, r.cap) == (g.label, Fraction(1, 5), 50, 1000)
        assert r.min_wow_growth == pytest.approx(0.20)
        assert r.stated_need_alerts == tuple(ALERT_NEEDS)
        assert r.high_fit_share == Fraction(1, 5)  # high-fit: the top 20% of the segment by employees
        assert r.account_signups is (g.label in ("SMB", "MM"))  # the upper market alerts on contacts only
        assert (r.click_window_days, r.min_workspaces, r.min_active_people) == (14, 2, 3)  # high-intent signals
        assert (r.spread_window_days, r.min_new_people, r.move_window_days) == (14, 3, 14)
        assert (r.min_drop, r.dip_min_people) == (Fraction(3, 10), 5)
        assert r.click_features == ("SCIM", "Audit logs", "MDM", "Usage by person")
    inv = settings.invalid_count_rules  # no segment: the cap, today's growth and every listed need
    assert (inv.label, inv.share, inv.floor, inv.cap) == (None, None, None, 1000)
    assert inv.min_wow_growth == pytest.approx(0.20)
    assert inv.stated_need_alerts == tuple(ALERT_NEEDS)
    assert inv.high_fit_share is None  # an invalid count is in no segment, so never a high-fit account
    assert (settings.small_org_segment, settings.small_org_under) == ("SMB", 100)
    assert settings.request_types == (
        "Demo request",
        "Security feature request",
        "Pricing",
        "Support",
        "Something else",
    )
    assert settings.missing_employee_segment == "SMB"  # placeholder default for a blank count
    assert settings.stated_need_list == (*ALERT_NEEDS, "Other")
    assert settings.stated_need_other == "Other"


def test_v2_daily_rule_matches_v1_placeholder(settings):
    v1 = load_alert_settings(REPO_CONFIG)
    assert (settings.active_window_days, settings.daily_active_min_days) == (v1.window_days, v1.daily_min_days)


def test_v2_block_leaves_v1_config_loading_alone():
    load_config(REPO_CONFIG)  # v1 scoring config still parses with the v2 block present
    load_alert_settings(REPO_CONFIG)


def test_no_segment_name_is_hard_coded_in_the_rule_code(settings):
    # Rules come from the account's segment in config, never from a label written into the code.
    labels = [g.label for g in settings.segments]
    for name in ("settings.py", "evaluate.py", "inbound.py"):
        text = (SRC / name).read_text()
        for label in labels:
            assert not re.search(rf"[\"']{re.escape(label)}[\"']", text), (name, label)


# --- the one lookup: segment_for --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "band"),
    [
        (1, "SMB"),
        ("249", "SMB"),  # the old SMB/MM edge (until 2026-12-29) is now inside SMB
        ("250", "SMB"),
        (" 400 ", "SMB"),
        ("499", "SMB"),
        ("500", "MM"),
        ("999", "MM"),  # the old MM/Enterprise edge is now inside MM
        ("1000", "MM"),
        ("2499", "MM"),
        ("2500", "Enterprise"),
        ("9999", "Enterprise"),
        ("10000", "Strategic"),
        (250_000, "Strategic"),
    ],
)
def test_band_boundaries(settings, value, band):
    size, rules = segment_for(value, settings)
    assert (size.status, size.band, rules.label) == (SIZE_OK, band, band)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_size_takes_the_default_segment_and_all_its_rules(settings, value):
    size, rules = segment_for(value, settings)
    assert (size.status, size.band, size.employees) == (SIZE_MISSING, "SMB", None)
    assert rules is settings.segments[0].rules  # SMB's own block, not a copy of shared values


@pytest.mark.parametrize("value", ["0", 0, "-20", -1, "12.5", 3.0, "+5", "1,200", "1e3", "abc", "٣", True])
def test_invalid_size_gets_no_segment_and_the_invalid_count_rules(settings, value):
    size, rules = segment_for(value, settings)
    assert (size.status, size.band) == (SIZE_INVALID, None)
    assert rules is settings.invalid_count_rules


def test_classify_still_works_on_the_bands(settings):
    assert classify_employee_count("400", settings.employee_bands).band == "SMB"


def test_missing_segment_comes_from_config():
    s = parse_v2_settings(_raw(missing_employee_segment="MM"))
    size, rules = segment_for("", s)
    assert (size.band, rules.label) == ("MM", "MM")


@pytest.mark.parametrize("value", [None, "", "Mid-Market", 3])
def test_bad_missing_segment_is_rejected(value):
    raw = _raw(missing_employee_segment=value)
    if value is None:
        del raw["v2"]["missing_employee_segment"]
    with pytest.raises(ConfigError, match="missing_employee_segment"):
        parse_v2_settings(raw)


def test_missing_v2_block_is_rejected():
    raw = copy.deepcopy(RAW)
    del raw["v2"]
    with pytest.raises(ConfigError, match="missing the v2 block"):
        parse_v2_settings(raw)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"daily_active_min_days": 15}, "can't exceed"),
        ({"active_window_days": 0}, "active_window_days"),
        ({"as_of": "15/12/2026"}, "v2.as_of"),
        ({"wow_interval_days": True}, "wow_interval_days"),
        ({"adoption_alert": "no"}, "adoption_alert"),
        ({"adoption_alert": 0}, "adoption_alert"),
        ({"warm_outbound": {"signup_window_days": 7}}, "replaced"),  # the list is gone (2026-12-31)
        ({"high_fit_contact_titles": []}, "high_fit_contact_titles"),
        ({"high_fit_contact_titles": ["VP", " "]}, "high_fit_contact_titles"),
        ({"request_types": []}, "request_types"),
        ({"small_orgs": {"segment": "SMB"}}, "small_orgs"),
        ({"small_orgs": {"segment": "Tiny", "under_employees": 100}}, "small_orgs.segment"),
        ({"small_orgs": {"segment": "SMB", "under_employees": 0}}, "small_orgs.under_employees"),
        ({"growth_lookback_days": 90}, "replaced"),  # 90-day growth no longer puts an account on the list
        # Keys replaced by the segments list (2026-12-29) are rejected, not silently ignored.
        ({"employee_bands": []}, "replaced"),
        ({"hot_min_daily_share_by_segment": {}}, "replaced"),
        ({"hot_min_daily_users_floor": 50}, "replaced"),
        ({"hot_any_size_min_daily_users": 1000}, "replaced"),
        ({"signal_min_wow_growth": 0.2}, "replaced"),
        ({"stated_needs": ["SCIM"]}, "replaced"),
        ({"hot_small_org_min_daily_users": 20}, "replaced"),
        ({"hot_small_org_under_employees": 100}, "replaced"),
        ({"hot_min_daily_active_one_team": 15}, "replaced"),
        # The master list of needs.
        ({"stated_need_list": []}, "stated_need_list"),
        ({"stated_need_list": ["SCIM", "scim", "Other"]}, "stated_need_list"),  # duplicate, ignoring case
        ({"stated_need_list": ["SCIM; MDM", "Other"]}, "stated_need_list"),  # ";" separates needs in a request
        ({"stated_need_list": ["SCIM", " ", "Other"]}, "stated_need_list"),
        ({"stated_need_list": ["SCIM", 3, "Other"]}, "stated_need_list"),
        ({"stated_need_other": "Misc"}, "stated_need_other"),  # not on the list
    ],
)
def test_bad_values_are_rejected(overrides, message):
    with pytest.raises(ConfigError, match=message):
        parse_v2_settings(_raw(**overrides))


def _bands(*specs):
    return [{"label": label, "min": low, "max": high} for label, low, high in specs]


def _with_bands(*specs):
    """The repo segments' rule blocks on new bands (labels a, b, ...): only the bands differ."""
    template = {k: v for k, v in RAW["v2"]["segments"][0].items() if k not in ("label", "min", "max")}
    return [{**copy.deepcopy(template), **band} for band in _bands(*specs)]


@pytest.mark.parametrize(
    ("segments", "message"),
    [
        (_with_bands(("a", 2, 99), ("b", 100, None)), "start at 1"),
        (_with_bands(("a", 1, 99), ("b", 101, None)), "no gaps or overlaps"),  # a gap
        (_with_bands(("a", 1, 99), ("b", 99, None)), "no gaps or overlaps"),  # an overlap
        (_with_bands(("a", 1, None), ("b", 100, None)), "only the last segment"),
        (_with_bands(("a", 1, 99), ("b", 100, 499)), "last segment must have max: null"),
        (_with_bands(("a", 1, 99), ("a", 100, None)), "unique"),
        (_with_bands(("a", 1, 99), ("A", 100, None)), "unique"),  # ignoring case
        (_with_bands(("a", 1, 0), ("b", 1, None)), "at least min"),
        ([], "non-empty"),
    ],
)
def test_bad_segment_bands_are_rejected(segments, message):
    raw = _raw(segments=segments, missing_employee_segment="a")
    with pytest.raises(ConfigError, match=message):
        parse_v2_settings(raw)


def _drop(path):
    def change(v2):
        *parents, key = path
        target = _seg(v2, "MM")
        for p in parents:
            target = target[p]
        del target[key]

    return change


def _set(path, value, label="MM"):
    def change(v2):
        *parents, key = path
        target = _seg(v2, label) if label else v2["invalid_count_rules"]
        for p in parents:
            target = target[p]
        target[key] = value

    return change


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_drop(["adoption"]), "MM.*adoption"),  # a missing rule block
        (_drop(["growth"]), "MM.*growth"),
        (_drop(["stated_need_alerts"]), "MM.*stated_need_alerts"),
        (_drop(["adoption", "share"]), "MM.*share"),  # a missing rule inside a block
        (_drop(["adoption", "floor"]), "MM.*floor"),
        (_drop(["adoption", "cap"]), "MM.*cap"),
        (_drop(["growth", "min_wow_growth"]), "MM.*min_wow_growth"),
        (_set(["adoption", "share"], 0), "MM.*share"),
        (_set(["adoption", "share"], 1.5), "MM.*share"),
        (_set(["adoption", "share"], True), "MM.*share"),
        (_set(["adoption", "floor"], 0), "MM.*floor"),
        (_set(["adoption", "cap"], 49), "MM.*cap.*can't be below"),  # under the floor of 50
        (_set(["adoption", "extra"], 1), "MM.*adoption"),  # an unknown rule is a typo, not ignored
        (_set(["growth", "min_wow_growth"], -0.1), "MM.*min_wow_growth"),
        (_set(["stated_need_alerts"], ["SCIM", "Single sign-on"]), "MM.*not on stated_need_list"),
        (_set(["stated_need_alerts"], ["SCIM", "Other"]), "MM.*Other"),  # Other never alerts
        (_set(["stated_need_alerts"], ["SCIM", "scim"]), "MM.*unique"),
        (_set(["stated_need_alerts"], "SCIM"), "MM.*stated_need_alerts"),
        (lambda v2: v2.pop("invalid_count_rules"), "invalid_count_rules"),
        (lambda v2: v2.pop("adoption_alert"), "adoption_alert"),
        (lambda v2: v2.pop("high_fit_contact_titles"), "high_fit_contact_titles"),
        (lambda v2: v2.pop("request_types"), "request_types"),
        (lambda v2: v2.pop("small_orgs"), "small_orgs"),  # null turns it off; a missing key is a mistake
        (_drop(["high_fit"]), "MM.*high_fit"),  # per segment (2026-12-31)
        (_drop(["high_fit", "account_share"]), "MM.*account_share"),
        (_set(["high_fit", "account_share"], 0), "MM.*account_share"),
        (_set(["high_fit", "account_share"], 1.5), "MM.*account_share"),
        (_set(["high_fit", "account_share"], True), "MM.*account_share"),
        (_set(["high_fit", "account_share"], "0.2"), "MM.*account_share"),
        (_set(["high_fit", "account_signups"], "yes"), "MM.*account_signups"),
        (_set(["high_fit", "extra"], 1), "MM.*high_fit"),
        (_set(["growth_list"], {"max_accounts": 10}), "MM.*growth_list"),  # the old key
        (_drop(["meaningful_signal", "usage_dip"]), "MM.*meaningful_signal"),
        (_set(["meaningful_signal", "usage_dip", "min_drop"], 0), "MM.*min_drop"),
        (_set(["meaningful_signal", "usage_dip", "min_active_people"], 0), "MM.*min_active_people"),
        (_set(["meaningful_signal", "adoption_spread", "min_new_people"], 0), "MM.*min_new_people"),
        (_set(["meaningful_signal", "champion_move", "window_days"], 0), "MM.*window_days"),
        (_drop(["meaningful_signal"]), "MM.*meaningful_signal"),
        (_drop(["meaningful_signal", "workspaces"]), "MM.*meaningful_signal"),
        (_drop(["meaningful_signal", "workspaces", "min_workspaces"]), "MM.*workspaces"),
        (_set(["meaningful_signal", "workspaces", "min_workspaces"], 0), "MM.*min_workspaces"),
        (_set(["meaningful_signal", "workspaces", "min_active_people"], 1.5), "MM.*min_active_people"),
        (_set(["meaningful_signal", "admin_clicks", "window_days"], 0), "MM.*window_days"),
        (_set(["meaningful_signal", "admin_clicks", "features"], []), "MM.*features"),
        (_set(["meaningful_signal", "admin_clicks", "features"], ["SCIM", " "]), "MM.*features"),
        (_set(["meaningful_signal", "admin_clicks", "extra"], 1), "MM.*admin_clicks"),
        (_set(["meaningful_signal"], {}, label=None), "invalid_count_rules.*meaningful_signal"),
        (_set(["high_fit"], {"account_share": 0.2}, label=None), "invalid_count_rules"),  # no segment to rank in
        (_set(["adoption", "cap"], 0, label=None), "invalid_count_rules.*cap"),
        (_set(["adoption", "share"], 0.2, label=None), "invalid_count_rules.*adoption"),  # no share: no size
        (_set(["growth", "min_wow_growth"], "x", label=None), "invalid_count_rules.*min_wow_growth"),
        (_set(["stated_need_alerts"], ["Other"], label=None), "invalid_count_rules.*Other"),
    ],
)
def test_missing_or_bad_rules_are_rejected(change, message):
    with pytest.raises(ConfigError, match=message):
        parse_v2_settings(_edit(change))


def test_a_segment_may_alert_on_no_needs():
    s = parse_v2_settings(_edit(_set(["stated_need_alerts"], [])))
    assert s.segments[1].rules.stated_need_alerts == ()


# --- hot threshold: the segment's share, never below its floor or above its cap ----------------


@pytest.mark.parametrize(
    ("employees", "rule", "min_daily"),
    [
        ("1", "floor", 50),
        ("99", "floor", 50),
        ("100", "floor", 50),  # 20% would be 20; the floor applies at every size
        ("245", "floor", 50),  # 20% of 245 is 49
        ("249", "share", 50),  # 20% of 249 is 49.8, rounded up to 50: a tie with the floor keeps the share
        ("250", "share", 50),
        ("251", "share", 51),
        ("400", "share", 80),
        ("499", "share", 100),  # SMB's top: 99.8 rounds up to 100
        ("500", "share", 100),  # MM's bottom
        ("1000", "share", 200),  # MM
        ("2499", "share", 500),  # MM's top: 499.8 rounds up to 500
        ("2500", "share", 500),  # Enterprise's bottom
        ("5000", "share", 1000),  # Enterprise: 20% of 5,000 is exactly the cap (a tie keeps the share)
        ("9999", "any_size", 1000),  # Enterprise's top
        ("5001", "any_size", 1000),  # 20% would need 1,001
        ("10000", "any_size", 1000),  # Strategic: 20% would need 2,000
        ("", "count_only", 50),  # missing count: the default segment's floor, the only rule that needs no count
        ("-20", "any_size", 1000),  # invalid count: only the invalid-count cap; it still goes to review
    ],
)
def test_hot_threshold(settings, employees, rule, min_daily):
    size, rules = segment_for(employees, settings)
    got = hot_threshold(size, rules)
    assert (got.rule, got.min_daily) == (rule, min_daily)


def _need(s, n):
    size, rules = segment_for(n, s)
    got = hot_threshold(size, rules)
    return got.rule, got.min_daily


def test_a_stricter_rule_in_one_segment_changes_only_that_segment(settings):
    s = parse_v2_settings(_edit(_set(["adoption", "share"], 0.3, label="SMB")))
    assert _need(s, "400") == ("share", 120)  # SMB: 30% of 400
    assert _need(s, "499") == ("share", 150)  # SMB's top: 30% of 499 is 149.7
    for n in ("500", "1000", "2499", "2500", "5000", "20000", "", "abc"):  # every other segment, and no-segment cases
        assert _need(s, n) == _need(settings, n), n


def test_floor_and_cap_are_per_segment():
    def change(v2):
        _seg(v2, "SMB")["adoption"].update(floor=11)
        _seg(v2, "Strategic")["adoption"].update(cap=300)
        v2["invalid_count_rules"]["adoption"]["cap"] = 700

    s = parse_v2_settings(_edit(change))
    assert (_need(s, "49"), _need(s, "54"), _need(s, "56"), _need(s, "")) == (
        ("floor", 11),  # 20% of 49 is 9.8 -> 10, under SMB's floor
        ("share", 11),  # 20% of 54 is 10.8 -> 11: a tie keeps the share
        ("share", 12),
        ("count_only", 11),  # the missing count takes the default segment's floor
    )
    assert _need(s, "100") == ("share", 20)  # SMB: 20% of 100, above its new floor of 11
    assert _need(s, "20000") == ("any_size", 300)  # Strategic's cap
    assert _need(s, "9999") == ("any_size", 1000)  # Enterprise's cap is unchanged
    assert _need(s, "abc") == ("any_size", 700)  # invalid: its own block


def test_moving_a_band_moves_accounts_to_the_new_segments_rules():
    def change(v2):
        _seg(v2, "SMB")["max"] = 249
        _seg(v2, "MM")["min"] = 250
        _seg(v2, "MM")["adoption"]["share"] = 0.1

    s = parse_v2_settings(_edit(change))
    size, rules = segment_for("400", s)
    assert (size.band, rules.label) == ("MM", "MM")
    assert _need(s, "400") == ("floor", 50)  # 10% of 400 is 40, under MM's floor


def test_a_fifth_segment_and_a_merge_both_work():
    def fifth(v2):
        large = copy.deepcopy(_seg(v2, "Enterprise"))
        large.update(label="Large", min=3000)
        large["adoption"]["share"] = 0.1
        _seg(v2, "Enterprise")["max"] = 2999
        v2["segments"].insert(3, large)

    s = parse_v2_settings(_edit(fifth))
    assert [g.label for g in s.segments] == ["SMB", "MM", "Enterprise", "Large", "Strategic"]
    assert (segment_for("3000", s)[0].band, _need(s, "3000")) == ("Large", ("share", 300))
    assert segment_for("2999", s)[0].band == "Enterprise"

    def merge(v2):
        mm = _seg(v2, "MM")
        mm.update(label="MM-Ent", max=9999)  # 500-9,999
        v2["segments"] = [g for g in v2["segments"] if g["label"] != "Enterprise"]

    s = parse_v2_settings(_edit(merge))
    assert [g.label for g in s.segments] == ["SMB", "MM-Ent", "Strategic"]
    assert segment_for("1200", s)[0].band == "MM-Ent"
    assert (segment_for("499", s)[0].band, segment_for("3000", s)[0].band) == ("SMB", "MM-Ent")


def test_the_high_fit_share_is_exact_and_per_segment():
    s = parse_v2_settings(_edit(_set(["high_fit", "account_share"], 0.3)))
    assert s.rules_for("MM").high_fit_share == Fraction(3, 10)  # not the float 0.299999...
    assert {g.label for g in s.segments if g.rules.high_fit_share == Fraction(1, 5)} == {
        "SMB",
        "Enterprise",
        "Strategic",
    }


# --- inbound demo feedback (2026-12-30): domain routing, round robin, Other keywords (all placeholders) ------


def test_repo_config_holds_the_inbound_routing_placeholders(settings):
    assert settings.route_unique_domain is True  # decided 2026-12-30: a domain claimed by one account routes
    assert settings.round_robin_unowned is True  # an account with no Sales owner gets a mock round-robin AE
    assert "pricing" in settings.other_sales_keywords and "billing" in settings.other_sales_keywords
    assert "support ticket" in settings.other_support_keywords
    assert not set(settings.other_sales_keywords) & set(settings.other_support_keywords)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda v2: v2.pop("route_unique_domain"), "route_unique_domain"),
        (lambda v2: v2.update(route_unique_domain="yes"), "route_unique_domain"),
        (lambda v2: v2.update(round_robin_unowned=1), "round_robin_unowned"),
        (lambda v2: v2.pop("other_need_keywords"), "other_need_keywords"),
        (lambda v2: v2["other_need_keywords"].pop("support"), "other_need_keywords"),
        (lambda v2: v2["other_need_keywords"].update(extra=["x"]), "other_need_keywords"),
        (lambda v2: v2["other_need_keywords"].update(sales=[]), "other_need_keywords.sales"),
        (lambda v2: v2["other_need_keywords"].update(sales=["pricing", " "]), "other_need_keywords.sales"),
        (lambda v2: v2["other_need_keywords"].update(support=["pricing"]), "both lists"),
    ],
)
def test_bad_inbound_routing_settings_are_rejected(change, message):
    with pytest.raises(ConfigError, match=message):
        parse_v2_settings(_edit(change))


def test_keywords_are_folded_to_lower_case():
    s = parse_v2_settings(_edit(lambda v2: v2["other_need_keywords"].update(sales=["Pricing", "Enterprise Plan"])))
    assert s.other_sales_keywords == ("pricing", "enterprise plan")


# --- form options, plans, loss reasons, expansion (2026-12-30, later; all placeholders) ---------------------------


def test_repo_config_holds_the_form_plan_and_expansion_placeholders(settings):
    assert settings.form_options["company_size"] == ("1-50", "51-99", "100-499", "500-2499", "2500-9999", "10000+")
    assert settings.form_options["number_of_users"] == ("1-50", "51-200", "201-500", "500-1000", "1000+")
    assert "Exec/VP/Director" in settings.form_options["role"] and len(settings.form_options["help_topic"]) == 5
    assert settings.plan_names == ("Enterprise", "Growth Full", "Growth Limited", "Pro", "Free")
    assert settings.loss_reasons == ("Budget", "Timing", "Chose a competitor", "No decision", "Missing feature")
    assert settings.expansion_help_topics == ("Inquire about enterprise pricing",)
    assert "more seats" in settings.expansion_keywords and "billing" not in settings.expansion_keywords


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda v2: v2.pop("form_options"), "form_options"),
        (lambda v2: v2["form_options"].pop("role"), "form_options"),
        (lambda v2: v2["form_options"].update(role=[]), "form_options.role"),
        (lambda v2: v2["form_options"].update(role=["IT", "IT"]), "form_options.role"),
        (lambda v2: v2.update(plan_names=[]), "plan_names"),
        (lambda v2: v2.update(loss_reasons=["Budget", " "]), "loss_reasons"),
        (lambda v2: v2.update(expansion_keywords="more seats"), "expansion_keywords"),
        (lambda v2: v2.update(expansion_help_topics=["Pricing please"]), "expansion_help_topics"),
    ],
)
def test_bad_form_plan_and_expansion_settings_are_rejected(change, message):
    with pytest.raises(ConfigError, match=message):
        parse_v2_settings(_edit(change))
