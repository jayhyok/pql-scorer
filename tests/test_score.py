import csv
import logging
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest
from conftest import WEIGHTS, raw_config

from pql_scorer import cli
from pql_scorer import generate as gen
from pql_scorer.config import parse_config
from pql_scorer.load import Account, Dataset, Event, User
from pql_scorer.score import (
    RUN_COLUMNS,
    TRAINING_COLUMNS,
    OutsideObservedRangeError,
    check_can_save,
    default_as_of,
    format_report,
    score_accounts,
    size_fit,
    write_run,
)

AS_OF = date(2026, 12, 1)
REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def company(domain, users, events=(), employees=200, open_opportunity=False):
    """One account's spec.

    users: [(user_id, plan)]; events: [(user_id, days_before_as_of, words[, (snippets, dictionary, command)])]
    """
    return dict(domain=domain, users=users, events=events, employees=employees, open=open_opportunity)


def dataset(*specs):
    accounts, users, events = {}, [], []
    for spec in specs:
        domain = spec["domain"]
        account = Account(
            domain=domain,
            company_name=domain.split(".")[0].title(),
            employee_count=spec["employees"],
            industry="Software",
            has_open_opportunity=spec["open"],
            in_accounts_csv=spec["employees"] is not None,
            domains=[domain],
        )
        for user_id, plan in spec["users"]:
            account.user_ids.append(user_id)
            users.append(User(user_id, f"{user_id}@{domain}", domain, date(2026, 1, 1), plan, AS_OF))
        for user_id, days_ago, words, *features in spec["events"]:
            counts = features[0] if features else (0, 0, 0)
            events.append(Event(user_id, domain, AS_OF - timedelta(days=days_ago), words, 1, *counts))
        accounts[domain] = account
    return Dataset(accounts=accounts, users=users, events=events)


def team(prefix, n, plan="free"):
    return [(f"{prefix}{i}", plan) for i in range(n)]


def config_with(**sections):
    raw = raw_config()
    for name, values in sections.items():
        if isinstance(values, dict):
            raw[name].update(values)
        else:
            raw[name] = values
    return parse_config(raw)


def only(result):
    (s,) = result.top
    return s


# --- signals -----------------------------------------------------------------


def test_active_users_counts_distinct_users_in_the_last_14_days(config):
    users = team("u", 6)
    events = [("u0", 0, 100), ("u0", 1, 100), ("u1", 13, 100), ("u2", 5, 100), ("u3", 14, 100)]
    s = only(score_accounts(dataset(company("a.example", users, events)), config, AS_OF))
    assert s.active_users_14d == 3  # u3's event is 14 days back, outside the window
    assert s.signals["active_users_14d"] == pytest.approx(0.3)


def test_active_users_signal_is_capped(config):
    users = team("u", 12)
    events = [(uid, 0, 100) for uid, _ in users]
    s = only(score_accounts(dataset(company("a.example", users, events)), config, AS_OF))
    assert s.signals["active_users_14d"] == 1.0


def test_week_over_week_growth(config):
    events = [("u0", 0, 3000), ("u1", 7, 2000)]  # this week 3000, last week 2000
    s = only(score_accounts(dataset(company("a.example", team("u", 2), events)), config, AS_OF))
    assert (s.words_this_week, s.words_last_week) == (3000, 2000)
    assert s.signals["wow_growth"] == pytest.approx(0.5)
    assert "usage up 50% week over week" in s.why_now


def test_growth_with_no_usage_last_week_uses_the_floor_and_is_capped(config):
    events = [("u0", 0, 1500), ("u1", 1, 1500)]  # (3000 - 0) / floor 1000 = 3.0, capped at 1.0
    s = only(score_accounts(dataset(company("a.example", team("u", 2), events)), config, AS_OF))
    assert s.signals["wow_growth"] == 1.0
    assert "3,000 words dictated this week, none the week before" in s.why_now


def test_growth_floor_damps_tiny_bases(config):
    events = [("u0", 0, 600), ("u1", 8, 100)]  # (600 - 100) / max(100, 1000) = 0.5
    s = only(score_accounts(dataset(company("a.example", team("u", 2), events)), config, AS_OF))
    assert s.signals["wow_growth"] == pytest.approx(0.5)


