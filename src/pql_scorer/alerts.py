"""Product signals v1: four alerts, ranked, with a one-line reason and an owner.

This follows the case study's Q2 and Q3 slides:

* **Four alerts create the work.** Named account activity, team adoption, consolidation,
  and security or admin interest. Nothing else creates an alert.
* **Ranking factors only order it.** Self-paid upgrades, daily over weekly, work apps
  over personal, Flow + Notetaker over one product, words dictated, and target persona.
* **Fit decides the owner.** Named accounts go to their named AE first. Companies under
  ``self_serve_below_employees`` go to the self-serve path. Everyone else goes to the AE queue.
* **Explicit requests skip all of it.** A Talk to Sales request goes to a person to triage.

Every threshold and weight is in the ``alerts`` block of ``config.yaml``. The thresholds
are low-confidence starting points, to be calibrated on accounts that actually converted.
Only counts and app names are used, never what anyone dictated.
"""

from __future__ import annotations

import csv
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from pql_scorer.config import ConfigError, normalize_domain

ALERT_NAMES = ("named_account", "team_adoption", "consolidation", "security_interest")
ALERT_LABELS = {
    "named_account": "Named account activity",
    "team_adoption": "Team adoption",
    "consolidation": "Consolidation",
    "security_interest": "Security or admin interest",
}
NEXT_STEPS = {
    "named_account": "help the first user; find the buyer",
    "team_adoption": "reach that team's leader with their own usage",
    "consolidation": "offer an admin review: one plan, one bill, admin controls",
    "security_interest": "send the security pack up front; bring in IT",
}
RANKING_FACTORS = (
    "self_paid_upgrades",
    "daily_habit",
    "work_apps",
    "both_products",
    "words_dictated",
    "target_persona",
)
# Which ranking facts the reason line mentions first (the strongest openers first), and which
# alert's next step wins when several fire (the most specific play first).
REASON_ORDER = ("self_paid_upgrades", "both_products", "work_apps", "target_persona", "words_dictated", "daily_habit")
NEXT_STEP_PRIORITY = ("security_interest", "team_adoption", "consolidation", "named_account")
PRODUCT_DEPTH = {"both": 1.0, "flow": 0.5, "notetaker": 0.25}  # Flow + Notetaker, then Flow, then Notetaker
APP_LABELS = {"ide": "IDE", "work_email": "work email", "slack": "Slack", "teams": "Teams", "jira": "Jira"}


# --- settings ------------------------------------------------------------------


@dataclass(frozen=True)
class AlertSettings:
    window_days: int
    daily_min_days_per_week: float
    self_serve_below_employees: int
    named_lookback_days: int
    team_min_daily_users: int
    small_company_employees: int
    small_company_min_daily_users: int
    min_daily_share_of_employees: float
    min_paid_workspaces: int
    min_billing_owners: int
    security_events: frozenset[str]
    explicit_request_events: frozenset[str]
    work_apps: frozenset[str]
    target_departments: frozenset[str]
    target_titles: tuple[str, ...]
    weights: dict[str, float]
    self_paid_cap: int
    words_per_user_week_cap: int
    personal_domains: frozenset[str] = frozenset()
    domain_aliases: dict[str, str] = field(default_factory=dict)

    @property
    def daily_min_days(self) -> int:
        """Active days in the window that count as a daily user (5 a week over 14 days = 10)."""
        return math.ceil(self.daily_min_days_per_week * self.window_days / 7)


def load_alert_settings(path: Path | str = "config.yaml") -> AlertSettings:
    import yaml

    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text())
    except FileNotFoundError as exc:
        raise ConfigError(f"Config file not found: {path}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level.")
    return parse_alert_settings(raw, source=str(path))


