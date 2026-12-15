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
class Config:
    weights: dict[str, float]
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
    personal = _parse_personal_domains(raw.get("personal_domains"), errors)
    aliases = _parse_aliases(raw.get("domain_aliases"), personal, errors)

    if errors:
        raise ConfigError(f"{source} is invalid:\n" + "\n".join(f"  - {e}" for e in errors))
    return Config(weights=weights, personal_domains=personal, domain_aliases=aliases)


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
        if not (isinstance(alias_raw, str) and alias_raw.strip() and isinstance(target_raw, str) and target_raw.strip()):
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
