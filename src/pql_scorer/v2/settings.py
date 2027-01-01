"""Settings for product signals v2, read from the ``v2`` block of ``config.yaml``.

Every value here is a prototype placeholder, not a verified fact. The as-of date, the 14-day
active window, the 10-day daily-user rule, the segments and their rules, and the default segment for a
missing count were chosen so the fixtures are deterministic and their boundaries are easy to test. In
particular the segment cutoffs are not verified Wispr territories.

**Segments (2026-12-29).** Every v2 alert rule belongs to a segment in ``v2.segments``: a label, an
employee range, an adoption rule (share, floor, cap; used only when ``adoption_alert`` is true), a
week-over-week growth signal, the listed needs that make a stated_need alert, and the ``meaningful_signal``
rules behind the high-intent alert (2026-12-31). ``high_fit`` has each segment's share of high-fit accounts
and says whether any new sign-up there alerts; the high-fit contact titles are shared. No segment name is written in the
rule code: ``segment_for`` looks up
an account's segment and returns that segment's rules, and the evaluator and the inbound matcher both use
it. So rules, and the segments themselves, change by editing config only.

Employee counts come in as raw text, so they can be missing or invalid. ``classify_employee_count``
says which. A missing count takes the configured default segment (``missing_employee_segment``) and
all its rules, but keeps the status "missing" and no employee number. An invalid count never gets a
segment; it gets ``invalid_count_rules`` (an adoption cap, a growth signal, its alert needs and signals).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime
from fractions import Fraction
from pathlib import Path

from pql_scorer.config import ConfigError, normalize_domain

SIZE_OK = "ok"
SIZE_MISSING = "missing"
SIZE_INVALID = "invalid"

HOT_SHARE = "share"  # daily users >= the segment's share of employees
HOT_FLOOR = "floor"  # the share would need fewer than the segment's floor: the floor applies
HOT_COUNT_ONLY = "count_only"  # a missing count: the default segment's floor, the only rule that needs no count
HOT_ANY_SIZE = "any_size"  # a cap: the segment's (the share would need more), or invalid_count_rules' only rule

REPLACED_KEYS = {  # v2 keys from before the segments list; a config that still has one is rejected
    "employee_bands": "segments (each segment's label, min and max)",
    "hot_min_daily_share_by_segment": "each segment's adoption.share",
    "hot_min_daily_users_floor": "each segment's adoption.floor",
    "hot_any_size_min_daily_users": "each segment's adoption.cap and invalid_count_rules.adoption.cap",
    "signal_min_wow_growth": "each segment's growth.min_wow_growth and invalid_count_rules.growth",
    "stated_needs": "stated_need_list (the master list) and each segment's stated_need_alerts",
    "closed_lost_pause_days": "each segment's (and invalid_count_rules') closed_lost_pause_days",
    "growth_lookback_days": "high_fit_contact_titles and each segment's high_fit (sign-ups, not 90-day growth, alert)",
    "warm_outbound": "high_fit_contact_titles and each segment's high_fit (real-time alerts, not a list)",
    "hot_small_org_under_employees": "the 50 floor (each segment's adoption.floor)",
    "hot_small_org_min_daily_users": "the 50 floor (each segment's adoption.floor)",
    "hot_min_daily_active_one_team": "the adoption rule (each segment's adoption block)",
}


@dataclass(frozen=True)
class EmployeeBand:
    label: str
    min_employees: int
    max_employees: int | None  # None: no upper bound (the last band)

    def contains(self, n: int) -> bool:
        return n >= self.min_employees and (self.max_employees is None or n <= self.max_employees)


@dataclass(frozen=True)
class SegmentRules:
    """One segment's alert rules, or ``invalid_count_rules`` (label None: no segment, no share or floor)."""

    label: str | None
    share: Fraction | None  # adoption: daily users >= share x employees, rounded up
    floor: int | None  # adoption: never fewer than this
    cap: int  # adoption: never more than this; this many daily users is hot whatever the size
    min_wow_growth: float  # growth signal: words up at least this much week over week (never an alert)
    stated_need_alerts: tuple[str, ...]  # listed needs that make a stated_need alert in this segment
    # The high-intent signals (2026-12-31, placeholders).
    click_window_days: int = 0  # admin_clicks: clicks in this many days, inclusive, ending on as-of
    click_features: tuple[str, ...] = ()  # admin_clicks: the Enterprise features that count
    min_workspaces: int = 0  # workspaces: at least this many ...
    min_active_people: int = 0  # ... each with at least this many people active in the active window
    spread_window_days: int = 0  # adoption_spread: sign-ups in this many days, inclusive, ending on as-of
    min_new_people: int = 0  # adoption_spread: at least this many of them outside the first workspace
    move_window_days: int = 0  # champion_move: the new sign-up is in this many days
    min_drop: Fraction = Fraction(1)  # usage_dip: this share fewer words than the week before, or more
    dip_min_people: int = 0  # usage_dip: the workspace had at least this many active people the week before
    high_fit_share: Fraction | None = None  # high-fit accounts: the top share by employee count; None: invalid count
    account_signups: bool = False  # any new user or workspace at a high-fit account alerts, not only a contact
    closed_lost_pause_days: int = 0  # a Closed Lost this many days before as-of, or fewer, pauses the account


