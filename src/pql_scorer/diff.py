"""Compare this run's top accounts with the previous run's.

The previous run is the newest ``runs/YYYY-MM-DD.csv`` dated before this one.
Accounts are matched on any shared domain, so a company still counts as the same
account if a domain alias was added between runs.
"""

from __future__ import annotations

import csv
import os
import re
import stat
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from pql_scorer.score import Result

RUN_FILE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.csv$")
FIX_HINT = "Fix the file, or move it out of the runs folder, then rerun."


class RunFileError(ValueError):
    """An earlier run file (or the runs folder) can't be read or isn't a valid run file.

    Raised instead of guessing, so malformed input never invents new or dropped accounts.
    """


@dataclass(frozen=True)
class RunDiff:
    previous_path: Path | None  # None when there is no earlier run
    previous_as_of: date | None
    new: frozenset[str]  # main domains in this run's top list that weren't in the previous one
    dropped: tuple[tuple[str, str], ...]  # (domain, company_name) in the previous top list, not in this one

    @property
    def first_run(self) -> bool:
        return self.previous_path is None


def find_previous_run(runs_dir: Path | str, as_of: date) -> Path | None:
    """The newest run file dated strictly before ``as_of``; None only when there is none.

    None means a first run, so it is returned only when that is certain: the runs folder doesn't
    exist at all, or holds no run file dated before ``as_of``. Anything that would make the choice
    a guess raises RunFileError instead of quietly falling back to an older run or to none: a runs
    path that isn't a usable folder (a file, a broken or looping link, unreadable), a run-like name
    with an impossible date, or a newest run that isn't a readable file. Names that don't look like
    runs (training files, hidden temporary and backup files, other files) are ignored.
    """
    runs_dir = Path(runs_dir)
    try:
        folder = os.stat(runs_dir)
    except FileNotFoundError as exc:
        if os.path.lexists(runs_dir):
            raise RunFileError(
                f"the runs folder {runs_dir} is a link to something that doesn't exist. Point it at a folder."
            ) from exc
        return None  # genuinely absent: this is the first run
    except OSError as exc:
        raise RunFileError(f"can't use the runs folder {runs_dir}: {exc.strerror or exc}.") from exc
    if not stat.S_ISDIR(folder.st_mode):
        raise RunFileError(f"the runs folder {runs_dir} is not a folder. Point it at a folder.")
    try:
        entries = list(runs_dir.iterdir())
    except OSError as exc:
        raise RunFileError(
            f"can't read the runs folder {runs_dir}: {exc.strerror or exc}. Check its permissions."
        ) from exc
    candidates: list[tuple[date, Path]] = []
    for path in entries:
        match = RUN_FILE.match(path.name)
        if not match:
            continue
        try:
            run_date = date.fromisoformat(match.group(1))
        except ValueError as exc:
            raise RunFileError(
                f"{path}: named like a run file, but {match.group(1)} isn't a real date, so the latest run "
                f"can't be determined. Rename it or move it out of the runs folder, then rerun."
            ) from exc
        if run_date < as_of:
            candidates.append((run_date, path))
    if not candidates:
        return None
    latest = max(candidates)[1]
    try:
        entry = os.stat(latest)  # follows links: a broken or looping link fails here
    except OSError as exc:
        raise RunFileError(
            f"can't read the latest earlier run {latest}: {exc.strerror or exc}. It is not skipped, so the "
            f"comparison doesn't silently use an older run. {FIX_HINT}"
        ) from exc
    if not stat.S_ISREG(entry.st_mode):
        raise RunFileError(f"the latest earlier run {latest} is not a regular file. {FIX_HINT}")
    return latest


def compare(result: Result, runs_dir: Path | str) -> RunDiff:
    previous_path = find_previous_run(runs_dir, result.as_of)
    if previous_path is None:
        return RunDiff(None, None, frozenset(s.account.domain for s in result.top), ())

    previous = _read_previous(previous_path)
    previous_domains = {d for row in previous for d in row[2]}
    current_domains = {d for s in result.top for d in s.account.domains}
    new = frozenset(s.account.domain for s in result.top if not set(s.account.domains) & previous_domains)
    dropped = tuple((domain, name) for domain, name, domains in previous if not domains & current_domains)
    return RunDiff(previous_path, date.fromisoformat(previous_path.stem), new, dropped)


