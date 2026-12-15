"""Load and validate ``config.yaml``.

``parse_config`` does all the checking on plain Python data; ``load_config`` only
reads the YAML file and hands the result to it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

WEIGHT_NAMES = ("active_users_14d", "wow_growth", "paid_share", "size_fit")
WEIGHT_SUM_TOLERANCE = 1e-6


class ConfigError(ValueError):
    """config.yaml is missing, unreadable or invalid."""


@dataclass(frozen=True)
class Scoring:
    top_n: int  # how many accounts make the list
    min_active_users: int  # accounts with fewer active users in 14 days are left out
    active_users_cap: int  # this many active users earns full marks
    growth_cap: float  # this week-over-week growth (1.0 = +100%) earns full marks
    growth_floor_words: int  # last week's words count as at least this, so tiny bases don't look explosive


@dataclass(frozen=True)
class SizeBand:
    up_to: int | None  # largest employee count in the band; None = no upper limit
    fit: float


@dataclass(frozen=True)
class Training:
    min_words_per_user: float  # average words per active user per active day, last 14 days
    max_feature_adoption: float  # share of active users who touched any power feature


@dataclass(frozen=True)
class Config:
    weights: dict[str, float]
    scoring: Scoring
    size_bands: tuple[SizeBand, ...]
    training: Training
    personal_domains: frozenset[str] = field(default_factory=frozenset)
    domain_aliases: dict[str, str] = field(default_factory=dict)  # alias -> canonical domain


def load_config(path: Path | str = "config.yaml") -> Config:
    try:
        import yaml
    except ImportError as exc:
        raise ConfigError("Reading config.yaml needs PyYAML. Add it with `uv add pyyaml`.") from exc

    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text())
    except FileNotFoundError as exc:
        raise ConfigError(f"Config file not found: {path}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc
    return parse_config(raw, source=str(path))


def parse_config(raw: object, source: str = "config") -> Config:
    """Validate raw config data. Every problem found is reported in one ConfigError."""
    if not isinstance(raw, dict):
        raise ConfigError(f"{source}: expected a mapping at the top level.")

    errors: list[str] = []
    weights = _parse_weights(raw.get("weights"), errors)
    scoring = _parse_scoring(raw.get("scoring"), errors)
    size_bands = _parse_size_bands(raw.get("size_bands"), errors)
    training = _parse_training(raw.get("training"), errors)
    personal = _parse_personal_domains(raw.get("personal_domains"), errors)
    aliases = _parse_aliases(raw.get("domain_aliases"), personal, errors)

    if errors:
        raise ConfigError(f"{source} is invalid:\n" + "\n".join(f"  - {e}" for e in errors))
    return Config(
        weights=weights,
        scoring=scoring,
        size_bands=size_bands,
        training=training,
        personal_domains=personal,
        domain_aliases=aliases,
    )


def normalize_domain(domain: str) -> str:
    return domain.strip().lower()


def _parse_weights(raw: object, errors: list[str]) -> dict[str, float]:
    if not isinstance(raw, dict):
        errors.append(f"weights: expected a mapping with {', '.join(WEIGHT_NAMES)}.")
        return {}

    missing = [name for name in WEIGHT_NAMES if name not in raw]
    unknown = sorted(str(name) for name in raw if name not in WEIGHT_NAMES)
    if missing:
        errors.append(f"weights: missing {', '.join(missing)}.")
    if unknown:
        errors.append(f"weights: unknown {', '.join(unknown)} (expected {', '.join(WEIGHT_NAMES)}).")

    weights: dict[str, float] = {}
    for name in WEIGHT_NAMES:
        if name not in raw:
            continue
        value = raw[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            errors.append(f"weights.{name}: expected a number, got {value!r}.")
        elif not 0 <= value <= 1:
            errors.append(f"weights.{name}: must be between 0 and 1, got {value}.")
        else:
            weights[name] = float(value)

    if not missing and not unknown and len(weights) == len(WEIGHT_NAMES):
        total = sum(weights.values())
        if abs(total - 1) > WEIGHT_SUM_TOLERANCE:
            errors.append(f"weights: must add up to 1, but add up to {total:g}.")
    return weights


def _number(
    section: dict,
    key: str,
    where: str,
    errors: list[str],
    *,
    integer: bool = False,
    minimum: float = 0,
    maximum: float | None = None,
    above_minimum: bool = False,
) -> float | None:
    """A validated number from ``section[key]``, or None (with an error) if it's missing or bad."""
    if key not in section:
        errors.append(f"{where}.{key}: missing.")
        return None
    value = section[key]
    kind = "whole number" if integer else "number"
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or (integer and not isinstance(value, int))
        or not math.isfinite(value)
    ):
        errors.append(f"{where}.{key}: expected a {kind}, got {value!r}.")
        return None
    if value < minimum or (above_minimum and value == minimum):
        errors.append(f"{where}.{key}: must be {'above' if above_minimum else 'at least'} {minimum}, got {value}.")
        return None
    if maximum is not None and value > maximum:
        errors.append(f"{where}.{key}: must be at most {maximum}, got {value}.")
        return None
    return value