@dataclass(frozen=True)
class Segment:
    band: EmployeeBand
    rules: SegmentRules

    @property
    def label(self) -> str:
        return self.band.label

    @property
    def min_employees(self) -> int:
        return self.band.min_employees

    @property
    def max_employees(self) -> int | None:
        return self.band.max_employees


@dataclass(frozen=True)
class SizeCheck:
    status: str  # SIZE_OK, SIZE_MISSING or SIZE_INVALID
    band: str | None  # the band label when SIZE_OK, the configured default when SIZE_MISSING, else None
    employees: int | None
    note: str


@dataclass(frozen=True)
class V2Settings:
    as_of: date
    active_window_days: int
    daily_active_min_days: int
    wow_interval_days: int
    segments: tuple[Segment, ...]  # placeholders; upward from 1, no gaps or overlaps, the last open-ended
    invalid_count_rules: SegmentRules  # for an invalid count, which has no segment
    missing_employee_segment: str  # placeholder default segment for a blank count; one of the labels
    personal_domains: frozenset[str]
    stated_need_list: tuple[str, ...]  # the one master list of allowed needs (placeholders, 2026-12-28)
    stated_need_other: str  # on the list, but never alerts
    draft_max_age_days: int = 3  # Day 6 (cut from v2); read from config, unused
    # Inbound routing (2026-12-30, placeholders, not verified Wispr policy).
    route_unique_domain: bool = False  # an unknown sender on a domain claimed by exactly one account routes there
    round_robin_unowned: bool = False  # an account with no current Sales owner gets a mock round-robin AE
    other_sales_keywords: tuple[str, ...] = ()  # "Other" text with one of these (and no support word) routes
    other_support_keywords: tuple[str, ...] = ()  # ... with one of these (and no sales word) goes to Support
    # Form, plans, opportunities and expansion (2026-12-30, placeholders; see config.yaml).
    form_options: dict = field(default_factory=dict)  # field name -> tuple of the allowed options
    plan_names: tuple[str, ...] = ()
    loss_reasons: tuple[str, ...] = ()
    expansion_help_topics: tuple[str, ...] = ()
    expansion_keywords: tuple[str, ...] = ()  # lower-cased
    # 2026-12-31 (placeholders; see config.yaml).
    route_new_company: bool = False  # an unknown sender on a domain no account claims routes by the form's size
    adoption_alert: bool = False  # the daily-use alert; off since the high-intent signals replaced it
    high_fit_titles: tuple[str, ...] = ()  # high-fit contacts: whole words in the title, lower-cased
    request_types: tuple[str, ...] = ()  # the example requests' allowed request types
    small_org_segment: str = ""  # "" when the small-org rule is off
    small_org_under: int = 0  # a Talk to Sales request from fewer employees than this goes to no rep

    @property
    def employee_bands(self) -> tuple[EmployeeBand, ...]:
        return tuple(g.band for g in self.segments)

    def rules_for(self, label: str) -> SegmentRules:
        return next(g.rules for g in self.segments if g.label == label)

    @property
    def history_days(self) -> int:
        """Days of usage a run needs: the active window, or two week-over-week intervals if longer."""
        return max(self.active_window_days, 2 * self.wow_interval_days)


