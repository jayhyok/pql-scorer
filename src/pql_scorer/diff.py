"""Compare this run's top accounts with the previous run's.

The previous run is the newest ``runs/YYYY-MM-DD.csv`` dated before this one.
Accounts are matched on any shared domain, so a company still counts as the same
account if a domain alias was added between runs.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from pql_scorer.score import Result

RUN_FILE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.csv$")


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
    """The newest run file dated strictly before ``as_of``, or None."""
    runs_dir = Path(runs_dir)
    if not runs_dir.is_dir():
        return None
    candidates: list[tuple[date, Path]] = []
    for path in runs_dir.iterdir():
        match = RUN_FILE.match(path.name)
        if not match or not path.is_file():
            continue
        try:
            run_date = date.fromisoformat(match.group(1))
        except ValueError:
            continue
        if run_date < as_of:
            candidates.append((run_date, path))
    return max(candidates)[1] if candidates else None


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

    Rows that don't match the header, or have no domain, are refused with the file and line, so a
    damaged run file can't crash the comparison or invent accounts that "dropped out".
    """
    with path.open(newline="") as f:
        reader = csv.reader(f)
        columns = [c.strip() for c in next(reader, None) or []]
        if "domain" not in columns:
            raise ValueError(f"{path}: not a pql-scorer run file (no domain column).")
        rows = []
        next_line = reader.line_num + 1
        for fields in reader:
            line, next_line = next_line, reader.line_num + 1
            if not fields:
                continue  # blank line
            if len(fields) != len(columns):
                raise ValueError(
                    f"{path} line {line}: expected {len(columns)} fields to match the header, got {len(fields)}. "
                    "Fix or remove this run file."
                )
            row = dict(zip(columns, fields, strict=True))
            domain = row["domain"].strip().lower()
            if not domain:
                raise ValueError(f"{path} line {line}: empty domain. Fix or remove this run file.")
            extra = (row.get("domains") or "").split(";")
            domains = {domain} | {d.strip().lower() for d in extra if d.strip()}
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
