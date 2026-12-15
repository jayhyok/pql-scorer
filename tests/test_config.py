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
    config = parse_config({"weights": WEIGHTS})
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