def _read_previous(path: Path) -> list[tuple[str, str, set[str]]]:
    """(domain, company_name, every domain of the account) for each row of a run file.

    A header-only file is a valid run in which no account qualified. Anything else that a run file
    written by write_run can't contain is refused with the file and line, rather than guessed at:
    rows that don't match the header, an empty or repeated domain (each account appears once), a
    repeated header column, a rank that isn't a unique positive whole number, text that isn't UTF-8,
    or a file that can't be read. Older run files without a rank or domains column are accepted.
    """
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:  # -sig: tolerate a BOM from spreadsheet apps
            return _parse_run_rows(path, csv.reader(f))
    except UnicodeDecodeError as exc:
        raise RunFileError(
            f"{path}: not UTF-8 text (bad byte at position {exc.start}). If it was saved from a spreadsheet "
            f'app, save it again as "CSV UTF-8". {FIX_HINT}'
        ) from exc
    except OSError as exc:
        raise RunFileError(f"can't read {path}: {exc.strerror or exc}. Check its permissions. {FIX_HINT}") from exc


def _parse_run_rows(path: Path, reader) -> list[tuple[str, str, set[str]]]:
    columns = [c.strip() for c in next(reader, None) or []]
    if "domain" not in columns:
        raise RunFileError(f"{path}: not a pql-scorer run file (no domain column). {FIX_HINT}")
    repeated = sorted({c for c in columns if columns.count(c) > 1 and c})
    if repeated:
        raise RunFileError(
            f"{path} line 1: column(s) {', '.join(repeated)} appear more than once in the header. {FIX_HINT}"
        )
    rows: list[tuple[str, str, set[str]]] = []
    domain_lines: dict[str, int] = {}
    rank_lines: dict[int, int] = {}
    next_line = reader.line_num + 1
    for fields in reader:
        line, next_line = next_line, reader.line_num + 1
        if not fields:
            continue  # blank line
        where = f"{path} line {line}"
        if len(fields) != len(columns):
            raise RunFileError(
                f"{where}: expected {len(columns)} fields to match the header, got {len(fields)}. {FIX_HINT}"
            )
        row = dict(zip(columns, fields, strict=True))
        if "rank" in row:
            text = row["rank"].strip()
            if re.fullmatch(r"[0-9]{10,}", text):  # also keeps int() below its digit limit
                raise RunFileError(f"{where}: rank {text[:12]}... ({len(text)} digits) is too large. {FIX_HINT}")
            if not re.fullmatch(r"[0-9]+", text) or int(text) < 1:  # ASCII digits only
                raise RunFileError(f"{where}: rank {text!r} is not a positive whole number. {FIX_HINT}")
            if int(text) in rank_lines:
                raise RunFileError(
                    f"{where}: rank {int(text)} is repeated (also on line {rank_lines[int(text)]}). {FIX_HINT}"
                )
            rank_lines[int(text)] = line
        domain = row["domain"].strip().lower()
        if not domain:
            raise RunFileError(f"{where}: empty domain. {FIX_HINT}")
        extra = (row.get("domains") or "").split(";")
        domains = {domain} | {d.strip().lower() for d in extra if d.strip()}
        for d in sorted(domains):
            if d in domain_lines:
                raise RunFileError(
                    f"{where}: domain {d} already appears on line {domain_lines[d]}; each account should "
                    f"appear once. {FIX_HINT}"
                )
        for d in domains:
            domain_lines[d] = line
        rows.append((domain, row.get("company_name") or domain, domains))
    return rows


def format_diff(diff: RunDiff, result: Result, only_new: bool = False) -> str:
    new_scores = [(rank, s) for rank, s in enumerate(result.top, start=1) if s.account.domain in diff.new]
    if diff.first_run:
        lines = [f"New this run: no earlier run found, so all {len(result.top)} accounts count as new."]
        if not only_new:
            return lines[0]
    else:
        lines = [f"New this run (compared with {diff.previous_as_of.isoformat()}): {len(new_scores)} account(s)"]
    lines.append("")
    for rank, s in new_scores:
        lines.append(f"  #{rank} {s.account.company_name} ({s.score:.1f}): {s.why_now}")
    if not new_scores:
        lines.append("  None.")
    if not diff.first_run and not only_new:
        lines.append("")
        if diff.dropped:
            names = ", ".join(name for _, name in diff.dropped)
            lines.append(f"Dropped out since {diff.previous_as_of.isoformat()}: {names}")
        else:
            lines.append(f"Nobody dropped out since {diff.previous_as_of.isoformat()}.")
    return "\n".join(lines)