def test_declining_usage_scores_zero_growth(config):
    events = [("u0", 0, 1000), ("u1", 8, 5000)]
    s = only(score_accounts(dataset(company("a.example", team("u", 2), events)), config, AS_OF))
    assert s.signals["wow_growth"] == 0.0


def test_paid_share_counts_all_users_not_just_active_ones(config):
    users = [("u0", "pro"), ("u1", "free"), ("u2", "free"), ("u3", "free")]
    events = [("u0", 0, 100), ("u1", 0, 100)]
    s = only(score_accounts(dataset(company("a.example", users, events)), config, AS_OF))
    assert (s.pro_users, s.total_users) == (1, 4)
    assert s.signals["paid_share"] == pytest.approx(0.25)


@pytest.mark.parametrize(
    ("employees", "fit"),
    [(None, 0.0), (1, 0.1), (9, 0.1), (10, 0.6), (49, 0.6), (50, 1.0), (999, 1.0), (1000, 0.6), (5000, 0.2)],
)
def test_size_fit_bands(config, employees, fit):
    assert size_fit(employees, config.size_bands) == fit


def test_score_is_the_weighted_sum_of_signals(config):
    users = [("u0", "pro"), ("u1", "free"), ("u2", "free"), ("u3", "free"), ("u4", "free")]
    events = [("u0", 0, 1500), ("u1", 1, 1500), ("u2", 8, 1000)]  # growth (3000-1000)/1000 = 2.0 -> 1.0
    s = only(score_accounts(dataset(company("a.example", users, events, employees=30)), config, AS_OF))
    expected = 100 * (0.35 * 0.3 + 0.25 * 1.0 + 0.2 * 0.2 + 0.2 * 0.6)
    assert s.score == pytest.approx(round(expected, 1))


# --- filters and ranking --------------------------------------------------------


def test_open_opportunity_accounts_are_excluded(config):
    events = [("u0", 0, 100), ("u1", 0, 100)]
    data = dataset(
        company("open.example", team("u", 2), events, open_opportunity=True),
        company("b.example", team("b", 2), [("b0", 0, 100), ("b1", 0, 100)]),
    )
    result = score_accounts(data, config, AS_OF)
    assert [s.account.domain for s in result.top] == ["b.example"]
    assert result.skipped_open_opportunity == 1


def test_accounts_below_min_active_users_are_excluded(config):
    data = dataset(
        company("solo.example", team("s", 5), [("s0", 0, 9000)]),
        company("b.example", team("b", 2), [("b0", 0, 100), ("b1", 0, 100)]),
    )
    result = score_accounts(data, config, AS_OF)
    assert [s.account.domain for s in result.top] == ["b.example"]
    assert result.skipped_few_users == 1


def test_changing_weights_changes_the_ranking():
    wide = company("wide.example", team("w", 10), [(f"w{i}", 0, 100) for i in range(10)] + [("w0", 8, 1000)])
    growing = company("growing.example", team("g", 2), [("g0", 0, 5000), ("g1", 1, 5000)])
    data = dataset(wide, growing)

    favor_users = config_with(weights={"active_users_14d": 0.7, "wow_growth": 0.1, "paid_share": 0.1, "size_fit": 0.1})
    favor_growth = config_with(weights={"active_users_14d": 0.1, "wow_growth": 0.7, "paid_share": 0.1, "size_fit": 0.1})
    assert [s.account.domain for s in score_accounts(data, favor_users, AS_OF).top] == [
        "wide.example",
        "growing.example",
    ]
    assert [s.account.domain for s in score_accounts(data, favor_growth, AS_OF).top] == [
        "growing.example",
        "wide.example",
    ]


def test_top_n_cutoff_keeps_the_best():
    specs = [
        company(f"c{n}.example", team(f"c{n}x", n), [(f"c{n}x{i}", 0, 100) for i in range(n)]) for n in (2, 3, 4, 5)
    ]
    result = score_accounts(dataset(*specs), config_with(scoring={"top_n": 2}), AS_OF)
    assert [s.account.domain for s in result.top] == ["c5.example", "c4.example"]
    assert result.scored == 4


def test_ties_are_broken_by_domain(config):
    events = lambda p: [(f"{p}0", 0, 100), (f"{p}1", 0, 100)]  # noqa: E731
    data = dataset(company("b.example", team("b", 2), events("b")), company("a.example", team("a", 2), events("a")))
    assert [s.account.domain for s in score_accounts(data, config, AS_OF).top] == ["a.example", "b.example"]


