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
    fails with a plain OSError, the files for that date are as they were before: a previous same-date
    run is kept, and an earlier-dated comparison base is never touched. RunWriteError means the undo
    itself failed: its message says which files may be from the failed run (the top list included,
    if so) and which backups were kept. This is not a transaction: a crash or kill between the two
    swaps, or during the undo, can leave the files mismatched, and concurrent saves of the same
    date are not coordinated.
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
    """Stage every file, back up the ones being replaced, then swap them in order; undo on failure.

    What was swapped in is read from the filesystem, not from bookkeeping: os.replace either moves a
    staged file into place or leaves it where it was, so a staged file that is gone was swapped in.
    That stays right even if an interrupt lands just after os.replace returns.
    """
    staged: dict[Path, Path] = {}
    backups: dict[Path, Path] = {}
    try:
        for path, header, rows in files:
            staged[path] = _stage(path, header, rows)
        for path, _, _ in files:
            if path.exists():
                backups[path] = _hidden_sibling(path, ".bak")  # recorded first, so a partial copy is removed
                shutil.copy2(path, backups[path])
        for path, _, _ in files:
            os.replace(staged[path], path)
    except BaseException as exc:
        problems = _undo([path for path, _, _ in files], staged, backups)
        if problems:
            top = files[-1][0]
            top_note = (
                f"The top list {top} may be from the failed run, so the next run could compare against it."
                if any(path == top for path, _ in problems)
                else f"The top list {top} is unchanged."
            )
            raise RunWriteError(
                f"saving the run failed ({exc}), and undoing it failed too. "
                + " ".join(note for _, note in problems)
                + f" {top_note} Keep any backup named above until you have checked these files; rerunning "
                "the same command saves the run again. This assumes no other save of the same date ran at "
                "the same time."
            ) from exc
        raise
    _fsync_dir(files[-1][0].parent)
    for path, backup in backups.items():
        try:
            backup.unlink()
        except OSError:
            log.warning(
                "the run was saved, but the backup %s (the version of %s from before this save) couldn't be "
                "removed. It may be the only copy of that earlier version: keep it until you've checked it.",
                backup,
                path.name,
            )


def _exists(path: Path) -> bool | None:
    """Whether path exists (not following links); None when that can't be determined."""
    try:
        os.lstat(path)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return None


def _undo(paths: list[Path], staged: dict[Path, Path], backups: dict[Path, Path]) -> list[tuple[Path, str]]:
    """Put back every file that was swapped in; return (path, note) for each one that may not be back.

    Each step is checked on disk rather than trusted: os.replace and unlink either happen or don't,
    and one can complete and still raise, so after an error the result is looked up. Anything that
    can't be confirmed is reported as uncertain, and its backup is kept on disk and named.
    """
    problems: list[tuple[Path, str]] = []
    kept: set[Path] = set()

    def uncertain(path: Path, what: str) -> None:
        backup = backups.get(path)
        if backup is not None and _exists(backup) is not False:
            what += f"; its previous version is kept as {backup}"
            kept.add(path)
        elif backup is None:
            what += " (it didn't exist before this save)"
        problems.append((path, what + "."))

    for path in reversed(paths):
        tmp, backup = staged.get(path), backups.get(path)
        if tmp is None:
            continue  # never staged, so never swapped in
        swapped_out = _exists(tmp)
        if swapped_out is True:
            continue  # still staged: this file was never swapped in
        if swapped_out is None:
            uncertain(path, f"couldn't tell whether {path} was replaced, so it may be from the failed run")
            continue
        try:
            if backup is not None:
                os.replace(backup, path)
            else:
                path.unlink(missing_ok=True)
        except OSError:
            # The step may have completed before the error: a moved backup or a removed file shows it did.
            done = _exists(backup) if backup is not None else _exists(path)
            if done is not False:
                uncertain(path, f"{path} may be from the failed run")
                continue
        if backup is not None:
            del backups[path]
    for tmp in staged.values():
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    for path, backup in backups.items():
        if path not in kept:  # the original was never replaced, so this copy is redundant
            try:
                backup.unlink(missing_ok=True)
            except OSError:
                pass
    return problems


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
