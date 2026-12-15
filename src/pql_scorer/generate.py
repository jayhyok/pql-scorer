"""Generate synthetic product-usage data for pql-scorer.

Everything here is made up. Company domains use the reserved ``.example`` TLD.
Personal-email users use real webmail domains with obviously fake names, so the
personal-domain filter has something realistic to catch.

Each company gets one planted *pattern* (hot and growing, declining, ...) so
later steps have known answers to find. ``_truth.csv`` records the pattern per
domain for checking results by eye; the scorer must never read it.
"""

from __future__ import annotations

import csv
import math
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

DEFAULT_SEED = 42
DEFAULT_AS_OF = date(2026, 12, 1)
HISTORY_WEEKS = 8
HISTORY_DAYS = HISTORY_WEEKS * 7

ACCOUNTS_COLUMNS = ["domain", "company_name", "employee_count", "industry", "has_open_opportunity"]
USERS_COLUMNS = ["user_id", "email", "signup_date", "plan", "last_active_date"]
EVENTS_COLUMNS = [
    "user_id",
    "date",
    "words_dictated",
    "apps_used",
    "snippets_used",
    "dictionary_words_added",
    "command_mode_used",
]
TRUTH_COLUMNS = ["domain", "company_name", "pattern"]

PERSONAL_DOMAINS = ("gmail.com", "outlook.com", "yahoo.com", "icloud.com", "hotmail.com", "proton.me")
PERSONAL_USER_COUNT = 60

# Share of company emails written in mixed case (e.g. User0042@Bramble-Analytics.Example),
# so the loader has to normalize case.
MIXED_CASE_EMAIL_SHARE = 0.05

# Company names are "<first> <second>"; the second word decides the industry.
NAME_FIRST = (
    "Alder",
    "Beacon",
    "Bramble",
    "Briar",
    "Cinder",
    "Cobalt",
    "Copper",
    "Ember",
    "Fennel",
    "Granite",
    "Harbor",
    "Hollow",
    "Juniper",
    "Kestrel",
    "Lantern",
    "Larkspur",
    "Marigold",
    "Meridian",
    "Nimbus",
    "Orchard",
    "Pebble",
    "Quarry",
    "Sable",
    "Saffron",
    "Summit",
    "Thistle",
    "Tidewater",
    "Vesper",
    "Willow",
    "Wren",
)
INDUSTRY_BY_SECOND_WORD = {
    "Analytics": "Software",
    "Labs": "Software",
    "Systems": "Software",
    "Health": "Healthcare",
    "Clinic": "Healthcare",
    "Dental": "Healthcare",
    "Legal": "Legal",
    "Law": "Legal",
    "Partners": "Consulting",
    "Advisors": "Consulting",
    "Group": "Consulting",
    "Media": "Media",
    "Studios": "Media",
    "Realty": "Real Estate",
    "Capital": "Financial Services",
    "Logistics": "Logistics",
    "Learning": "Education",
    "Research": "Education",
}

# Weekly usage multipliers, oldest week first. The last two weeks drive week-over-week growth.
FLAT = (1.0,) * HISTORY_WEEKS
GROWING = (0.4, 0.4, 0.5, 0.5, 0.6, 0.7, 0.9, 1.9)
DECLINING = (1.2, 1.2, 1.1, 1.0, 0.9, 0.7, 0.5, 0.35)


@dataclass(frozen=True)
class Pattern:
    name: str
    count: int
    users: tuple[int, int]
    employees: tuple[tuple[int, int], ...]  # one range per company, used in rotation
    pro_share: float
    day_prob: float  # chance a user is active on a weekday when the weekly multiplier is >= 1
    weeks: tuple[float, ...] = FLAT
    late_joiner_share: float = 0.0  # share of users who sign up in the last 14 days
    words_scale: float = 1.0
    feature_scale: float = 1.0  # 0 means nobody adopts power features
    open_opportunity: bool = False
    in_accounts: bool = True