def load_v2_settings(path: Path | str = "config.yaml") -> V2Settings:
    import yaml

    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text())
    except FileNotFoundError as exc:
        raise ConfigError(f"Config file not found: {path}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc
    return parse_v2_settings(raw, source=str(path))


def parse_v2_settings(raw: object, source: str = "config") -> V2Settings:
    """Read and check the ``v2`` block (plus the shared ``personal_domains`` list)."""
    if not isinstance(raw, dict):
        raise ConfigError(f"{source}: expected a mapping at the top level.")
    block = raw.get("v2")
    if not isinstance(block, dict):
        raise ConfigError(f"{source}: missing the v2 block.")
    errors: list[str] = []

    as_of = _as_of(block.get("as_of"), errors)
    window = _int(block, "active_window_days", errors, 1, 365)
    min_days = _int(block, "daily_active_min_days", errors, 1, 365)
    if window and min_days and min_days > window:
        errors.append(f"v2.daily_active_min_days ({min_days}) can't exceed v2.active_window_days ({window}).")
    for old, now in REPLACED_KEYS.items():
        if old in block:
            errors.append(f"v2.{old} was replaced by {now}; remove it.")
    wow = _int(block, "wow_interval_days", errors, 1, 365)
    adoption_alert = _bool(block, "adoption_alert", errors)
    titles = tuple(
        dict.fromkeys(" ".join(t.split()).casefold() for t in _text_list(block, "high_fit_contact_titles", errors))
    )
    request_types = _text_list(block, "request_types", errors)
    needs, other = _stated_need_list(block.get("stated_need_list"), block.get("stated_need_other"), errors)
    segments = _segments(block.get("segments"), needs, other, errors)
    labels = [g.label for g in segments]
    small_segment, small_under = _small_orgs(block, labels, errors)
    missing_segment = block.get("missing_employee_segment")
    if not isinstance(missing_segment, str) or missing_segment not in labels:
        errors.append(
            f"v2.missing_employee_segment: expected one of the segment labels {labels}, got {missing_segment!r}."
        )
    invalid_rules = _rule_block(block.get("invalid_count_rules"), "v2.invalid_count_rules", None, needs, other, errors)
    # Day 6 key: absent in a Day 3-5 config, so default to the documented placeholder 3; validate if present.
    draft_age = _int(block, "draft_max_age_days", errors, 0, 365) if "draft_max_age_days" in block else 3

    route_domain = _bool(block, "route_unique_domain", errors)
    round_robin = _bool(block, "round_robin_unowned", errors)
    sales_words, support_words = _other_keywords(block.get("other_need_keywords"), errors)
    form_options = _form_options(block.get("form_options"), errors)
    plan_names = _text_list(block, "plan_names", errors)
    loss_reasons = _text_list(block, "loss_reasons", errors)
    expansion_topics = _text_list(block, "expansion_help_topics", errors)
    unknown_topics = [t for t in expansion_topics if t not in form_options.get("help_topic", ())]
    if unknown_topics:
        errors.append(f"v2.expansion_help_topics: {unknown_topics!r} are not form_options.help_topic options.")
    expansion_words = tuple(" ".join(w.split()).casefold() for w in _text_list(block, "expansion_keywords", errors))
    new_company = _bool(block, "route_new_company", errors)

    personal = raw.get("personal_domains")
    if not isinstance(personal, list) or not all(isinstance(d, str) for d in personal):
        errors.append("personal_domains: expected a list of domains.")
        personal = []

    if errors:
        raise ConfigError(f"{source} is invalid:\n" + "\n".join(f"  - {e}" for e in errors))
    return V2Settings(
        as_of=as_of,
        active_window_days=window,
        daily_active_min_days=min_days,
        wow_interval_days=wow,
        segments=segments,
        invalid_count_rules=invalid_rules,
        missing_employee_segment=missing_segment,
        personal_domains=frozenset(normalize_domain(d) for d in personal),
        stated_need_list=needs,
        stated_need_other=other,
        draft_max_age_days=draft_age,
        route_unique_domain=route_domain,
        round_robin_unowned=round_robin,
        other_sales_keywords=sales_words,
        other_support_keywords=support_words,
        form_options=form_options,
        plan_names=plan_names,
        loss_reasons=loss_reasons,
        expansion_help_topics=expansion_topics,
        expansion_keywords=expansion_words,
        route_new_company=new_company,
        adoption_alert=adoption_alert,
        high_fit_titles=titles,
        request_types=request_types,
        small_org_segment=small_segment,
        small_org_under=small_under,
    )


FORM_FIELDS = ("company_size", "number_of_users", "role", "help_topic")


def _text_list(block: dict, key: str, errors: list[str], where: str = "") -> tuple[str, ...]:
    """A non-empty list of unique, non-blank strings with no edge spaces."""
    value = block.get(key)
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(v, str) and v.strip() and v == v.strip() for v in value)
        or len(set(value)) != len(value)
    ):
        errors.append(f"{where or 'v2.' + key}: expected a non-empty list of unique, non-blank names, got {value!r}.")
        return ()
    return tuple(value)