def test_as_of_defaults_to_latest_event_and_later_events_are_ignored(config):
    data = dataset(company("a.example", team("u", 2), [("u0", 0, 100), ("u1", 3, 100)]))
    assert default_as_of(data) == AS_OF
    earlier = score_accounts(data, config, AS_OF - timedelta(days=3))
    # Only u1's event is on or before that date, so the account is below min_active_users.
    assert earlier.top == []
    assert earlier.skipped_few_users == 1


def test_no_events_is_an_error(config):
    with pytest.raises(ValueError, match="No usage events"):
        score_accounts(dataset(company("a.example", team("u", 2))), config)


# --- why now ---------------------------------------------------------------------


def test_why_now_names_the_two_biggest_contributors(config):
    users = team("u", 8)
    events = [(f"u{i}", 0, 1000) for i in range(8)] + [("u0", 8, 2000)]  # 8 active, growth 3.0 -> capped
    s = only(score_accounts(dataset(company("a.example", users, events, employees=5000)), config, AS_OF))
    # contributions: active 0.35*0.8=0.28, growth 0.25*1.0=0.25, paid 0, size 0.2*0.2=0.04
    assert s.why_now == "8 active users in the last 14 days; usage up 300% week over week."


def test_why_now_mentions_pro_users_and_size(config):
    users = [("u0", "pro"), ("u1", "pro")]
    events = [("u0", 0, 100), ("u1", 8, 5000)]  # declining: no growth
    s = only(score_accounts(dataset(company("a.example", users, events, employees=1200)), config, AS_OF))
    # contributions: active 0.07, growth 0, paid 0.2, size 0.12
    assert s.why_now == "2 of 2 users on Pro; 1,200-person company, a partial size fit."


def test_size_fit_is_strong_only_in_the_best_band():
    users = [("u0", "free"), ("u1", "free")]
    events = [("u0", 0, 100), ("u1", 8, 5000)]
    bands = [{"up_to": 49, "fit": 0.9}, {"up_to": None, "fit": 1.0}]
    weights = {"active_users_14d": 0.1, "wow_growth": 0.1, "paid_share": 0.1, "size_fit": 0.7}
    config = config_with(size_bands=bands, weights=weights)
    small = only(score_accounts(dataset(company("a.example", users, events, employees=30)), config, AS_OF))
    big = only(score_accounts(dataset(company("a.example", users, events, employees=300)), config, AS_OF))
    assert "30-person company, a partial size fit" in small.why_now
    assert "300-person company, a strong size fit" in big.why_now


# --- training play ---------------------------------------------------------------


def heavy_team(words, feature_users=0, n=5, open_opportunity=False):
    events = [(f"t{i}", 0, words, (1, 0, 0) if i < feature_users else (0, 0, 0)) for i in range(n)]
    return company("heavy.example", team("t", n), events, open_opportunity=open_opportunity)


def training_for(spec, config):
    return score_accounts(
        dataset(spec, company("b.example", team("b", 2), [("b0", 0, 1), ("b1", 0, 1)])), config, AS_OF
    )


@pytest.mark.parametrize(
    ("words", "feature_users", "flagged"),
    [
        (3000, 0, True),  # exactly the words threshold
        (2999, 0, False),  # just under it
        (5000, 1, True),  # 1 of 5 = 0.2, exactly the adoption limit
        (5000, 2, False),  # 2 of 5 = 0.4, over it
    ],
)
def test_training_thresholds(config, words, feature_users, flagged):
    result = training_for(heavy_team(words, feature_users), config)
    assert [t.account.domain for t in result.training] == (["heavy.example"] if flagged else [])


def test_training_words_are_averaged_per_user_per_active_day(config):
    # u0 dictates 4000 on two days, u1 2000 on one: 10000 words over 3 user-days = 3333.
    events = [("t0", 0, 4000), ("t0", 1, 4000), ("t1", 2, 2000)]
    result = training_for(company("heavy.example", team("t", 2), events), config)
    (lead,) = result.training
    assert lead.words_per_user_day == pytest.approx(10000 / 3)
    assert lead.words_14d == 10000


def test_training_skips_open_opportunities_and_tiny_accounts(config):
    assert training_for(heavy_team(5000, open_opportunity=True), config).training == []
    assert training_for(heavy_team(5000, n=1), config).training == []


