"""Score accounts, pick the top N, and flag the training play.

Every signal is scaled to 0–1 against fixed caps from config (not against the
other accounts), so an account's score doesn't move just because other accounts
changed. That keeps runs comparable for the diff against the last run.

The training play (heavy dictation, little power-feature use) is computed
separately and never changes the score.
"""

from __future__ import annotations

import csv
import logging
import os
import secrets
import shutil
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path

from pql_scorer.config import WEIGHT_NAMES, Config, SizeBand
from pql_scorer.load import Account, Dataset

log = logging.getLogger(__name__)

WINDOW_DAYS = 14
WEEK_DAYS = 7

RUN_COLUMNS = (
    "rank",
    "domain",
    "company_name",
    "score",
    "active_users_14d",
    "wow_growth",
    "paid_share",
    "size_fit",
    "why_now",
    "domains",
    "new_to_top_n",
)
TRAINING_COLUMNS = (
    "rank",
    "domain",
    "company_name",
    "active_users_14d",
    "words_14d",
    "words_per_user_day",
    "feature_adoption",
    "why_now",
    "domains",
)


@dataclass
class _Usage:
    """One account's raw usage in the 14-day window."""

    active_users: set[str] = field(default_factory=set)
    feature_users: set[str] = field(default_factory=set)
    user_days: int = 0  # (user, day) pairs with an event
    words_14d: int = 0
    words_this_week: int = 0
    words_last_week: int = 0


@dataclass(frozen=True)
class AccountScore:
    account: Account
    active_users_14d: int
    words_this_week: int
    words_last_week: int
    pro_users: int
    total_users: int
    signals: dict[str, float]  # each 0–1
    score: float  # 0–100
    why_now: str


@dataclass(frozen=True)
class TrainingLead:
    account: Account
    active_users_14d: int
    feature_users: int
    words_14d: int
    words_per_user_day: float
    why_now: str

    @property
    def feature_adoption(self) -> float:
        return self.feature_users / self.active_users_14d


@dataclass(frozen=True)
class Result:
    as_of: date
    top: list[AccountScore]  # best first, at most top_n
    training: list[TrainingLead]  # most words first
    scored: int  # accounts that passed the filters
    skipped_open_opportunity: int
    skipped_few_users: int
    # Earliest and latest event dates seen in the input. These are what was observed, not proof of
    # what the export covers: quiet days can fall outside them. None when there were no events.
    observed_first: date | None = None
    observed_last: date | None = None

    @property
    def outside_observed_range(self) -> bool:
        """True when as_of falls outside the observed event dates, so coverage of its window is unknown."""
        if self.observed_first is None or self.observed_last is None:
            return True
        return not self.observed_first <= self.as_of <= self.observed_last

    def describe_observed_range(self) -> str:
        if self.observed_first is None:
            return "no usage events were observed"
        return f"usage events were observed from {self.observed_first.isoformat()} to {self.observed_last.isoformat()}"


class OutsideObservedRangeError(ValueError):
    """Refusal to save a run whose as_of lies outside the observed event dates without acknowledgment."""


def default_as_of(data: Dataset) -> date:
    """The latest event date, so the same data always scores the same way."""
    if not data.events:
        raise ValueError("No usage events to score.")
    return max(e.date for e in data.events)


def size_fit(employee_count: int | None, bands: tuple[SizeBand, ...]) -> float:
    if employee_count is None:
        return 0.0
    for band in bands:
        if band.up_to is None or employee_count <= band.up_to:
            return band.fit
    return 0.0


def _warn_if_window_partly_observed(data: Dataset, as_of: date) -> None:
    """Warn when as_of is inside the observed dates but its window reaches before the first observed event."""
    if not data.events:
        return
    first = min(e.date for e in data.events)
    last = max(e.date for e in data.events)
    window_start = as_of - timedelta(days=WINDOW_DAYS - 1)
    if first <= as_of <= last and window_start < first:
        log.warning(
            "the %d-day window for %s starts on %s, before the first observed event (%s). If the input "
            "doesn't cover those days, their usage is missing rather than zero.",
            WINDOW_DAYS,
            as_of.isoformat(),
            window_start.isoformat(),
            first.isoformat(),
        )


