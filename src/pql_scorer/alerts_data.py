"""Synthetic data for the v1 product-signal alerts (``pql-scorer alerts``).

Everything here is made up, and company domains use the reserved ``.example`` TLD.

The usage scorer (``generate.py``) only knows words and feature counts per user. The
alerts need more of what Flow actually knows: each user's department and title, which
product they use (Flow, Notetaker or both), which app they dictate into, who pays for
their plan, the company's workspaces and billing owners, and security or admin page
visits. This module writes that data in its own folder.

The companies are scripted, not random, so each one demonstrates one rule from the
case study. Only the per-day word counts and app choices are random (seeded). Random
filler companies are added around them and are built so they never cross a threshold.
``_truth.csv`` says what each scripted company is meant to show; the scorer never reads it.
"""

from __future__ import annotations

import csv
import math
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

DEFAULT_SEED = 7
DEFAULT_AS_OF = date(2026, 12, 15)
HISTORY_DAYS = 28

ACCOUNTS_COLUMNS = ["domain", "company_name", "employee_count", "industry", "named_account", "named_ae"]
USERS_COLUMNS = ["user_id", "email", "department", "title", "plan", "paid_by", "workspace_id", "signup_date"]
USAGE_COLUMNS = ["user_id", "date", "product", "app", "words_dictated", "meeting_minutes"]
WORKSPACES_COLUMNS = ["workspace_id", "domain", "plan", "billing_owner", "created_date"]
WEB_EVENTS_COLUMNS = ["date", "domain", "user_id", "event"]
TRUTH_COLUMNS = ["domain", "company_name", "meant_to_show"]

APP_PROFILES = {
    "work": (("slack", 4), ("ide", 3), ("jira", 1), ("work_email", 2), ("teams", 1)),
    "work_teams": (("teams", 4), ("work_email", 3), ("slack", 1)),
    "personal": (("messages", 4), ("notes", 3), ("browser", 2), ("slack", 1)),
    "mixed": (("slack", 2), ("work_email", 2), ("messages", 2), ("notes", 1), ("browser", 1)),
}
MEETING_APPS = ("zoom", "google_meet", "teams")

TITLES = {
    "engineering": "Software Engineer",
    "ai_ml": "ML Engineer",
    "product": "Product Manager",
    "security": "Security Engineer",
    "innovation": "Innovation Lead",
    "sales": "Account Executive",
    "marketing": "Marketing Manager",
    "legal": "Associate",
    "finance": "Financial Analyst",
    "operations": "Operations Manager",
    "support": "Support Specialist",
    "clinical": "Clinician",
}


@dataclass(frozen=True)
class Team:
    department: str
    users: int
    cadence: str  # daily (every weekday), weekly (~2 days a week) or occasional (a few days a month)
    apps: str = "work"  # key into APP_PROFILES
    notetaker_users: int = 0  # how many of the team also use Notetaker
    notetaker_only: int = 0  # how many use Notetaker and not Flow
    self_paid: int = 0  # how many pay for Pro themselves
    workspace: int = 0  # index into the company's workspaces
    rising: bool = False  # usage up week over week
    new_signups: int = 0  # how many of the team signed up in the last 7 days


@dataclass(frozen=True)
class Workspace:
    plan: str  # free, pro or team
    billing_owner: bool = False
    created_days_ago: int = 200


@dataclass(frozen=True)
class Scripted:
    slug: str
    name: str
    employees: int
    industry: str
    meant_to_show: str
    teams: tuple[Team, ...]
    workspaces: tuple[Workspace, ...] = (Workspace("free"),)
    named_ae: str = ""
    web_events: tuple[tuple[int, str], ...] = ()  # (days before as_of, event)
    extra_users: tuple[tuple[str, str, int], ...] = ()  # (department, title, signup days ago); daily, work apps