def test_training_never_changes_the_score(config):
    no_features = score_accounts(dataset(heavy_team(5000)), config, AS_OF)
    with_features = score_accounts(dataset(heavy_team(5000, feature_users=5)), config, AS_OF)
    strict = config_with(training={"min_words_per_user": 1e9})
    not_flagged = score_accounts(dataset(heavy_team(5000)), strict, AS_OF)
    assert no_features.training and not with_features.training and not not_flagged.training
    assert only(no_features).score == only(with_features).score == only(not_flagged).score


def test_training_why_now(config):
    (none,) = training_for(heavy_team(3840), config).training
    assert none.why_now == (
        "Heavy dictation (about 3,800 words per user per day) but none of the 5 active users "
        "has tried snippets, dictionary or command mode."
    )
    (one,) = training_for(heavy_team(5000, feature_users=1), config).training
    assert "but only 1 of 5 active users has tried" in one.why_now


def test_training_list_is_sorted_by_words(config):
    a = company("a.example", team("a", 2), [("a0", 0, 4000), ("a1", 0, 4000)])
    b = company("b.example", team("b", 2), [("b0", 0, 9000), ("b1", 0, 9000)])
    result = score_accounts(dataset(a, b), config, AS_OF)
    assert [t.account.domain for t in result.training] == ["b.example", "a.example"]


# --- output ---------------------------------------------------------------------


def test_write_run_and_report(tmp_path, config):
    data = dataset(heavy_team(5000), company("b.example", team("b", 2), [("b0", 0, 100), ("b1", 0, 100)]))
    result = score_accounts(data, config, AS_OF)
    top_path, training_path = write_run(result, tmp_path / "runs")
    assert top_path.name == "2026-12-01.csv"
    assert training_path.name == "2026-12-01_training.csv"

    rows = list(csv.DictReader(top_path.open()))
    assert tuple(rows[0]) == RUN_COLUMNS
    assert [r["rank"] for r in rows] == ["1", "2"]
    assert rows[0]["domain"] == "heavy.example"
    training_rows = list(csv.DictReader(training_path.open()))
    assert tuple(training_rows[0]) == TRAINING_COLUMNS
    assert training_rows[0]["domain"] == "heavy.example"

    report = format_report(result, config)
    assert "Top 2 accounts to contact (as of 2026-12-01)" in report
    assert "Training play: 1 account(s)" in report
    assert "Heavy" in report


# --- end to end ------------------------------------------------------------------


def test_cli_scores_generated_data_as_planted(tmp_path, capsys):
    data_dir, runs_dir = tmp_path / "data", tmp_path / "runs"
    assert cli.main(["generate", "--seed", "42", "--out", str(data_dir)]) == 0
    args = ["score", "--data", str(data_dir), "--runs", str(runs_dir), "--config", str(REPO_CONFIG)]
    assert cli.main(args) == 0
    assert "Top 25 accounts to contact" in capsys.readouterr().out

    truth = {r["domain"]: r["pattern"] for r in csv.DictReader((data_dir / "_truth.csv").open())}
    top = list(csv.DictReader((runs_dir / "2026-12-01.csv").open()))
    patterns = [truth[r["domain"]] for r in top]

    assert len(top) == 25
    # Every hot, growing account ranks above everything else.
    hot = sum(p == "hot_growing" for p in truth.values())
    assert patterns[:hot] == ["hot_growing"] * hot
    assert "open_opportunity" not in patterns
    assert "single_enthusiast" not in patterns
    assert not any(d.endswith(tuple(gen.PERSONAL_DOMAINS)) for r in top for d in r["domains"].split(";"))
    acme = [r for r in top if r["domain"] == gen.TWO_DOMAINS_CANONICAL]
    assert acme and acme[0]["domains"] == f"{gen.TWO_DOMAINS_CANONICAL};{gen.TWO_DOMAINS_ALIAS}"
    assert all(r["why_now"] for r in top)

    training = list(csv.DictReader((runs_dir / "2026-12-01_training.csv").open()))
    assert sorted(truth[r["domain"]] for r in training) == ["training_play"] * 3