def score_accounts(data: Dataset, config: Config, as_of: date | None = None) -> Result:
    as_of = as_of or default_as_of(data)
    _warn_if_window_partly_observed(data, as_of)
    usage = _usage_by_account(data, as_of)
    # Only users who had signed up by as_of count toward an account's users and Pro share, so a
    # past-dated run doesn't see later sign-ups. Plans are each user's current plan (no history).
    pro_users: dict[str, int] = {}
    total_users: dict[str, int] = {}
    for user in data.users:
        if user.signup_date > as_of:
            continue
        total_users[user.account_domain] = total_users.get(user.account_domain, 0) + 1
        if user.plan == "pro":
            pro_users[user.account_domain] = pro_users.get(user.account_domain, 0) + 1

    scored: list[AccountScore] = []
    training: list[TrainingLead] = []
    skipped_open = skipped_small = 0
    for domain, account in data.accounts.items():
        u = usage.get(domain, _Usage())
        if account.has_open_opportunity:
            skipped_open += 1
            continue
        if len(u.active_users) < config.scoring.min_active_users:
            skipped_small += 1
            continue
        scored.append(_score(account, u, pro_users.get(domain, 0), total_users.get(domain, 0), config))
        lead = _training_lead(account, u, config)
        if lead:
            training.append(lead)

    scored.sort(key=lambda s: (-s.score, s.account.domain))
    training.sort(key=lambda t: (-t.words_14d, t.account.domain))
    return Result(
        as_of=as_of,
        top=scored[: config.scoring.top_n],
        training=training,
        scored=len(scored),
        skipped_open_opportunity=skipped_open,
        skipped_few_users=skipped_small,
        observed_first=min((e.date for e in data.events), default=None),
        observed_last=max((e.date for e in data.events), default=None),
    )


def _usage_by_account(data: Dataset, as_of: date) -> dict[str, _Usage]:
    window_start = as_of - timedelta(days=WINDOW_DAYS - 1)
    week_start = as_of - timedelta(days=WEEK_DAYS - 1)
    usage: dict[str, _Usage] = {}
    seen_days: set[tuple[str, date]] = set()
    for e in data.events:
        if not window_start <= e.date <= as_of:
            continue
        u = usage.setdefault(e.account_domain, _Usage())
        u.active_users.add(e.user_id)
        if e.snippets_used or e.dictionary_words_added or e.command_mode_used:
            u.feature_users.add(e.user_id)
        if (e.user_id, e.date) not in seen_days:
            seen_days.add((e.user_id, e.date))
            u.user_days += 1
        u.words_14d += e.words_dictated
        if e.date >= week_start:
            u.words_this_week += e.words_dictated
        else:
            u.words_last_week += e.words_dictated
    return usage


def _score(account: Account, u: _Usage, pro: int, total_users: int, config: Config) -> AccountScore:
    s = config.scoring
    active = len(u.active_users)
    growth = (u.words_this_week - u.words_last_week) / max(u.words_last_week, s.growth_floor_words)
    signals = {
        "active_users_14d": min(active / s.active_users_cap, 1.0),
        "wow_growth": min(max(growth, 0.0), s.growth_cap) / s.growth_cap,
        "paid_share": pro / total_users if total_users else 0.0,
        "size_fit": size_fit(account.employee_count, config.size_bands),
    }
    score = 100 * sum(config.weights[name] * signals[name] for name in WEIGHT_NAMES)
    result = AccountScore(
        account=account,
        active_users_14d=active,
        words_this_week=u.words_this_week,
        words_last_week=u.words_last_week,
        pro_users=pro,
        total_users=total_users,
        signals=signals,
        score=round(score, 1),
        why_now="",
    )
    return replace(result, why_now=_why_now(result, config))


def _why_now(s: AccountScore, config: Config) -> str:
    """The two signals that added the most to the score, in plain words with the real numbers."""
    contributions = sorted(
        ((config.weights[name] * s.signals[name], i, name) for i, name in enumerate(WEIGHT_NAMES)),
        key=lambda c: (-c[0], c[1]),
    )
    parts = [_describe(name, s, config) for value, _, name in contributions[:2] if value > 0]
    if not parts:
        return "No strong signal yet."
    text = "; ".join(parts)
    return text[0].upper() + text[1:] + "."