SCRIPTED = (
    Scripted(
        "acme",
        "Acme",
        900,
        "Software",
        "Named account: Engineering team crosses 15 daily users; head of AI just signed up",
        teams=(
            Team("engineering", 18, "daily", "work", notetaker_users=9, self_paid=6, rising=True),
            Team("product", 4, "weekly", "mixed"),
        ),
        workspaces=(Workspace("free"),),
        named_ae="Riley Park",
        extra_users=(("ai_ml", "Head of AI", 2),),
    ),
    Scripted(
        "wren-capital",
        "Wren Capital",
        2000,
        "Financial Services",
        "Named account: one new signup this week, nothing else",
        teams=(Team("finance", 3, "weekly", "mixed", new_signups=1),),
        named_ae="Sam Ortiz",
    ),
    Scripted(
        "kestrel-analytics",
        "Kestrel Analytics",
        550,
        "Software",
        "Team adoption that ranks high: daily, Slack and IDE, both products, people paying themselves",
        teams=(Team("engineering", 16, "daily", "work", notetaker_users=10, self_paid=5, rising=True),),
    ),
    Scripted(
        "juniper-media",
        "Juniper Media",
        600,
        "Media",
        "Team adoption that ranks low: same threshold, but personal apps, Flow only, nobody paying",
        teams=(Team("marketing", 16, "daily", "personal"),),
    ),
    Scripted(
        "cobalt-systems",
        "Cobalt Systems",
        120,
        "Software",
        "Penetration: 10%+ of employees daily, no single team at 15",
        teams=(
            Team("engineering", 7, "daily", "work", notetaker_users=4, self_paid=3),
            Team("product", 4, "daily", "work", notetaker_users=2, self_paid=1),
            Team("sales", 3, "daily", "work_teams"),
        ),
    ),
    Scripted(
        "summit-research",
        "Summit Research",
        70,
        "Education",
        "Company-wide 15+ daily users at a company under 100 employees",
        teams=(
            Team("ai_ml", 9, "daily", "work", notetaker_users=3, self_paid=2),
            Team("operations", 6, "daily", "mixed"),
        ),
    ),
    Scripted(
        "umbrella-health",
        "Umbrella Health",
        300,
        "Healthcare",
        "Consolidation: three paid workspaces, three billing owners, no company plan",
        teams=(
            Team("clinical", 5, "daily", "work_teams", workspace=0),
            Team("operations", 4, "daily", "work_teams", workspace=1),
            Team("finance", 2, "weekly", "work_teams", workspace=2),
        ),
        workspaces=(
            Workspace("pro", billing_owner=True),
            Workspace("pro", billing_owner=True),
            Workspace("team", billing_owner=True),
        ),
    ),
    Scripted(
        "globex",
        "Globex",
        450,
        "Logistics",
        "Security interest: SCIM and SSO pages viewed; 24 daily users spread across teams",
        teams=(
            Team("sales", 9, "daily", "work_teams"),
            Team("engineering", 8, "daily", "work", notetaker_users=3),
            Team("product", 7, "daily", "work"),
        ),
        web_events=((3, "scim_page"), (2, "sso_page"), (1, "sso_page")),
    ),
    Scripted(
        "initech",
        "Initech",
        1200,
        "Consulting",
        "Two alerts at once: admin limit hit and two paid workspaces",
        teams=(
            Team("operations", 6, "daily", "work", workspace=0, self_paid=1),
            Team("support", 5, "daily", "work_teams", workspace=1),
        ),
        workspaces=(Workspace("pro", billing_owner=True), Workspace("pro", billing_owner=True)),
        web_events=((4, "admin_limit_hit"),),
    ),
    Scripted(
        "lantern-legal",
        "Lantern Legal",
        400,
        "Legal",
        "No alert: 22 users on one team, but weekly, not a daily habit",
        teams=(Team("legal", 22, "weekly", "work_teams"),),
    ),
    Scripted(
        "pebble-dental",
        "Pebble Dental",
        35,
        "Healthcare",
        "Self-serve path: 17 daily users, but under 50 employees",
        teams=(Team("clinical", 17, "daily", "mixed", self_paid=4),),
    ),
    Scripted(
        "harbor-logistics",
        "Harbor Logistics",
        800,
        "Logistics",
        "Explicit request: Talk to Sales goes to a person, never waits on a score",
        teams=(Team("operations", 6, "weekly", "work"),),
        web_events=((1, "talk_to_sales"),),
    ),
)