def parse_alert_settings(raw: dict, source: str = "config") -> AlertSettings:
    """Read the ``alerts`` block (plus ``personal_domains`` and ``domain_aliases``) and check it."""
    block = raw.get("alerts")
    if not isinstance(block, dict):
        raise ConfigError(f"{source}: missing the alerts block.")
    errors: list[str] = []

    def num(section: dict, key: str, where: str, kind=float, low=0.0, high=math.inf):
        value = section.get(key) if isinstance(section, dict) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            errors.append(f"{where}.{key}: expected a number, got {value!r}.")
            return kind(low)
        if kind is int and value != int(value):
            errors.append(f"{where}.{key}: expected a whole number, got {value!r}.")
        if not low <= value <= high:
            errors.append(f"{where}.{key}: must be between {low} and {high}, got {value}.")
        return kind(value)

    def names(key: str) -> frozenset[str]:
        value = block.get(key)
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            errors.append(f"alerts.{key}: expected a list of names.")
            return frozenset()
        return frozenset(v.strip().lower() for v in value)

    team = block.get("team_adoption", {})
    small = team.get("small_company", {}) if isinstance(team, dict) else {}
    cons = block.get("consolidation", {})
    caps = block.get("ranking_caps", {})
    weights_raw = block.get("ranking_weights")
    weights: dict[str, float] = {}
    if not isinstance(weights_raw, dict):
        errors.append(f"alerts.ranking_weights: expected a mapping with {', '.join(RANKING_FACTORS)}.")
    else:
        missing = [f for f in RANKING_FACTORS if f not in weights_raw]
        unknown = sorted(str(f) for f in weights_raw if f not in RANKING_FACTORS)
        if missing:
            errors.append(f"alerts.ranking_weights: missing {', '.join(missing)}.")
        if unknown:
            errors.append(f"alerts.ranking_weights: unknown {', '.join(unknown)}.")
        for factor in RANKING_FACTORS:
            if factor in weights_raw:
                weights[factor] = num(weights_raw, factor, "alerts.ranking_weights", float, 0, 1)
        if not missing and not unknown and abs(sum(weights.values()) - 1) > 1e-6:
            errors.append(f"alerts.ranking_weights: must add up to 1, got {sum(weights.values()):g}.")

    titles = block.get("target_titles", [])
    if not isinstance(titles, list) or not all(isinstance(t, str) for t in titles):
        errors.append("alerts.target_titles: expected a list of title phrases.")
        titles = []

    personal = raw.get("personal_domains") or []
    aliases = raw.get("domain_aliases") or {}
    settings = AlertSettings(
        window_days=num(block, "window_days", "alerts", int, 7, 90),
        daily_min_days_per_week=num(block, "daily_min_days_per_week", "alerts", float, 1, 7),
        self_serve_below_employees=num(block, "self_serve_below_employees", "alerts", int, 0, 1_000_000),
        named_lookback_days=num(block, "named_lookback_days", "alerts", int, 1, 90),
        team_min_daily_users=num(team, "min_daily_users_one_team", "alerts.team_adoption", int, 1, 100_000),
        small_company_employees=num(small, "under_employees", "alerts.team_adoption.small_company", int, 1, 1e6),
        small_company_min_daily_users=num(small, "min_daily_users", "alerts.team_adoption.small_company", int, 1, 1e5),
        min_daily_share_of_employees=num(team, "min_daily_share_of_employees", "alerts.team_adoption", float, 0, 1),
        min_paid_workspaces=num(cons, "min_paid_workspaces", "alerts.consolidation", int, 2, 1000),
        min_billing_owners=num(cons, "min_billing_owners", "alerts.consolidation", int, 2, 1000),
        security_events=names("security_events"),
        explicit_request_events=names("explicit_request_events"),
        work_apps=names("work_apps"),
        target_departments=names("target_departments"),
        target_titles=tuple(t.strip().lower() for t in titles),
        weights=weights,
        self_paid_cap=num(caps, "self_paid_upgrades", "alerts.ranking_caps", int, 1, 100_000),
        words_per_user_week_cap=num(caps, "words_per_user_week", "alerts.ranking_caps", int, 1, 10_000_000),
        personal_domains=frozenset(normalize_domain(d) for d in personal),
        domain_aliases={normalize_domain(a): normalize_domain(t) for a, t in aliases.items()},
    )
    if errors:
        raise ConfigError(f"{source} is invalid:\n" + "\n".join(f"  - {e}" for e in errors))
    return settings