PATTERNS = (
    Pattern("hot_growing", 8, (8, 16), ((50, 500),), 0.4, 0.8, GROWING, late_joiner_share=0.3),
    Pattern("steady", 15, (5, 14), ((20, 2000),), 0.4, 0.75),
    Pattern("small_paying", 8, (2, 4), ((10, 80),), 0.85, 0.75),
    Pattern("declining", 12, (4, 10), ((30, 3000),), 0.3, 0.75, DECLINING),
    Pattern("dormant", 15, (2, 6), ((5, 5000),), 0.05, 0.06),
    Pattern(
        "open_opportunity",
        5,
        (8, 14),
        ((50, 500),),
        0.4,
        0.8,
        GROWING,
        late_joiner_share=0.3,
        open_opportunity=True,
    ),
    Pattern(
        "bad_size_fit",
        6,
        (6, 12),
        ((2, 4), (20_000, 50_000)),
        0.4,
        0.8,
        GROWING,
        late_joiner_share=0.3,
    ),
    Pattern("single_enthusiast", 6, (1, 1), ((20, 500),), 0.5, 0.95, GROWING),
    Pattern("training_play", 3, (5, 10), ((50, 800),), 0.3, 0.85, words_scale=2.5, feature_scale=0.0),
    Pattern("not_in_accounts", 4, (2, 5), ((0, 0),), 0.2, 0.6, in_accounts=False),
)

# One company whose users are split across two domains; PR 2 merges them with an alias.
TWO_DOMAINS = Pattern("two_domains", 1, (10, 10), ((100, 400),), 0.4, 0.75)
TWO_DOMAINS_CANONICAL = "acme.example"
TWO_DOMAINS_ALIAS = "acme-io.example"
TWO_DOMAINS_ALIAS_SHARE = 0.4

# Behavior for users on personal email (they belong to no company).
PERSONAL = Pattern("personal", 0, (1, 1), ((0, 0),), 0.15, 0.35)


@dataclass
class Company:
    domain: str
    name: str
    employee_count: int
    industry: str
    pattern: Pattern
    alias_domain: str | None = None


@dataclass(frozen=True)
class Summary:
    out_dir: Path
    accounts: int
    users: int
    events: int


def generate(out_dir: Path | str, seed: int = DEFAULT_SEED, as_of: date = DEFAULT_AS_OF) -> Summary:
    """Write users.csv, events.csv, accounts.csv and _truth.csv to ``out_dir``.

    The same seed and ``as_of`` always produce byte-identical files.
    """
    rng = random.Random(seed)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    start = as_of - timedelta(days=HISTORY_DAYS - 1)

    companies = _make_companies(rng)

    users: list[list] = []
    events: list[list] = []
    next_id = 1
    for company in companies:
        company_events: list[list] = []
        for _ in range(rng.randint(*company.pattern.users)):
            domain = company.domain
            if company.alias_domain and rng.random() < TWO_DOMAINS_ALIAS_SHARE:
                domain = company.alias_domain
            email = _company_email(rng, next_id, domain)
            user, user_events = _make_user(rng, f"u{next_id:04d}", email, company.pattern, start, as_of)
            users.append(user)
            company_events.extend(user_events)
            next_id += 1
        if company.pattern.name == "training_play" and company_events:
            # "Near-zero", not zero: one stray snippet somewhere in the account.
            rng.choice(company_events)[4] = 1
        events.extend(company_events)

    for _ in range(PERSONAL_USER_COUNT):
        email = f"synthetic.user.{next_id:04d}@{rng.choice(PERSONAL_DOMAINS)}"
        user, user_events = _make_user(rng, f"u{next_id:04d}", email, PERSONAL, start, as_of)
        users.append(user)
        events.extend(user_events)
        next_id += 1

    events.sort(key=lambda e: (e[1], e[0]))
    accounts = [
        [c.domain, c.name, c.employee_count, c.industry, "true" if c.pattern.open_opportunity else "false"]
        for c in companies
        if c.pattern.in_accounts
    ]
    truth = sorted(
        [[c.domain, c.name, c.pattern.name] for c in companies]
        + [[c.alias_domain, c.name, c.pattern.name] for c in companies if c.alias_domain]
    )

    _write_csv(out / "accounts.csv", ACCOUNTS_COLUMNS, accounts)
    _write_csv(out / "users.csv", USERS_COLUMNS, users)
    _write_csv(out / "events.csv", EVENTS_COLUMNS, events)
    _write_csv(out / "_truth.csv", TRUTH_COLUMNS, truth)
    return Summary(out, accounts=len(accounts), users=len(users), events=len(events))


