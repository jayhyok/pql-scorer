import csv
import statistics
from collections import defaultdict
from datetime import date, timedelta

import pytest

from pql_scorer import cli
from pql_scorer import generate as gen

AS_OF = date(2026, 12, 1)
FEATURE_COLUMNS = ("snippets_used", "dictionary_words_added", "command_mode_used")

# The invariants below are meant to hold for any seed, not just the default, and are checked on each
# seed in this fixed list, so the tests are deterministic. Seeds outside the list are not checked.
# Seed 0 is included because it fails the stricter seed-42 training-play check kept separately below.
SEEDS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 42, 2026, 31337, 123456789)


def read(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def generated(tmp_path_factory, seed):
    out = tmp_path_factory.mktemp(f"data-seed-{seed}")
    gen.generate(out, seed=seed, as_of=AS_OF)
    return {name: read(out / f"{name}.csv") for name in ("accounts", "users", "events", "_truth")}


def user_domains(data):
    return {u["user_id"]: u["email"].split("@")[1].lower() for u in data["users"]}


def domain_patterns(data):
    return {t["domain"]: t["pattern"] for t in data["_truth"]}


@pytest.fixture(scope="module", params=SEEDS, ids=lambda seed: f"seed-{seed}")
def data(tmp_path_factory, request):
    return generated(tmp_path_factory, request.param)


@pytest.fixture(scope="module")
def domain_of_user(data):
    return user_domains(data)


@pytest.fixture(scope="module")
def pattern_of_domain(data):
    return domain_patterns(data)


@pytest.fixture(scope="module")
def data_seed_42(tmp_path_factory):
    """The default seed, which the documented scoring results use."""
    return generated(tmp_path_factory, 42)


def test_same_seed_gives_identical_files(tmp_path):
    gen.generate(tmp_path / "a", seed=7, as_of=AS_OF)
    gen.generate(tmp_path / "b", seed=7, as_of=AS_OF)
    gen.generate(tmp_path / "c", seed=8, as_of=AS_OF)
    for name in ("accounts.csv", "users.csv", "events.csv", "_truth.csv"):
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()
    assert (tmp_path / "a" / "events.csv").read_bytes() != (tmp_path / "c" / "events.csv").read_bytes()


def test_columns(tmp_path):
    gen.generate(tmp_path, seed=1, as_of=AS_OF)
    for name, columns in [
        ("accounts", gen.ACCOUNTS_COLUMNS),
        ("users", gen.USERS_COLUMNS),
        ("events", gen.EVENTS_COLUMNS),
    ]:
        header = (tmp_path / f"{name}.csv").read_text().splitlines()[0]
        assert header.split(",") == columns


def test_value_types(data):
    for a in data["accounts"]:
        assert int(a["employee_count"]) > 0
        assert a["has_open_opportunity"] in {"true", "false"}
    for u in data["users"]:
        assert u["plan"] in {"free", "pro"}
        assert date.fromisoformat(u["signup_date"]) <= date.fromisoformat(u["last_active_date"]) <= AS_OF
    history_start = AS_OF - timedelta(days=gen.HISTORY_DAYS - 1)
    for e in data["events"]:
        assert history_start <= date.fromisoformat(e["date"]) <= AS_OF
        assert int(e["words_dictated"]) >= 0
        assert 1 <= int(e["apps_used"]) <= 6
        assert all(int(e[c]) >= 0 for c in FEATURE_COLUMNS)


def test_ids_are_unique(data):
    assert len({u["user_id"] for u in data["users"]}) == len(data["users"])
    assert len({a["domain"] for a in data["accounts"]}) == len(data["accounts"])


def test_events_belong_to_real_users_after_signup(data):
    users = {u["user_id"]: u for u in data["users"]}
    last_seen = defaultdict(str)
    for e in data["events"]:
        assert e["user_id"] in users
        assert e["date"] >= users[e["user_id"]]["signup_date"]
        last_seen[e["user_id"]] = max(last_seen[e["user_id"]], e["date"])
    for user_id, last in last_seen.items():
        assert users[user_id]["last_active_date"] == last


def test_company_domains_are_reserved_example_domains(data, domain_of_user):
    assert all(a["domain"].endswith(".example") for a in data["accounts"])
    company_domains = set(domain_of_user.values()) - set(gen.PERSONAL_DOMAINS)
    assert company_domains and all(d.endswith(".example") for d in company_domains)


def test_personal_email_users_are_obviously_fake(data):
    personal = [u["email"] for u in data["users"] if u["email"].split("@")[1] in gen.PERSONAL_DOMAINS]
    assert len(personal) == gen.PERSONAL_USER_COUNT
    assert all(email.startswith("synthetic.user.") for email in personal)


def test_some_emails_use_mixed_case(data):
    assert any(u["email"] != u["email"].lower() for u in data["users"])


def test_every_pattern_is_planted(data, pattern_of_domain):
    counts = defaultdict(int)
    for t in data["_truth"]:
        counts[t["pattern"]] += 1
    for pattern in gen.PATTERNS:
        assert counts[pattern.name] == pattern.count
    assert counts["two_domains"] == 2  # canonical domain and alias


def test_open_opportunity_flag_matches_pattern(data, pattern_of_domain):
    for a in data["accounts"]:
        expected = pattern_of_domain[a["domain"]] == "open_opportunity"
        assert (a["has_open_opportunity"] == "true") == expected


def test_unmatched_and_alias_domains_have_users_but_no_account_row(data, domain_of_user, pattern_of_domain):
    account_domains = {a["domain"] for a in data["accounts"]}
    user_domains = set(domain_of_user.values())
    unmatched = {d for d, p in pattern_of_domain.items() if p == "not_in_accounts"}
    assert unmatched <= user_domains
    assert not unmatched & account_domains
    assert {gen.TWO_DOMAINS_CANONICAL, gen.TWO_DOMAINS_ALIAS} <= user_domains
    assert gen.TWO_DOMAINS_CANONICAL in account_domains
    assert gen.TWO_DOMAINS_ALIAS not in account_domains


def test_bad_size_fit_companies_are_tiny_or_huge(data, pattern_of_domain):
    sizes = [int(a["employee_count"]) for a in data["accounts"] if pattern_of_domain[a["domain"]] == "bad_size_fit"]
    assert sizes and all(s <= 4 or s >= 20_000 for s in sizes)


def _weekly_words(data, domain_of_user, pattern_of_domain, pattern):
    current = previous = 0
    for e in data["events"]:
        if pattern_of_domain.get(domain_of_user[e["user_id"]]) != pattern:
            continue
        age = (AS_OF - date.fromisoformat(e["date"])).days
        if age < 7:
            current += int(e["words_dictated"])
        elif age < 14:
            previous += int(e["words_dictated"])
    return current, previous


def test_hot_accounts_grow_and_declining_accounts_shrink(data, domain_of_user, pattern_of_domain):
    current, previous = _weekly_words(data, domain_of_user, pattern_of_domain, "hot_growing")
    assert current > 1.5 * previous
    current, previous = _weekly_words(data, domain_of_user, pattern_of_domain, "declining")
    assert current < previous


def _training_play_stats(data, domain_of_user, pattern_of_domain):
    """Per-domain words per event and feature use, plus the steady accounts' median words per event."""
    words = defaultdict(list)
    features = defaultdict(int)
    for e in data["events"]:
        domain = domain_of_user[e["user_id"]]
        words[domain].append(int(e["words_dictated"]))
        features[domain] += sum(int(e[c]) for c in FEATURE_COLUMNS)
    training = [d for d, p in pattern_of_domain.items() if p == "training_play"]
    steady = [d for d, p in pattern_of_domain.items() if p == "steady"]
    steady_median = statistics.median(statistics.mean(words[d]) for d in steady if words[d])
    return words, features, training, steady, steady_median


def test_training_play_accounts_dictate_heavily_but_skip_power_features(data, domain_of_user, pattern_of_domain):
    """Bounds chosen from an empirical sweep, checked on every seed in SEEDS.

    The generator is random, so these are not proven for all seeds. Each user's volume is drawn at
    random (2.5x the usual scale) and training accounts have only 5-10 users, so one account can land
    well under 2x the typical account. In a sweep of seeds 0-999, the lowest single account was 1.29x
    the steady median, the lowest pooled ratio 1.53x, and at least 93% of steady accounts used power
    features. The bounds below leave margin under those observed values.
    """
    words, features, training, steady, steady_median = _training_play_stats(data, domain_of_user, pattern_of_domain)

    assert len(training) == 3
    for domain in training:
        assert features[domain] <= 1  # near-zero power-feature use (the generator may add one stray snippet)
        assert statistics.mean(words[domain]) >= 1.2 * steady_median, domain
    pooled = statistics.mean(w for d in training for w in words[d])
    assert pooled >= 1.4 * steady_median
    # Elsewhere, power features are normal.
    assert sum(features[d] > 0 for d in steady) >= 0.8 * len(steady)


def test_training_play_on_the_default_seed_is_at_least_twice_a_steady_account(data_seed_42):
    """Seed 42 drives the documented results, so it keeps the original, stricter check."""
    words, features, training, steady, steady_median = _training_play_stats(
        data_seed_42, user_domains(data_seed_42), domain_patterns(data_seed_42)
    )
    assert len(training) == 3
    for domain in training:
        assert features[domain] <= 1
        assert statistics.mean(words[domain]) >= 2 * steady_median, domain
    assert all(features[d] > 0 for d in steady)


def test_cli_generate_writes_files(tmp_path, capsys):
    assert cli.main(["generate", "--seed", "3", "--out", str(tmp_path), "--as-of", "2026-11-01"]) == 0
    for name in ("accounts.csv", "users.csv", "events.csv", "_truth.csv"):
        assert (tmp_path / name).exists()
    assert "accounts" in capsys.readouterr().out