FILLER_COMPANIES = 24
FILLER_FIRST = ("Alder", "Beacon", "Briar", "Cinder", "Ember", "Fennel", "Granite", "Hollow", "Larkspur", "Marigold")
FILLER_SECOND = ("Labs", "Group", "Partners", "Studios", "Realty", "Advisors")
FILLER_DEPARTMENTS = ("engineering", "sales", "marketing", "finance", "operations", "product")
PERSONAL_USERS = 8


@dataclass
class _Out:
    accounts: list[list] = field(default_factory=list)
    users: list[list] = field(default_factory=list)
    usage: list[list] = field(default_factory=list)
    workspaces: list[list] = field(default_factory=list)
    web_events: list[list] = field(default_factory=list)
    truth: list[list] = field(default_factory=list)
    next_user: int = 1
    next_workspace: int = 1


@dataclass(frozen=True)
class Summary:
    out_dir: Path
    accounts: int
    users: int
    usage_rows: int


def generate(out_dir: Path | str, seed: int = DEFAULT_SEED, as_of: date = DEFAULT_AS_OF) -> Summary:
    """Write the alert inputs to ``out_dir``. The same seed and date give identical files."""
    rng = random.Random(seed)
    out = _Out()
    for company in SCRIPTED:
        _add_company(rng, out, company, as_of)
    for company in _filler(rng):
        _add_company(rng, out, company, as_of)
    for _ in range(PERSONAL_USERS):
        uid = _user_id(out)
        email = f"synthetic.user.{uid[1:]}@{rng.choice(('gmail.com', 'outlook.com', 'icloud.com'))}"
        signup = as_of - timedelta(days=rng.randint(30, 300))
        out.users.append([uid, email, "", "", "free", "none", "", signup.isoformat()])
        _add_usage(rng, out, uid, "daily", "personal", "flow", signup, as_of, rising=False)

    out.usage.sort(key=lambda r: (r[1], r[0], r[2]))
    out.web_events.sort()
    path = Path(out_dir)
    path.mkdir(parents=True, exist_ok=True)
    _write(path / "accounts.csv", ACCOUNTS_COLUMNS, out.accounts)
    _write(path / "users.csv", USERS_COLUMNS, out.users)
    _write(path / "usage.csv", USAGE_COLUMNS, out.usage)
    _write(path / "workspaces.csv", WORKSPACES_COLUMNS, out.workspaces)
    _write(path / "web_events.csv", WEB_EVENTS_COLUMNS, out.web_events)
    _write(path / "_truth.csv", TRUTH_COLUMNS, out.truth)
    return Summary(path, accounts=len(out.accounts), users=len(out.users), usage_rows=len(out.usage))


def _filler(rng: random.Random) -> list[Scripted]:
    """Small, quiet companies that never cross a threshold (at most 8 users, 150+ employees)."""
    names = [(a, b) for a in FILLER_FIRST for b in FILLER_SECOND]
    rng.shuffle(names)
    companies = []
    for first, second in names[:FILLER_COMPANIES]:
        teams = []
        for _ in range(rng.randint(1, 2)):
            teams.append(
                Team(
                    rng.choice(FILLER_DEPARTMENTS),
                    rng.randint(1, 4),
                    rng.choice(("daily", "weekly", "occasional", "occasional")),
                    rng.choice(tuple(APP_PROFILES)),
                    self_paid=rng.choice((0, 0, 1)),
                )
            )
        companies.append(
            Scripted(
                f"{first}-{second}".lower(),
                f"{first} {second}",
                rng.randint(150, 3000),
                "Other",
                "Filler: below every threshold",
                teams=tuple(teams),
            )
        )
    return companies