def _describe(name: str, s: AccountScore, config: Config) -> str:
    if name == "active_users_14d":
        people = "user" if s.active_users_14d == 1 else "users"
        return f"{s.active_users_14d} active {people} in the last 14 days"
    if name == "wow_growth":
        if s.words_last_week == 0:
            return f"{s.words_this_week:,} words dictated this week, none the week before"
        change = round(100 * (s.words_this_week - s.words_last_week) / s.words_last_week)
        if change < 1:
            return "usage up slightly (under 1%) week over week"
        return f"usage up {change}% week over week"
    if name == "paid_share":
        return f"{s.pro_users} of {s.total_users} users on Pro"
    best_fit = max(band.fit for band in config.size_bands)
    strength = "strong" if s.signals["size_fit"] >= best_fit else "partial"
    return f"{s.account.employee_count:,}-person company, a {strength} size fit"


def _training_lead(account: Account, u: _Usage, config: Config) -> TrainingLead | None:
    active = len(u.active_users)
    if not active or not u.user_days:
        return None
    per_user_day = u.words_14d / u.user_days
    adoption = len(u.feature_users) / active
    t = config.training
    if per_user_day < t.min_words_per_user or adoption > t.max_feature_adoption:
        return None
    rounded = round(per_user_day, -2)
    tried = len(u.feature_users)
    if tried == 0:
        usage = f"none of the {active} active users has"
    else:
        usage = f"only {tried} of {active} active users {'has' if tried == 1 else 'have'}"
    why = (
        f"Heavy dictation (about {rounded:,.0f} words per user per day) but {usage} "
        "tried snippets, dictionary or command mode."
    )
    return TrainingLead(account, active, tried, u.words_14d, per_user_day, why)


# --- output ------------------------------------------------------------------


def run_paths(runs_dir: Path | str, as_of: date) -> tuple[Path, Path]:
    runs_dir = Path(runs_dir)
    return runs_dir / f"{as_of.isoformat()}.csv", runs_dir / f"{as_of.isoformat()}_training.csv"


def check_can_save(result: Result, allow_outside_observed_range: bool = False) -> None:
    """Raise OutsideObservedRangeError unless the run may be saved.

    A run whose as_of lies outside the observed event dates may be a real quiet period or a date the
    input doesn't cover; the two look the same. Saving it needs explicit acknowledgment, because the
    next run compares against it.
    """
    if result.outside_observed_range and not allow_outside_observed_range:
        raise OutsideObservedRangeError(
            f"--as-of {result.as_of.isoformat()} is outside the observed event dates "
            f"({result.describe_observed_range()}), so it's unknown whether that window is quiet or not "
            "covered by the input. Nothing was saved. If the date is intended, rerun with "
            "--allow-outside-observed-range (or pass allow_outside_observed_range=True to write_run)."
        )


class RunWriteError(OSError):
    """Saving failed *and* undoing the partial save failed, so the run files may not match each other."""


def write_run(
    result: Result,
    runs_dir: Path | str,
    new_domains: Collection[str] | None = None,
    *,
    allow_outside_observed_range: bool = False,
) -> tuple[Path, Path]:
    """Write runs/<as_of>.csv and runs/<as_of>_training.csv; returns both paths.

    ``new_domains`` fills the new_to_top_n column; it is left blank when not given.
    The run file always holds the full top list, because the next run compares against it.
    Refuses, before writing anything, a run outside the observed event dates unless
    ``allow_outside_observed_range`` is True (see ``check_can_save``).

    Both files are staged under hidden temporary names and swapped in with ``os.replace``, the
    training file first and the top list (the file the next run compares against) last. If saving
    fails with OSError, the files for that date are as they were before: a previous same-date run
    is kept, and an earlier-dated comparison base is never touched. RunWriteError means the undo
    itself failed; the top list is still unchanged then, but the training file may be the new one.
    This is not a transaction: a crash or kill between the two swaps can leave the new training
    file next to the old top list.
    """
    check_can_save(result, allow_outside_observed_range)
    top_path, training_path = run_paths(runs_dir, result.as_of)
    top_rows = [
        [rank, s.account.domain, s.account.company_name, f"{s.score:.1f}"]
        + [f"{s.signals[name]:.3f}" for name in WEIGHT_NAMES]
        + [s.why_now, ";".join(s.account.domains), _flag(s.account.domain, new_domains)]
        for rank, s in enumerate(result.top, start=1)
    ]
    training_rows = [
        [
            rank,
            t.account.domain,
            t.account.company_name,
            t.active_users_14d,
            t.words_14d,
            f"{t.words_per_user_day:.0f}",
            f"{t.feature_adoption:.3f}",
            t.why_now,
            ";".join(t.account.domains),
        ]
        for rank, t in enumerate(result.training, start=1)
    ]
    top_path.parent.mkdir(parents=True, exist_ok=True)
    # Order matters: the top list goes last, so it only changes once everything else has succeeded.
    _save_files([(training_path, TRAINING_COLUMNS, training_rows), (top_path, RUN_COLUMNS, top_rows)])
    return top_path, training_path