# --- data ------------------------------------------------------------------------


@dataclass
class Company:
    domain: str
    name: str
    employees: int | None
    named_ae: str
    users: list[dict] = field(default_factory=list)
    usage: list[dict] = field(default_factory=list)
    workspaces: list[dict] = field(default_factory=list)
    web_events: list[dict] = field(default_factory=list)


class AlertDataError(ValueError):
    """An alerts input file is missing or malformed."""


def load_companies(data_dir: Path | str, settings: AlertSettings) -> dict[str, Company]:
    """Read the alert inputs and group everything by company domain (aliases merged, personal email dropped)."""
    data = Path(data_dir)

    def domain_of(raw: str) -> str | None:
        d = settings.domain_aliases.get(normalize_domain(raw), normalize_domain(raw))
        return None if not d or d in settings.personal_domains else d

    companies: dict[str, Company] = {}
    for row in _read(data / "accounts.csv"):
        d = domain_of(row["domain"])
        if d is None:
            continue
        employees = int(row["employee_count"]) if row["employee_count"].strip() else None
        named_ae = row["named_ae"].strip() if row["named_account"].strip().lower() == "true" else ""
        companies[d] = Company(d, row["company_name"], employees, named_ae)

    def company(d: str) -> Company:
        if d not in companies:  # usage from a company we have no record of: unknown size
            companies[d] = Company(d, d, None, "")
        return companies[d]

    user_domain: dict[str, str] = {}
    for row in _read(data / "users.csv"):
        d = domain_of(row["email"].rpartition("@")[2])
        if d is None:
            continue
        row["signup_date"] = date.fromisoformat(row["signup_date"])
        company(d).users.append(row)
        user_domain[row["user_id"]] = d
    for row in _read(data / "usage.csv"):
        d = user_domain.get(row["user_id"])
        if d is None:
            continue
        row["date"] = date.fromisoformat(row["date"])
        row["words_dictated"] = int(row["words_dictated"] or 0)
        companies[d].usage.append(row)
    for row in _read(data / "workspaces.csv"):
        d = domain_of(row["domain"])
        if d is not None:
            row["created_date"] = date.fromisoformat(row["created_date"])
            company(d).workspaces.append(row)
    for row in _read(data / "web_events.csv"):
        d = domain_of(row["domain"])
        if d is not None:
            row["date"] = date.fromisoformat(row["date"])
            company(d).web_events.append(row)
    return companies


def _read(path: Path) -> list[dict]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError as exc:
        raise AlertDataError(
            f"{path} not found. Generate demo data with `pql-scorer generate-alerts-data --out {path.parent}`."
        ) from exc


# --- evaluation -------------------------------------------------------------------


@dataclass
class AccountResult:
    domain: str
    name: str
    employees: int | None
    route: str  # named_ae, ae_queue, self_serve
    owner: str
    alerts: list[str]
    alert_facts: dict[str, str]
    factors: dict[str, float]
    factor_facts: dict[str, str]
    score: float
    daily_users: int
    active_users: int
    buyer_title: str = ""  # a target-persona title among the users, e.g. Head of AI

    @property
    def reason(self) -> str:
        """One line: what fired, up to three facts that explain the rank, and the next step."""
        fired = "; ".join(self.alert_facts[a] for a in self.alerts)
        shown = [self.factor_facts[f] for f in REASON_ORDER if f in self.factor_facts]
        if "team_adoption" in self.alerts:  # the alert already says how many are daily
            shown = [t for t in shown if t != self.factor_facts.get("daily_habit")]
        extras = "; ".join(shown[:3])
        return f"{fired}{'; ' + extras if extras else ''}. Next: {self.next_step}."

    @property
    def next_step(self) -> str:
        if self.route == "self_serve":
            return "in-app guidance and lifecycle email; a person if they ask"
        alert = next(a for a in NEXT_STEP_PRIORITY if a in self.alerts)
        if alert == "team_adoption" and self.buyer_title:
            return f"reach the {self.buyer_title} with the team's own usage; propose an admin review"
        return NEXT_STEPS[alert]