def test_cli_score_reports_bad_config(tmp_path, capsys):
    bad = tmp_path / "config.yaml"
    bad.write_text("weights: {active_users_14d: 1}\n")
    assert cli.main(["score", "--data", str(tmp_path), "--config", str(bad)]) == 2
    assert "error:" in capsys.readouterr().err


def test_weights_fixture_matches_repo_config():
    # Guards against the test settings drifting from the shipped config.
    from pql_scorer.config import load_config

    assert load_config(REPO_CONFIG).weights == WEIGHTS


# --- users who sign up after as_of ---------------------------------------------------


def test_users_who_sign_up_after_as_of_are_not_counted(config):
    users = [("u0", "pro"), ("u1", "free"), ("u2", "pro")]
    data = dataset(company("a.example", users, [("u0", 0, 100), ("u1", 0, 100)]))
    later = AS_OF + timedelta(days=1)
    data.users[2] = replace(data.users[2], signup_date=later)  # u2 signs up after as_of
    s = only(score_accounts(data, config, AS_OF))
    assert (s.pro_users, s.total_users) == (1, 2)
    assert s.signals["paid_share"] == pytest.approx(0.5)


def test_user_signing_up_on_as_of_counts(config):
    data = dataset(company("a.example", [("u0", "pro"), ("u1", "free")], [("u0", 0, 100), ("u1", 0, 100)]))
    data.users[0] = replace(data.users[0], signup_date=AS_OF)
    assert only(score_accounts(data, config, AS_OF)).total_users == 2


def test_past_dated_run_on_generated_data_ignores_later_sign_ups(tmp_path):
    from pql_scorer.config import load_config
    from pql_scorer.load import load

    gen.generate(tmp_path, seed=42)
    config = load_config(REPO_CONFIG)
    data = load(tmp_path, config)
    past = date(2026, 11, 24)
    signed_up = {}
    for u in data.users:
        if u.signup_date <= past:
            signed_up[u.account_domain] = signed_up.get(u.account_domain, 0) + 1
    for s in score_accounts(data, config, past).top:
        assert s.total_users == signed_up[s.account.domain]


# --- why-now wording for small growth ------------------------------------------------


@pytest.mark.parametrize(
    ("this_week", "last_week", "text"),
    [(10_040, 10_000, "usage up slightly (under 1%) week over week"), (10_100, 10_000, "usage up 1% week over week")],
)
def test_small_growth_wording(this_week, last_week, text):
    config = config_with(
        weights={"active_users_14d": 0.0, "wow_growth": 1.0, "paid_share": 0.0, "size_fit": 0.0},
        scoring={"growth_floor_words": 1, "min_active_users": 1},
    )
    data = dataset(company("a.example", team("u", 1), [("u0", 0, this_week), ("u0", 8, last_week)]))
    assert only(score_accounts(data, config, AS_OF)).why_now == text[0].upper() + text[1:] + "."


# --- CLI: real zero results are saved -----------------------


def test_cli_saves_a_real_zero_result(tmp_path):
    import yaml

    data_dir, runs = tmp_path / "data", tmp_path / "runs"
    gen.generate(data_dir, seed=42)
    raw = yaml.safe_load(REPO_CONFIG.read_text())
    raw["scoring"]["min_active_users"] = 1000  # nobody qualifies
    strict = tmp_path / "config.yaml"
    strict.write_text(yaml.safe_dump(raw))
    assert cli.main(["score", "--data", str(data_dir), "--runs", str(runs), "--config", str(strict)]) == 0
    rows = (runs / "2026-12-01.csv").read_text().splitlines()
    assert len(rows) == 1  # header only: a real "nobody qualifies" result


# --- as-of outside the observed event dates ------------------------------------------
# Events below are observed from FIRST (AS_OF - 20 days) to AS_OF. Those are observations, not
# proof of what the input covers, so dates outside them are "coverage unknown", not invalid.

FIRST = AS_OF - timedelta(days=20)


def observed_data(open_opportunity=False):
    events = [("u0", 0, 100), ("u1", 0, 100), ("u0", 20, 100), ("u1", 10, 100)]
    return dataset(company("a.example", team("u", 2), events, open_opportunity=open_opportunity))


@pytest.mark.parametrize("as_of", [FIRST, FIRST + timedelta(days=12), FIRST + timedelta(days=13), AS_OF])
def test_dates_inside_the_observed_range_save_without_override(tmp_path, config, as_of):
    result = score_accounts(observed_data(), config, as_of)
    assert (result.observed_first, result.observed_last) == (FIRST, AS_OF)
    assert not result.outside_observed_range
    top_path, _ = write_run(result, tmp_path)
    assert top_path.exists()