def _form_options(raw: object, errors: list[str]) -> dict:
    """The live form's options, per field, as the user gave them (the live form as of 2026-12-29)."""
    if not isinstance(raw, dict) or set(raw) != set(FORM_FIELDS):
        errors.append(f"v2.form_options: expected exactly {', '.join(FORM_FIELDS)}, got {raw!r}.")
        return {}
    return {key: _text_list(raw, key, errors, f"v2.form_options.{key}") for key in FORM_FIELDS}


def _small_orgs(block: dict, labels: list[str], errors: list[str]) -> tuple[str, int]:
    """(segment, under_employees) for the small-org rule on Talk to Sales requests; null turns it off."""
    where = "v2.small_orgs"
    raw = block.get("small_orgs", "")
    if raw is None:
        return "", 0
    if not isinstance(raw, dict) or set(raw) != {"segment", "under_employees"}:
        errors.append(f"{where}: expected exactly segment and under_employees, or null, got {raw!r}.")
        return "", 0
    if raw["segment"] not in labels:
        errors.append(f"{where}.segment: expected one of the segment labels {labels}, got {raw['segment']!r}.")
    return str(raw["segment"]), _int(raw, "under_employees", errors, 2, 1_000_000, where)


def _bool(block: dict, key: str, errors: list[str]) -> bool:
    value = block.get(key)
    if not isinstance(value, bool):
        errors.append(f"v2.{key}: expected true or false, got {value!r}.")
        return False
    return value