@dataclass
class AlertsResult:
    as_of: date
    named: list[AccountResult]
    ae_queue: list[AccountResult]
    self_serve: list[AccountResult]
    requests: list[tuple[str, str, str]]  # (company, domain, what they asked for) for a person to triage
    companies_checked: int


def evaluate(companies: dict[str, Company], settings: AlertSettings, as_of: date | None = None) -> AlertsResult:
    if as_of is None:
        dates = [u["date"] for c in companies.values() for u in c.usage]
        if not dates:
            raise AlertDataError("No usage rows to score, and no --as-of given.")
        as_of = max(dates)

    named, queue, self_serve, requests = [], [], [], []
    for c in companies.values():
        for e in c.web_events:
            if e["event"] in settings.explicit_request_events and _within(e["date"], as_of, settings.window_days):
                requests.append((c.name, c.domain, e["event"].replace("_", " ")))
        result = _evaluate_company(c, settings, as_of)
        if result is None:
            continue
        {"named_ae": named, "ae_queue": queue, "self_serve": self_serve}[result.route].append(result)

    for bucket in (named, queue, self_serve):
        bucket.sort(key=lambda r: (-r.score, r.domain))
    requests.sort()
    return AlertsResult(as_of, named, queue, self_serve, requests, len(companies))


def _within(day: date, as_of: date, days: int) -> bool:
    return as_of - timedelta(days=days - 1) <= day <= as_of


def _evaluate_company(c: Company, s: AlertSettings, as_of: date) -> AccountResult | None:
    window = [u for u in c.usage if _within(u["date"], as_of, s.window_days)]
    days_by_user: dict[str, set[date]] = defaultdict(set)
    products_by_user: dict[str, set[str]] = defaultdict(set)
    for u in window:
        days_by_user[u["user_id"]].add(u["date"])
        products_by_user[u["user_id"]].add(u["product"])
    active = set(days_by_user)
    daily = {uid for uid, days in days_by_user.items() if len(days) >= s.daily_min_days}
    users_by_id = {u["user_id"]: u for u in c.users}

    alerts: list[str] = []
    facts: dict[str, str] = {}

    # 1. Named account activity: anything new in the lookback.
    if c.named_ae:
        lookback = s.named_lookback_days
        new_users = [u for u in c.users if _within(u["signup_date"], as_of, lookback)]
        new_ws = [w for w in c.workspaces if _within(w["created_date"], as_of, lookback)]
        new_web = [e for e in c.web_events if _within(e["date"], as_of, lookback)]
        bits = []
        if new_users:
            titled = [u["title"] for u in new_users if _is_target_title(u["title"], s)]
            if titled and len(new_users) == 1:
                bits.append(f"{titled[0]} signed up")
            else:
                who = f" incl. {titled[0]}" if titled else ""
                bits.append(f"{len(new_users)} new signup{'s' if len(new_users) > 1 else ''}{who}")
        if new_ws:
            bits.append(f"{len(new_ws)} new workspace{'s' if len(new_ws) > 1 else ''}")
        if new_web:
            bits.append(", ".join(sorted({e["event"].replace("_", " ") for e in new_web})))
        if bits:
            alerts.append("named_account")
            facts["named_account"] = f"Named ({c.named_ae}): " + ", ".join(bits) + f" in the last {lookback} days"

    # 2. Team adoption: whichever threshold is crossed first.
    by_team = Counter(users_by_id[uid]["department"] or "unknown" for uid in daily if uid in users_by_id)
    team, team_daily = by_team.most_common(1)[0] if by_team else ("", 0)
    team_fact = ""
    if team_daily >= s.team_min_daily_users:
        team_fact = f"{team_daily} daily users on {_dept(team)}"
    elif (
        c.employees is not None
        and c.employees < s.small_company_employees
        and len(daily) >= s.small_company_min_daily_users
    ):
        team_fact = f"{len(daily)} daily users company-wide ({c.employees} employees)"
    elif c.employees and len(daily) / c.employees >= s.min_daily_share_of_employees:
        team_fact = f"{len(daily) / c.employees:.0%} of employees daily ({len(daily)} of {c.employees})"
    if team_fact:
        alerts.append("team_adoption")
        facts["team_adoption"] = team_fact

    # 3. Consolidation: several paid workspaces or billing owners, and no company plan yet.
    paid_ws = [w for w in c.workspaces if w["plan"] in ("pro", "team")]
    owners = {w["billing_owner"].lower() for w in c.workspaces if w["billing_owner"].strip()}
    has_company_plan = any(w["plan"] == "enterprise" for w in c.workspaces)
    if not has_company_plan and (len(paid_ws) >= s.min_paid_workspaces or len(owners) >= s.min_billing_owners):
        alerts.append("consolidation")
        facts["consolidation"] = f"{len(paid_ws)} paid workspaces, {len(owners)} billing owners, no company plan"

    # 4. Security or admin interest (a passive proxy: nobody asked yet).
    sec = Counter(
        e["event"] for e in c.web_events if e["event"] in s.security_events and _within(e["date"], as_of, s.window_days)
    )
    if sec:
        alerts.append("security_interest")
        shown = ", ".join(f"{_event(ev)}{f' x{n}' if n > 1 else ''}" for ev, n in sorted(sec.items()))
        facts["security_interest"] = f"{shown} in the last {s.window_days} days"

    if not alerts:
        return None

    factors, factor_facts = _ranking_factors(c, s, as_of, window, active, daily, products_by_user, users_by_id)
    score = round(100 * sum(s.weights[f] * factors[f] for f in RANKING_FACTORS), 1)

    if c.named_ae:
        route, owner = "named_ae", c.named_ae
    elif c.employees is not None and c.employees < s.self_serve_below_employees:
        route, owner = "self_serve", "Self-serve (lifecycle)"
    else:
        route, owner = "ae_queue", "AE queue"
    return AccountResult(
        c.domain,
        c.name,
        c.employees,
        route,
        owner,
        alerts,
        facts,
        factors,
        factor_facts,
        score,
        len(daily),
        len(active),
        next((u["title"] for u in c.users if _is_target_title(u["title"], s)), ""),
    )