@pytest.mark.parametrize(
    "as_of", [AS_OF + timedelta(days=1), date(2027, 12, 1), FIRST - timedelta(days=1), date(2025, 12, 1)]
)
def test_outside_observed_range_is_scored_but_not_saved_without_override(tmp_path, config, as_of):
    result = score_accounts(observed_data(), config, as_of)  # scoring itself is allowed
    assert result.outside_observed_range
    with pytest.raises(OutsideObservedRangeError) as excinfo:
        write_run(result, tmp_path / "runs")
    message = str(excinfo.value)
    assert "outside the observed event dates" in message
    assert "usage events were observed from 2026-11-11 to 2026-12-01" in message
    assert "--allow-outside-observed-range" in message and "allow_outside_observed_range=True" in message
    assert "data starts" not in message and "data ends" not in message
    assert not (tmp_path / "runs").exists()  # refused before anything was written


def test_override_saves_a_quiet_period_outside_the_observed_range(tmp_path, config):
    quiet_day = AS_OF + timedelta(days=30)
    result = score_accounts(observed_data(), config, quiet_day)
    assert result.top == []  # nobody active in a genuinely quiet window
    top_path, training_path = write_run(result, tmp_path, allow_outside_observed_range=True)
    assert top_path.read_text().splitlines() == [",".join(RUN_COLUMNS)]
    assert training_path.exists()
    assert "outside the observed event dates" in format_report(result, config)


def test_no_events_counts_as_unknown_coverage(tmp_path, config):
    empty = dataset(company("a.example", team("u", 2)))
    with pytest.raises(ValueError, match="No usage events"):
        score_accounts(empty, config)  # no --as-of and nothing to infer it from: unsupported
    result = score_accounts(empty, config, AS_OF)  # explicit date: coverage unknown
    assert result.outside_observed_range and result.observed_first is None
    with pytest.raises(OutsideObservedRangeError, match="no usage events were observed"):
        check_can_save(result)
    check_can_save(result, allow_outside_observed_range=True)


@pytest.mark.parametrize(("days_after_first", "warns"), [(0, True), (12, True), (13, False), (20, False)])
def test_window_reaching_before_the_first_observed_event_warns(config, caplog, days_after_first, warns):
    with caplog.at_level(logging.WARNING):
        result = score_accounts(observed_data(), config, FIRST + timedelta(days=days_after_first))
    assert not result.outside_observed_range
    assert ("before the first observed event" in caplog.text) == warns
    assert "data starts" not in caplog.text


def test_sparse_zero_result_inside_the_observed_range_saves_without_override(tmp_path, config):
    result = score_accounts(observed_data(open_opportunity=True), config, AS_OF)
    assert result.top == [] and not result.outside_observed_range
    top_path, _ = write_run(result, tmp_path)
    assert len(top_path.read_text().splitlines()) == 1


def test_cli_outside_observed_range_needs_the_override(tmp_path, capsys):
    data_dir, runs = tmp_path / "data", tmp_path / "runs"
    gen.generate(data_dir, seed=42)
    args = ["score", "--data", str(data_dir), "--runs", str(runs), "--config", str(REPO_CONFIG)]
    args += ["--as-of", "2027-12-01"]

    assert cli.main(args) == 2
    err = capsys.readouterr().err
    assert "outside the observed event dates" in err and "--allow-outside-observed-range" in err
    assert not runs.exists() or not any(runs.iterdir())

    assert cli.main([*args, "--allow-outside-observed-range"]) == 0
    out = capsys.readouterr().out
    assert "Note: 2027-12-01 is outside the observed event dates" in out
    assert (runs / "2027-12-01.csv").exists()


def test_cli_inside_observed_range_needs_no_override(tmp_path):
    data_dir, runs = tmp_path / "data", tmp_path / "runs"
    gen.generate(data_dir, seed=42)
    args = ["score", "--data", str(data_dir), "--runs", str(runs), "--config", str(REPO_CONFIG)]
    args += ["--as-of", "2026-11-24"]
    assert cli.main(args) == 0
    assert (runs / "2026-11-24.csv").exists()
