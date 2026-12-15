from pathlib import Path

import pytest

from conftest import WEIGHTS, raw_config
from pql_scorer.config import ConfigError, load_config, parse_config

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def test_valid_config_is_parsed_and_normalized():
    config = parse_config(
        raw_config(personal_domains=["Gmail.com "], domain_aliases={" AcmeIO.EXAMPLE": "ACME.example"})
    )
    assert config.weights == WEIGHTS
    assert config.personal_domains == {"gmail.com"}
    assert config.domain_aliases == {"acmeio.example": "acme.example"}


def test_aliases_and_personal_domains_are_optional():
    raw = raw_config()
    del raw["domain_aliases"], raw["personal_domains"]
    config = parse_config(raw)
    assert config.domain_aliases == {}
    assert config.personal_domains == frozenset()


# --- weights ---------------------------------------------------------------


def test_missing_weight_is_rejected():
    weights = dict(WEIGHTS)
    del weights["size_fit"]
    with pytest.raises(ConfigError, match="missing size_fit"):
        parse_config(raw_config(weights=weights))


def test_unknown_weight_is_rejected():
    with pytest.raises(ConfigError, match="unknown seats"):
        parse_config(raw_config(weights={**WEIGHTS, "seats": 0.0}))


def test_weights_must_add_up_to_one():
    with pytest.raises(ConfigError, match="add up to 1.1"):
        parse_config(raw_config(weights={**WEIGHTS, "size_fit": 0.3}))


def test_weights_that_add_up_to_one_with_float_rounding_pass():
    parse_config(raw_config(weights={"active_users_14d": 0.1, "wow_growth": 0.2, "paid_share": 0.3, "size_fit": 0.4}))


@pytest.mark.parametrize("value", ["0.35", True, None, float("nan"), -0.1, 1.5])
def test_bad_weight_values_are_rejected(value):
    with pytest.raises(ConfigError, match="weights.active_users_14d"):
        parse_config(raw_config(weights={**WEIGHTS, "active_users_14d": value}))


def test_weights_section_must_exist():
    with pytest.raises(ConfigError, match="weights: expected a mapping"):
        parse_config({"personal_domains": []})


# --- domain aliases --------------------------------------------------------


@pytest.mark.parametrize(
    ("aliases", "message"),
    [
        ({"acmeio.example": "acmeco.example", "acmeco.example": "acme.example"}, "chains aren't allowed"),
        ({"acme.example": "acme.example"}, "points to itself"),
        ({"Acmeio.example": "acme.example", "acmeio.example": "acme.example"}, "listed more than once"),
        ({"gmail.com": "acme.example"}, "uses personal domain gmail.com"),
        ({"acmeio.example": "outlook.com"}, "uses personal domain outlook.com"),
        ({"acmeio.example": ""}, "must map a domain name to a domain name"),
        ({"acmeio.example": ["acme.example"]}, "must map a domain name to a domain name"),
    ],
)
def test_bad_aliases_are_rejected(aliases, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(raw_config(domain_aliases=aliases))


def test_aliases_must_be_a_mapping():
    with pytest.raises(ConfigError, match="domain_aliases: expected a mapping"):
        parse_config(raw_config(domain_aliases=["acmeio.example"]))


def test_every_problem_is_reported_at_once():
    with pytest.raises(ConfigError) as excinfo:
        parse_config(raw_config(weights={**WEIGHTS, "size_fit": 0.9}, domain_aliases={"acme.example": "acme.example"}))
    message = str(excinfo.value)
    assert "add up to 1" in message
    assert "points to itself" in message


def test_top_level_must_be_a_mapping():
    with pytest.raises(ConfigError, match="mapping at the top level"):
        parse_config(["weights"])


# --- the real config.yaml (needs PyYAML) ------------------------------------


def test_repo_config_yaml_is_valid():
    pytest.importorskip("yaml", reason="PyYAML is not installed yet")
    config = load_config(REPO_CONFIG)
    assert set(config.weights) == set(WEIGHTS)
    assert "gmail.com" in config.personal_domains


# --- scoring, size bands, training ------------------------------------------


def test_scoring_size_bands_and_training_are_parsed():
    config = parse_config(raw_config())
    assert config.scoring.top_n == 25
    assert config.scoring.growth_floor_words == 1000
    assert [b.up_to for b in config.size_bands] == [9, 49, 999, 4999, None]
    assert config.training.max_feature_adoption == 0.2


@pytest.mark.parametrize("section", ["scoring", "size_bands", "training"])
def test_sections_are_required(section):
    raw = raw_config()
    del raw[section]
    with pytest.raises(ConfigError, match=section):
        parse_config(raw)


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("top_n", 0, "top_n: must be at least 1"),
        ("top_n", 2.5, "top_n: expected a whole number"),
        ("min_active_users", True, "min_active_users: expected a whole number"),
        ("growth_cap", 0, "growth_cap: must be above 0"),
        ("growth_floor_words", -1, "growth_floor_words: must be at least 1"),
        ("bogus", 1, "scoring: unknown bogus"),
    ],
)
def test_bad_scoring_values_are_rejected(key, value, message):
    raw = raw_config()
    raw["scoring"][key] = value
    with pytest.raises(ConfigError, match=message):
        parse_config(raw)


def test_missing_scoring_value_is_rejected():
    raw = raw_config()
    del raw["scoring"]["top_n"]
    with pytest.raises(ConfigError, match="scoring.top_n: missing"):
        parse_config(raw)


@pytest.mark.parametrize(
    ("bands", "message"),
    [
        ([], "size_bands: expected"),
        ([{"up_to": 9, "fit": 0.5}], "last band must have up_to: null"),
        ([{"up_to": None, "fit": 0.5}, {"up_to": None, "fit": 0.5}], "only the last band"),
        ([{"up_to": 50, "fit": 0.5}, {"up_to": 10, "fit": 0.5}, {"up_to": None, "fit": 0.1}], "must increase"),
        ([{"up_to": 10, "fit": 0.5}, {"up_to": 10, "fit": 0.5}, {"up_to": None, "fit": 0.1}], "must increase"),
        ([{"up_to": None, "fit": 1.5}], "fit: must be at most 1"),
        ([{"fit": 0.5}], "up_to: missing"),
        ([{"up_to": None}], "fit: missing"),
    ],
)
def test_bad_size_bands_are_rejected(bands, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(raw_config(size_bands=bands))


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("min_words_per_user", 0, "must be above 0"),
        ("max_feature_adoption", 1.5, "must be at most 1"),
        ("max_feature_adoption", "low", "expected a number"),
    ],
)
def test_bad_training_values_are_rejected(key, value, message):
    raw = raw_config()
    raw["training"][key] = value
    with pytest.raises(ConfigError, match=f"training.{key}: {message}"):
        parse_config(raw)