def _ranking_factors(c, s, as_of, window, active, daily, products_by_user, users_by_id):
    factors: dict[str, float] = {}
    facts: dict[str, str] = {}
    n_active = len(active) or 1

    self_paid = [u for u in c.users if u["plan"] == "pro" and u["paid_by"] == "self"]
    factors["self_paid_upgrades"] = min(len(self_paid) / s.self_paid_cap, 1.0)
    facts["self_paid_upgrades"] = (
        f"{len(self_paid)} pay{'s' if len(self_paid) == 1 else ''} for Pro themselves" if self_paid else ""
    )

    factors["daily_habit"] = len(daily) / n_active
    facts["daily_habit"] = f"{len(daily)} of {len(active)} active users daily"

    flow_rows = [u for u in window if u["product"] == "flow"]
    work = [u for u in flow_rows if u["app"].lower() in s.work_apps]
    factors["work_apps"] = len(work) / len(flow_rows) if flow_rows else 0.0
    top_apps = [APP_LABELS.get(a, a) for a, _ in Counter(u["app"].lower() for u in work).most_common(2)]
    if factors["work_apps"] >= 0.6:
        facts["work_apps"] = f"mostly {' and '.join(top_apps)}"
    elif flow_rows and factors["work_apps"] < 0.4:
        personal = Counter(u["app"].lower() for u in flow_rows if u["app"].lower() not in s.work_apps)
        facts["work_apps"] = "mostly personal apps (" + ", ".join(a for a, _ in personal.most_common(2)) + ")"

    depth = []
    both = 0
    for uid in active:
        p = products_by_user[uid]
        kind = "both" if {"flow", "notetaker"} <= p else ("flow" if "flow" in p else "notetaker")
        both += kind == "both"
        depth.append(PRODUCT_DEPTH[kind])
    factors["both_products"] = sum(depth) / n_active if depth else 0.0
    # Only "both" is worth saying out loud; Flow-only is the default.
    facts["both_products"] = f"{both} also use Notetaker" if both else ""

    last7 = sum(u["words_dictated"] for u in flow_rows if _within(u["date"], as_of, 7))
    prev7 = sum(u["words_dictated"] for u in flow_rows if _within(u["date"], as_of - timedelta(days=7), 7))
    per_user = last7 / n_active
    volume = min(per_user / s.words_per_user_week_cap, 1.0)
    trend = 0.0 if prev7 == 0 else max(min((last7 - prev7) / prev7, 1.0), 0.0)
    factors["words_dictated"] = 0.5 * volume + 0.5 * trend  # rising volume beats a big static number
    change = f", up {trend:.0%} week over week" if trend >= 0.1 else ""
    facts["words_dictated"] = f"{_k(last7)} words last week{change}"

    target = [uid for uid in active if (users_by_id.get(uid, {}).get("department") or "") in s.target_departments]
    titled = [u for u in c.users if _is_target_title(u["title"], s)]
    factors["target_persona"] = 1.0 if titled else len(target) / n_active
    if titled:
        facts["target_persona"] = f"{titled[0]['title']} is a user"
    elif target and len(target) / n_active >= 0.5:
        facts["target_persona"] = f"{len(target)} of {len(active)} active users in target teams"
    return factors, {k: v for k, v in facts.items() if v}