def _write_rows(f, header: list[str], rows: list[list[object]]) -> None:
    writer = csv.writer(f, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)


def _hidden_sibling(path: Path, suffix: str) -> Path:
    # Starts with "." and doesn't end in ".csv", so it can never be mistaken for a run file.
    return path.with_name(f".{path.name}.{secrets.token_hex(4)}{suffix}")


def _stage(path: Path, header: list[str], rows: list[list[object]]) -> Path:
    tmp = _hidden_sibling(path, ".tmp")
    try:
        with tmp.open("x", newline="", encoding="utf-8") as f:
            _write_rows(f, header, rows)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return  # not supported on every platform (e.g. Windows); best effort
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _save_files(files: list[tuple[Path, list[str], list[list[object]]]]) -> None:
    """Stage every file, back up the ones being replaced, then swap them in order; undo on failure."""
    staged: list[Path] = []
    backups: dict[Path, Path] = {}
    replaced: list[Path] = []
    try:
        for path, header, rows in files:
            staged.append(_stage(path, header, rows))
        for path, _, _ in files:
            if path.exists():
                backup = _hidden_sibling(path, ".bak")
                shutil.copy2(path, backup)
                backups[path] = backup
        for (path, _, _), tmp in zip(files, staged, strict=True):
            os.replace(tmp, path)
            replaced.append(path)
    except BaseException as exc:
        not_restored: list[str] = []
        for path in reversed(replaced):
            try:
                if path in backups:
                    os.replace(backups[path], path)
                    del backups[path]
                else:
                    path.unlink()
            except OSError:
                # Keep its backup (if any): it is now the only copy of the previous file.
                kept = backups.pop(path, None)
                not_restored.append(f"{path} (previous version kept as {kept})" if kept else str(path))
        for leftover in [*staged, *backups.values()]:
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass
        if not_restored:
            raise RunWriteError(
                f"saving the run failed ({exc}), and undoing it failed too: {'; '.join(not_restored)} may be "
                f"from the failed run. The top list {files[-1][0]} was not changed. Rerun the same command "
                "to save the run again."
            ) from exc
        raise
    _fsync_dir(files[-1][0].parent)
    for backup in backups.values():
        try:
            backup.unlink()
        except OSError:
            log.warning("couldn't remove the backup file %s; it is safe to delete.", backup)


def _flag(domain: str, new_domains: Collection[str] | None) -> str:
    if new_domains is None:
        return ""
    return "true" if domain in new_domains else "false"


def format_report(result: Result, config: Config) -> str:
    lines = [f"Top {len(result.top)} accounts to contact (as of {result.as_of.isoformat()})", ""]
    if result.outside_observed_range:
        lines[1:1] = [
            f"Note: {result.as_of.isoformat()} is outside the observed event dates "
            f"({result.describe_observed_range()}); scored as requested.",
        ]
    if result.top:
        width = max(len(s.account.company_name) for s in result.top)
        lines.append(f"{'#':>3}  {'Company':<{width}}  {'Score':>5}  Why now")
        for rank, s in enumerate(result.top, start=1):
            lines.append(f"{rank:>3}  {s.account.company_name:<{width}}  {s.score:>5.1f}  {s.why_now}")
    else:
        lines.append("  No accounts qualified.")

    lines += ["", f"Training play: {len(result.training)} account(s) to offer free power-feature training", ""]
    for t in result.training:
        lines.append(f"  - {t.account.company_name}: {t.why_now}")
    if not result.training:
        lines.append("  None this run.")

    lines += [
        "",
        f"Scored {result.scored} accounts. Left out: {result.skipped_open_opportunity} with an open "
        f"opportunity, {result.skipped_few_users} with fewer than "
        f"{config.scoring.min_active_users} active users in the last 14 days.",
    ]
    return "\n".join(lines)