def _section(raw: object, where: str, keys: tuple[str, ...], errors: list[str]) -> dict | None:
    if not isinstance(raw, dict):
        errors.append(f"{where}: expected a mapping with {', '.join(keys)}.")
        return None
    unknown = sorted(str(k) for k in raw if k not in keys)
    if unknown:
        errors.append(f"{where}: unknown {', '.join(unknown)} (expected {', '.join(keys)}).")
    return raw


def _parse_scoring(raw: object, errors: list[str]) -> Scoring:
    keys = ("top_n", "min_active_users", "active_users_cap", "growth_cap", "growth_floor_words")
    section = _section(raw, "scoring", keys, errors)
    if section is None:
        return Scoring(25, 1, 1, 1.0, 1)  # placeholder; parse_config raises because errors is non-empty
    values = [
        _number(section, "top_n", "scoring", errors, integer=True, minimum=1),
        _number(section, "min_active_users", "scoring", errors, integer=True, minimum=1),
        _number(section, "active_users_cap", "scoring", errors, integer=True, minimum=1),
        _number(section, "growth_cap", "scoring", errors, minimum=0, above_minimum=True),
        _number(section, "growth_floor_words", "scoring", errors, integer=True, minimum=1),
    ]
    if any(v is None for v in values):
        return Scoring(25, 1, 1, 1.0, 1)
    top_n, min_active, cap, growth_cap, floor = values
    return Scoring(int(top_n), int(min_active), int(cap), float(growth_cap), int(floor))


def _parse_size_bands(raw: object, errors: list[str]) -> tuple[SizeBand, ...]:
    shape = "a list of {up_to: <employees or null>, fit: <0 to 1>}, smallest first, last one up_to: null"
    if not isinstance(raw, list) or not raw:
        errors.append(f"size_bands: expected {shape}.")
        return ()

    bands: list[SizeBand] = []
    for i, item in enumerate(raw):
        where = f"size_bands[{i}]"
        section = _section(item, where, ("up_to", "fit"), errors)
        if section is None:
            continue
        fit = _number(section, "fit", where, errors, maximum=1)
        up_to = section.get("up_to", "missing")
        if up_to == "missing":
            errors.append(f"{where}.up_to: missing (use null for no upper limit).")
            continue
        if up_to is not None:
            up_to = _number(section, "up_to", where, errors, integer=True, minimum=0)
            if up_to is None:
                continue
        if fit is not None:
            bands.append(SizeBand(None if up_to is None else int(up_to), float(fit)))

    if len(bands) == len(raw):
        limits = [b.up_to for b in bands]
        if limits[-1] is not None:
            errors.append("size_bands: the last band must have up_to: null so every size is covered.")
        if any(limit is None for limit in limits[:-1]):
            errors.append("size_bands: only the last band can have up_to: null.")
        finite = [limit for limit in limits if limit is not None]
        if finite != sorted(set(finite)):
            errors.append("size_bands: up_to values must increase from one band to the next.")
    return tuple(bands)


def _parse_training(raw: object, errors: list[str]) -> Training:
    section = _section(raw, "training", ("min_words_per_user", "max_feature_adoption"), errors)
    if section is None:
        return Training(0.0, 0.0)
    words = _number(section, "min_words_per_user", "training", errors, minimum=0, above_minimum=True)
    adoption = _number(section, "max_feature_adoption", "training", errors, maximum=1)
    return Training(float(words or 0), float(adoption or 0))


def _parse_personal_domains(raw: object, errors: list[str]) -> frozenset[str]:
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or not all(isinstance(d, str) and d.strip() for d in raw):
        errors.append("personal_domains: expected a list of domain names.")
        return frozenset()
    return frozenset(normalize_domain(d) for d in raw)


def _parse_aliases(raw: object, personal: frozenset[str], errors: list[str]) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        errors.append("domain_aliases: expected a mapping of alias domain to main domain.")
        return {}

    aliases: dict[str, str] = {}
    for alias_raw, target_raw in raw.items():
        if not (
            isinstance(alias_raw, str) and alias_raw.strip() and isinstance(target_raw, str) and target_raw.strip()
        ):
            errors.append(f"domain_aliases: {alias_raw!r}: {target_raw!r} must map a domain name to a domain name.")
            continue
        alias, target = normalize_domain(alias_raw), normalize_domain(target_raw)
        if alias in aliases:
            errors.append(f"domain_aliases: {alias} is listed more than once.")
        elif alias == target:
            errors.append(f"domain_aliases: {alias} points to itself.")
        else:
            aliases[alias] = target

    for alias, target in aliases.items():
        if target in aliases:
            errors.append(
                f"domain_aliases: {alias} -> {target}, but {target} is itself an alias "
                f"(of {aliases[target]}). Point {alias} straight at the main domain; chains aren't allowed."
            )
        for domain in (alias, target):
            if domain in personal:
                errors.append(f"domain_aliases: {alias} -> {target} uses personal domain {domain}.")
    return aliases