def _make_companies(rng: random.Random) -> list[Company]:
    names = [(first, second) for first in NAME_FIRST for second in INDUSTRY_BY_SECOND_WORD]
    rng.shuffle(names)
    names_iter = iter(names)

    companies = []
    for pattern in PATTERNS:
        for i in range(pattern.count):
            first, second = next(names_iter)
            low, high = pattern.employees[i % len(pattern.employees)]
            companies.append(
                Company(
                    domain=f"{first}-{second}.example".lower(),
                    name=f"{first} {second}",
                    employee_count=rng.randint(low, high),
                    industry=INDUSTRY_BY_SECOND_WORD[second],
                    pattern=pattern,
                )
            )
    low, high = TWO_DOMAINS.employees[0]
    companies.append(
        Company(
            domain=TWO_DOMAINS_CANONICAL,
            name="Acme Transcription",
            employee_count=rng.randint(low, high),
            industry="Software",
            pattern=TWO_DOMAINS,
            alias_domain=TWO_DOMAINS_ALIAS,
        )
    )
    # Shuffle so a company's pattern can't be guessed from its position in the files.
    rng.shuffle(companies)
    return companies


def _company_email(rng: random.Random, n: int, domain: str) -> str:
    if rng.random() < MIXED_CASE_EMAIL_SHARE:
        return f"User{n:04d}@{domain.title()}"
    return f"user{n:04d}@{domain}"


def _make_user(
    rng: random.Random, user_id: str, email: str, pattern: Pattern, start: date, as_of: date
) -> tuple[list, list[list]]:
    if rng.random() < pattern.late_joiner_share:
        signup = as_of - timedelta(days=rng.randint(0, 13))
    else:
        signup = start - timedelta(days=rng.randint(1, 365))
    pro = rng.random() < pattern.pro_share
    baseline_words = rng.lognormvariate(math.log(1500), 0.5) * pattern.words_scale
    adopter = rng.random() < min(0.95, (0.8 if pro else 0.6) * pattern.feature_scale)

    events = []
    for offset in range(HISTORY_DAYS):
        day = start + timedelta(days=offset)
        if day < signup:
            continue
        multiplier = pattern.weeks[offset // 7]
        p_active = pattern.day_prob * min(1.0, multiplier)
        if day.weekday() >= 5:
            p_active *= 0.3
        if rng.random() >= p_active:
            continue

        words = int(baseline_words * max(1.0, multiplier) * rng.uniform(0.6, 1.4))
        apps = min(6, max(1, 1 + words // 1500 + rng.randint(-1, 1)))
        snippets = dictionary = command = 0
        if adopter:
            snippets = rng.randint(1, 6) if rng.random() < 0.35 else 0
            command = rng.randint(1, 4) if rng.random() < 0.25 else 0
            # New users add dictionary words in a burst, then taper off.
            p_dictionary = 0.5 if (day - signup).days < 21 else 0.08
            dictionary = rng.randint(1, 5) if rng.random() < p_dictionary else 0
        events.append([user_id, day.isoformat(), words, apps, snippets, dictionary, command])

    last_active = events[-1][1] if events else signup.isoformat()
    user = [user_id, email, signup.isoformat(), "pro" if pro else "free", last_active]
    return user, events


def _write_csv(path: Path, columns: list[str], rows: list[list]) -> None:
    with path.open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(rows)