def _other_keywords(raw: object, errors: list[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Two keyword lists for a stated need of "Other" (placeholders): sales-facing words route the request to
    the AE, support words send it to Support; neither or both leave it unclear, for RevOps. Lower-cased."""
    where = "v2.other_need_keywords"
    if not isinstance(raw, dict) or set(raw) != {"sales", "support"}:
        errors.append(f"{where}: expected exactly sales and support, got {raw!r}.")
        return (), ()
    lists = []
    for key in ("sales", "support"):
        words = raw[key]
        if not isinstance(words, list) or not words or not all(isinstance(w, str) and w.strip() for w in words):
            errors.append(f"{where}.{key}: expected a non-empty list of words or phrases, got {words!r}.")
            lists.append(())
            continue
        lists.append(tuple(dict.fromkeys(" ".join(w.split()).casefold() for w in words)))
    both = sorted(set(lists[0]) & set(lists[1]))
    if both:
        errors.append(f"{where}: {both!r} on both lists; a word can only point one way.")
    return lists[0], lists[1]


def _stated_need_list(value: object, other: object, errors: list[str]) -> tuple[tuple[str, ...], str]:
    """The master list of stated needs: non-blank strings, unique ignoring case, with no ";" (which
    separates needs in one request), and ``stated_need_other`` on the list."""
    where = "v2.stated_need_list"
    if not isinstance(value, list) or not value:
        errors.append(f"{where}: expected a non-empty list of needs.")
        return (), ""
    bad = [v for v in value if not isinstance(v, str) or not v.strip() or ";" in v or v != v.strip()]
    if bad:
        errors.append(f"{where}: each need must be non-blank text without ';' or edge spaces; got {bad!r}.")
        return (), ""
    folded = [v.casefold() for v in value]
    if len(set(folded)) != len(folded):
        errors.append(f"{where}: needs must be unique, ignoring case; got {value!r}.")
    if not isinstance(other, str) or other not in value:
        errors.append(f"v2.stated_need_other: expected one of {where}, got {other!r}.")
        other = ""
    return tuple(value), other


def _segments(raw: object, needs: tuple[str, ...], other: str, errors: list[str]) -> tuple[Segment, ...]:
    """Each segment: label, min, max and its three rule blocks. Bands as ``_bands`` checks them."""
    where = "v2.segments"
    if not isinstance(raw, list) or not raw:
        errors.append(f"{where}: expected a non-empty list of segments.")
        return ()
    keys = {
        "label",
        "min",
        "max",
        "adoption",
        "growth",
        "stated_need_alerts",
        "meaningful_signal",
        "high_fit",
        "closed_lost_pause_days",
    }
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append(f"{where}[{i}]: expected a mapping.")
            return ()
        name = item.get("label", i)
        missing, extra = sorted(keys - set(item)), sorted(set(item) - keys)
        if missing or extra:
            errors.append(f"{where}[{name}]: missing {missing}, unknown {extra}; expected exactly {sorted(keys)}.")
            return ()
    bands = _bands([{k: item[k] for k in ("label", "min", "max")} for item in raw], errors)
    if len(bands) != len(raw):
        return ()
    segments = []
    for band, item in zip(bands, raw, strict=True):
        rules = _rule_block(item, f"{where}[{band.label}]", band.label, needs, other, errors)
        segments.append(Segment(band, rules))
    return tuple(segments)


def _rule_block(
    raw: object,
    where: str,
    label: str | None,
    needs: tuple[str, ...],
    other: str,
    errors: list[str],
) -> SegmentRules:
    """A segment's rules (``label`` set: adoption share, floor and cap) or invalid_count_rules (``label`` None:
    adoption cap only, since an invalid count has no size to take a share of)."""
    empty = SegmentRules(label, None, None, 0, 0.0, ())
    if not isinstance(raw, dict):
        errors.append(f"{where}: expected adoption, growth, stated_need_alerts and meaningful_signal.")
        return empty
    blocks = ("adoption", "growth", "stated_need_alerts", "meaningful_signal", "closed_lost_pause_days")
    for block in blocks:
        if block not in raw:
            errors.append(f"{where}: missing {block}.")
    if label is None and set(raw) != set(blocks):
        errors.append(f"{where}: expected exactly {', '.join(blocks)}.")
    adoption = raw.get("adoption")
    want = {"share", "floor", "cap"} if label is not None else {"cap"}
    share = floor = None
    cap = 0
    if not isinstance(adoption, dict) or set(adoption) != want:
        got = sorted(adoption) if isinstance(adoption, dict) else adoption
        errors.append(f"{where}.adoption: expected exactly {sorted(want)}, got {got!r}.")
    else:
        cap = _int(adoption, "cap", errors, 1, 1_000_000, f"{where}.adoption")
        if label is not None:
            value = adoption["share"]
            ok = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
            if not ok or not 0 < value <= 1:
                errors.append(f"{where}.adoption.share: expected a number above 0 and at most 1, got {value!r}.")
            else:
                share = Fraction(str(value))
            floor = _int(adoption, "floor", errors, 1, 1_000_000, f"{where}.adoption")
            if cap and floor and cap < floor:
                errors.append(f"{where}.adoption.cap ({cap}) can't be below its floor ({floor}).")
    growth = raw.get("growth")
    min_growth = 0.0
    if not isinstance(growth, dict) or set(growth) != {"min_wow_growth"}:
        errors.append(f"{where}.growth: expected exactly min_wow_growth, got {growth!r}.")
    else:
        value = growth["min_wow_growth"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            errors.append(f"{where}.growth.min_wow_growth: expected a number of at least 0, got {value!r}.")
        else:
            min_growth = float(value)
    alert_needs = raw.get("stated_need_alerts")
    chosen: tuple[str, ...] = ()
    if not isinstance(alert_needs, list):
        errors.append(f"{where}.stated_need_alerts: expected a list of needs from stated_need_list.")
    else:
        unknown = [n for n in alert_needs if n not in needs]
        if unknown:
            errors.append(f"{where}.stated_need_alerts: {unknown!r} not on stated_need_list.")
        if other and other in alert_needs:
            errors.append(f"{where}.stated_need_alerts: {other!r} never alerts; remove it.")
        folded = [str(n).casefold() for n in alert_needs]
        if len(set(folded)) != len(folded):
            errors.append(f"{where}.stated_need_alerts: needs must be unique; got {alert_needs!r}.")
        chosen = tuple(n for n in alert_needs if isinstance(n, str))
    signal_rules = _signal_rules(raw.get("meaningful_signal"), f"{where}.meaningful_signal", errors)
    high_fit, any_signup = None, False
    if label is not None:  # invalid_count_rules has none: an invalid count makes no high-fit alert
        raw_fit = raw.get("high_fit")
        if not isinstance(raw_fit, dict) or set(raw_fit) != {"account_share", "account_signups"}:
            errors.append(f"{where}.high_fit: expected exactly account_share and account_signups, got {raw_fit!r}.")
        else:
            high_fit = _share(raw_fit["account_share"], f"{where}.high_fit.account_share", errors)
            any_signup = raw_fit["account_signups"]
            if not isinstance(any_signup, bool):
                errors.append(f"{where}.high_fit.account_signups: expected true or false, got {any_signup!r}.")
    pause_days = _int(raw, "closed_lost_pause_days", errors, 0, 3650, where) if "closed_lost_pause_days" in raw else 0
    return SegmentRules(
        label,
        share,
        floor,
        cap,
        min_growth,
        chosen,
        *signal_rules,
        high_fit_share=high_fit,
        account_signups=any_signup,
        closed_lost_pause_days=pause_days,
    )


def _share(value: object, where: str, errors: list[str]) -> Fraction:
    """A share above 0 and at most 1, exactly as configured."""
    ok = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
    if not ok or not 0 < value <= 1:
        errors.append(f"{where}: expected a number above 0 and at most 1, got {value!r}.")
        return Fraction(1)
    return Fraction(str(value))


SIGNAL_KEYS = {  # each segment's meaningful_signal block: every signal and its settings
    "admin_clicks": {"window_days", "features"},
    "workspaces": {"min_workspaces", "min_active_people"},
    "adoption_spread": {"window_days", "min_new_people"},
    "champion_move": {"window_days"},
    "usage_dip": {"min_drop", "min_active_people"},
}


def _signal_rules(raw: object, where: str, errors: list[str]) -> tuple:
    """The values of a rule block's ``meaningful_signal``, in ``SegmentRules`` order (2026-12-31, placeholders)."""
    empty = (0, (), 0, 0, 0, 0, 0, Fraction(1), 0)
    if not isinstance(raw, dict) or set(raw) != set(SIGNAL_KEYS):
        errors.append(f"{where}: expected exactly {sorted(SIGNAL_KEYS)}, got {raw!r}.")
        return empty
    for name, keys in SIGNAL_KEYS.items():
        if not isinstance(raw[name], dict) or set(raw[name]) != keys:
            errors.append(f"{where}.{name}: expected exactly {sorted(keys)}, got {raw[name]!r}.")
            return empty

    def whole(name: str, key: str, high: int) -> int:
        return _int(raw[name], key, errors, 1, high, f"{where}.{name}")

    return (
        whole("admin_clicks", "window_days", 365),
        _text_list(raw["admin_clicks"], "features", errors, f"{where}.admin_clicks.features"),
        whole("workspaces", "min_workspaces", 10_000),
        whole("workspaces", "min_active_people", 1_000_000),
        whole("adoption_spread", "window_days", 365),
        whole("adoption_spread", "min_new_people", 1_000_000),
        whole("champion_move", "window_days", 365),
        _share(raw["usage_dip"]["min_drop"], f"{where}.usage_dip.min_drop", errors),
        whole("usage_dip", "min_active_people", 1_000_000),
    )


def segment_for(value: object, s: V2Settings) -> tuple[SizeCheck, SegmentRules]:
    """The one segment lookup, used by the evaluator, the inbound matcher and the generator: the account's
    size check and the rules it gets. A counted size gets its segment's rules; a missing count the default
    segment's (all of them); an invalid count ``invalid_count_rules`` and no segment."""
    size = classify_employee_count(value, s.employee_bands, s.missing_employee_segment)
    if size.status == SIZE_INVALID:
        return size, s.invalid_count_rules
    return size, s.rules_for(size.band)


def classify_employee_count(
    value: object, bands: tuple[EmployeeBand, ...], missing_segment: str | None = None
) -> SizeCheck:
    """Put a raw employee count in a band, or say it is missing or invalid.

    A missing count gets ``missing_segment`` as its band (pass ``V2Settings.missing_employee_segment``;
    the evaluator does), with status SIZE_MISSING and no employee number, so penetration stays unknown.

    Accepted: a whole number of at least 1, as an int or as plain digits with optional
    surrounding spaces (``"400"``, ``" 400 "``). Missing: None or blank text. Invalid: anything
    else, including 0, negatives, decimals (``"12.5"``, ``3.0``), signs (``"+5"``), thousands
    separators (``"1,200"``), words and booleans. Nothing invalid is rounded or guessed.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        note = f"no employee count; default segment {missing_segment}" if missing_segment else "no employee count"
        return SizeCheck(SIZE_MISSING, missing_segment, None, note)
    if isinstance(value, bool):
        return SizeCheck(SIZE_INVALID, None, None, f"not a whole number: {value!r}")
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        n = int(value.strip())
    elif (
        isinstance(value, str)
        and value.strip().startswith("-")
        and value.strip()[1:].isascii()
        and value.strip()[1:].isdigit()
    ):
        n = int(value.strip())  # a negative whole number: reported below as "must be at least 1"
    else:
        return SizeCheck(SIZE_INVALID, None, None, f"not a whole number: {value!r}")
    if n < 1:
        return SizeCheck(SIZE_INVALID, None, n, f"must be at least 1, got {n}")
    for band in bands:
        if band.contains(n):
            return SizeCheck(SIZE_OK, band.label, n, f"{n} employees")
    return SizeCheck(SIZE_INVALID, None, n, f"no band covers {n}")


@dataclass(frozen=True)
class HotThreshold:
    rule: str  # HOT_SHARE, HOT_FLOOR, HOT_COUNT_ONLY or HOT_ANY_SIZE
    min_daily: int  # distinct daily users needed for hot
    share: Fraction | None  # the segment's share, for HOT_SHARE only

    def met(self, daily_users: int) -> bool:
        return daily_users >= self.min_daily


def hot_threshold(size: SizeCheck, rules: SegmentRules) -> HotThreshold:
    """Daily users an account needs to be hot under its segment's adoption rule (placeholders, not verified
    Wispr policy): the segment's share of the employee count, rounded up, but never below its floor and
    never above its cap. With the repo values (every segment 20%, 50, 1,000): 50 up to 250 employees, 20%
    from 250 to 5,000, and 1,000 above that. A tie keeps the share's wording (20% of 249 is 49.8, rounded up
    to 50). A missing count has no employee number, so it takes the default segment's floor. An invalid count
    has only ``invalid_count_rules``' cap (the evaluator routes that alert and still sends the size to review).
    """
    cap = HotThreshold(HOT_ANY_SIZE, rules.cap, None)
    if size.status == SIZE_INVALID or rules.share is None or rules.floor is None:
        return cap
    if size.status != SIZE_OK or size.employees is None:
        return HotThreshold(HOT_COUNT_ONLY, rules.floor, None)
    share = rules.share
    need = -(-share.numerator * size.employees // share.denominator)  # ceiling, in exact integers
    if need < rules.floor:
        return HotThreshold(HOT_FLOOR, rules.floor, share)
    if need > cap.min_daily:
        return cap
    return HotThreshold(HOT_SHARE, need, share)


def _as_fraction(value: object) -> Fraction:
    """Exact value of a configured share: 0.2 means 1/5, not the nearest binary float."""
    return value if isinstance(value, Fraction) else Fraction(str(value))


def _as_of(value: object, errors: list[str]) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    errors.append(f"v2.as_of: expected a date like 2026-12-15, got {value!r}.")
    return date.min


def _int(block: dict, key: str, errors: list[str], low: int, high: int, where: str = "v2") -> int:
    value = block.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        errors.append(f"{where}.{key}: expected a whole number from {low} to {high}, got {value!r}.")
        return 0
    return value


def _bands(raw: object, errors: list[str]) -> tuple[EmployeeBand, ...]:
    """Segment bands must start at 1, run upward with no gap or overlap, and end with one open band."""
    where = "v2.segments"
    if not isinstance(raw, list) or not raw:
        errors.append(f"{where}: expected a non-empty list of {{label, min, max}}.")
        return ()
    bands: list[EmployeeBand] = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or set(item) != {"label", "min", "max"}:
            errors.append(f"{where}[{i}]: expected exactly label, min and max.")
            return ()
        label, low, high = item["label"], item["min"], item["max"]
        if not isinstance(label, str) or not label.strip():
            errors.append(f"{where}[{i}].label: expected text.")
            return ()
        if isinstance(low, bool) or not isinstance(low, int):
            errors.append(f"{where}[{i}].min: expected a whole number, got {low!r}.")
            return ()
        if high is not None and (isinstance(high, bool) or not isinstance(high, int) or high < low):
            errors.append(f"{where}[{i}].max: expected a whole number of at least min, or null, got {high!r}.")
            return ()
        bands.append(EmployeeBand(label.strip(), low, high))

    if bands[0].min_employees != 1:
        errors.append(f"{where}: the first segment must start at 1, not {bands[0].min_employees}.")
    for prev, band in zip(bands, bands[1:], strict=False):
        if prev.max_employees is None:
            errors.append(f"{where}: only the last segment can have max: null ({prev.label!r} does).")
        elif band.min_employees != prev.max_employees + 1:
            errors.append(
                f"{where}: {band.label!r} must start at {prev.max_employees + 1}, right after {prev.label!r} "
                f"(no gaps or overlaps), not {band.min_employees}."
            )
    if bands[-1].max_employees is not None:
        errors.append(f"{where}: the last segment must have max: null so every size is covered.")
    labels = [b.label.casefold() for b in bands]
    if len(set(labels)) != len(labels):
        errors.append(f"{where}: segment labels must be unique, ignoring case.")
    return tuple(bands)