def _add_company(rng: random.Random, out: _Out, company: Scripted, as_of: date) -> None:
    domain = f"{company.slug}.example"
    named = "true" if company.named_ae else "false"
    out.accounts.append([domain, company.name, company.employees, company.industry, named, company.named_ae])
    out.truth.append([domain, company.name, company.meant_to_show])

    workspace_ids = []
    owners: list[int] = []
    for ws in company.workspaces:
        wid = f"w{out.next_workspace:03d}"
        out.next_workspace += 1
        workspace_ids.append(wid)
        created = as_of - timedelta(days=ws.created_days_ago)
        out.workspaces.append([wid, domain, ws.plan, "", created.isoformat()])
        owners.append(len(out.workspaces) - 1 if ws.billing_owner else -1)

    for team in company.teams:
        notetaker_left = team.notetaker_users
        notetaker_only_left = team.notetaker_only
        self_paid_left = team.self_paid
        new_left = team.new_signups
        for _ in range(team.users):
            uid = _user_id(out)
            email = f"user{uid[1:]}@{domain}"
            if new_left:
                signup = as_of - timedelta(days=rng.randint(0, 5))
                new_left -= 1
            else:
                signup = as_of - timedelta(days=rng.randint(40, 400))
            plan, paid_by = "free", "none"
            if self_paid_left:
                plan, paid_by = "pro", "self"
                self_paid_left -= 1
            ws_index = team.workspace
            ws_plan = company.workspaces[ws_index].plan
            if ws_plan in ("pro", "team") and paid_by == "none":
                plan, paid_by = ws_plan, "company"
            wid = workspace_ids[ws_index]
            row = out.workspaces[owners[ws_index]] if owners[ws_index] >= 0 else None
            if row is not None and not row[3]:
                row[3] = email  # first user on a paid workspace owns its billing
            out.users.append(
                [uid, email, team.department, TITLES[team.department], plan, paid_by, wid, signup.isoformat()]
            )

            products = ["flow"]
            if notetaker_only_left:
                products = ["notetaker"]
                notetaker_only_left -= 1
            elif notetaker_left:
                products = ["flow", "notetaker"]
                notetaker_left -= 1
            for product in products:
                _add_usage(rng, out, uid, team.cadence, team.apps, product, signup, as_of, team.rising)

    for department, title, days_ago in company.extra_users:
        uid = _user_id(out)
        signup = as_of - timedelta(days=days_ago)
        out.users.append(
            [uid, f"user{uid[1:]}@{domain}", department, title, "free", "none", workspace_ids[0], signup.isoformat()]
        )
        _add_usage(rng, out, uid, "daily", "work", "flow", signup, as_of, rising=False)

    for days_ago, event in company.web_events:
        out.web_events.append([(as_of - timedelta(days=days_ago)).isoformat(), domain, "", event])


def _add_usage(
    rng: random.Random,
    out: _Out,
    uid: str,
    cadence: str,
    apps: str,
    product: str,
    signup: date,
    as_of: date,
    rising: bool,
) -> None:
    profile = APP_PROFILES[apps]
    names = [name for name, _ in profile]
    weights = [w for _, w in profile]
    baseline = rng.lognormvariate(math.log(1400), 0.4)
    weekly_days = rng.sample(range(5), 2)  # weekly users keep to the same two weekdays
    for offset in range(HISTORY_DAYS):
        day = as_of - timedelta(days=HISTORY_DAYS - 1 - offset)
        if day < signup:
            continue
        weekday = day.weekday()
        if cadence == "daily":
            active = weekday < 5 or rng.random() < 0.15
        elif cadence == "weekly":
            active = weekday in weekly_days
        else:  # occasional
            active = rng.random() < 0.08
        if not active:
            continue
        boost = 1.5 if rising and (as_of - day).days < 7 else 1.0
        if product == "flow":
            words = int(baseline * boost * rng.uniform(0.7, 1.3))
            out.usage.append([uid, day.isoformat(), "flow", rng.choices(names, weights)[0], words, 0])
        elif rng.random() < 0.5:  # Notetaker: meetings on about half of active days
            out.usage.append([uid, day.isoformat(), "notetaker", rng.choice(MEETING_APPS), 0, rng.randint(15, 90)])


def _user_id(out: _Out) -> str:
    uid = f"u{out.next_user:04d}"
    out.next_user += 1
    return uid


def _write(path: Path, columns: list[str], rows: list[list]) -> None:
    with path.open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(rows)