def _is_target_title(title: str, s: AlertSettings) -> bool:
    t = (title or "").lower()
    return any(phrase in t for phrase in s.target_titles)


def _dept(name: str) -> str:
    return {"ai_ml": "AI/ML"}.get(name, name.replace("_", " ").title())


def _event(name: str) -> str:
    return {"sso_page": "SSO page", "scim_page": "SCIM page", "hipaa_page": "HIPAA page"}.get(
        name, name.replace("_", " ")
    )


def _k(n: int) -> str:
    return f"{n / 1000:.0f}K" if n >= 1000 else str(n)


# --- output ----------------------------------------------------------------------

OUTPUT_COLUMNS = ["route", "rank", "domain", "company", "employees", "owner", "alerts", "score", "reason"] + [
    f"f_{f}" for f in RANKING_FACTORS
]


def format_report(result: AlertsResult) -> str:
    lines = [
        f"Product signals v1 as of {result.as_of.isoformat()}: {result.companies_checked} companies checked",
        "Thresholds are low-confidence starting points; ranking factors order alerts, never create them.",
        "",
    ]

    def section(title: str, rows: list[AccountResult]) -> None:
        lines.append(f"{title} ({len(rows)})")
        if not rows:
            lines.append("  none")
        for i, r in enumerate(rows, 1):
            names = " + ".join(ALERT_LABELS[a] for a in r.alerts)
            lines.append(f"  {i}. {r.name} [{r.owner}] score {r.score:g} | {names}")
            lines.append(f"     {r.reason}")
        lines.append("")

    if result.requests:
        lines.append(f"Explicit requests: a person triages these today, no score needed ({len(result.requests)})")
        for name, domain, what in result.requests:
            lines.append(f"  - {name} ({domain}): {what}")
        lines.append("")
    section("Named accounts: straight to the named AE", result.named)
    section("AE queue, ranked", result.ae_queue)
    section("Self-serve path (under the employee floor): lifecycle, human on request", result.self_serve)
    return "\n".join(lines).rstrip()


def write_alerts(result: AlertsResult, runs_dir: Path | str) -> Path:
    runs = Path(runs_dir)
    runs.mkdir(parents=True, exist_ok=True)
    path = runs / f"alerts_{result.as_of.isoformat()}.csv"
    with path.open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(OUTPUT_COLUMNS)
        for bucket in (result.named, result.ae_queue, result.self_serve):
            for i, r in enumerate(bucket, 1):
                writer.writerow(
                    [r.route, i, r.domain, r.name, r.employees or "", r.owner, "+".join(r.alerts), r.score, r.reason]
                    + [round(r.factors[f], 3) for f in RANKING_FACTORS]
                )
    return path
