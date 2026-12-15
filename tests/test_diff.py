import csv
from datetime import date

import pytest

from pql_scorer import cli
from pql_scorer.diff import compare, find_previous_run, format_diff
from pql_scorer.load import Account
from pql_scorer.score import AccountScore, Result, write_run

AS_OF = date(2026, 12, 1)


def scored(domain, *aliases, score=50.0):
    account = Account(
        domain=domain,
        company_name=domain.split(".")[0].title(),
        employee_count=100,
        industry="Software",
        has_open_opportunity=False,
        in_accounts_csv=True,
        domains=[domain, *aliases],
    )
    signals = dict.fromkeys(("active_users_14d", "wow_growth", "paid_share", "size_fit"), 0.5)
    return AccountScore(account, 5, 100, 100, 1, 5, signals, score, f"Why {domain}.")


def result(*scores, as_of=AS_OF):
    # Events observed through as_of, so the run is inside the observed range and can be saved.
    return Result(as_of, list(scores), [], len(scores), 0, 0, observed_first=as_of, observed_last=as_of)


def write_previous(runs_dir, as_of, rows):
    """rows: [(domain, domains)]"""
    runs_dir.mkdir(parents=True, exist_ok=True)
    path = runs_dir / f"{as_of}.csv"
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["rank", "domain", "company_name", "domains"])
        for rank, (domain, domains) in enumerate(rows, start=1):
            writer.writerow([rank, domain, domain.split(".")[0].title(), domains])
    return path


# --- finding the previous run ------------------------------------------------


def test_previous_run_is_the_newest_one_before_as_of(tmp_path):
    for name in ("2026-11-10.csv", "2026-11-24.csv", "2026-11-17.csv", "2026-12-01.csv", "2026-12-08.csv"):
        (tmp_path / name).write_text("domain\n")
    assert find_previous_run(tmp_path, AS_OF) == tmp_path / "2026-11-24.csv"


def test_previous_run_ignores_other_files(tmp_path):
    for name in ("2026-11-28_training.csv", "2026-13-01.csv", "notes.csv", "2026-11-29.txt"):
        (tmp_path / name).write_text("domain\n")
    (tmp_path / "2026-11-30.csv").mkdir()
    (tmp_path / "2026-11-20.csv").write_text("domain\n")
    assert find_previous_run(tmp_path, AS_OF) == tmp_path / "2026-11-20.csv"


def test_no_previous_run(tmp_path):
    assert find_previous_run(tmp_path / "missing", AS_OF) is None
    assert find_previous_run(tmp_path, AS_OF) is None
    (tmp_path / "2026-12-01.csv").write_text("domain\n")  # same day doesn't count
    assert find_previous_run(tmp_path, AS_OF) is None


# --- comparing ---------------------------------------------------------------


def test_new_staying_and_dropped_accounts(tmp_path):
    write_previous(tmp_path, "2026-11-24", [("stay.example", "stay.example"), ("gone.example", "gone.example")])
    diff = compare(result(scored("stay.example"), scored("fresh.example")), tmp_path)
    assert diff.previous_as_of == date(2026, 11, 24)
    assert diff.new == {"fresh.example"}
    assert diff.dropped == (("gone.example", "Gone"),)
    assert not diff.first_run


def test_first_run_marks_everything_new(tmp_path):
    diff = compare(result(scored("a.example"), scored("b.example")), tmp_path)
    assert diff.first_run
    assert diff.new == {"a.example", "b.example"}
    assert diff.dropped == ()


def test_accounts_match_on_any_shared_domain(tmp_path):
    # Last run, before an alias was added, the company showed up under acmeio.example.
    write_previous(tmp_path, "2026-11-24", [("acmeio.example", "acmeio.example")])
    diff = compare(result(scored("acme.example", "acmeio.example")), tmp_path)
    assert diff.new == frozenset()
    assert diff.dropped == ()


def test_matching_is_case_insensitive_and_tolerates_old_files_without_domains_column(tmp_path):
    tmp_path.joinpath("2026-11-24.csv").write_text("rank,domain\n1,Stay.EXAMPLE\n")
    diff = compare(result(scored("stay.example")), tmp_path)
    assert diff.new == frozenset()


def test_previous_file_without_domain_column_is_an_error(tmp_path):
    tmp_path.joinpath("2026-11-24.csv").write_text("rank,company\n1,Acme\n")
    with pytest.raises(ValueError, match="not a pql-scorer run file"):
        compare(result(scored("a.example")), tmp_path)


# --- output ------------------------------------------------------------------


def test_run_file_flags_new_accounts(tmp_path):
    current = result(scored("stay.example"), scored("fresh.example"))
    write_previous(tmp_path, "2026-11-24", [("stay.example", "stay.example")])
    top_path, _ = write_run(current, tmp_path, compare(current, tmp_path).new)
    flags = {r["domain"]: r["new_to_top_n"] for r in csv.DictReader(top_path.open())}
    assert flags == {"stay.example": "false", "fresh.example": "true"}


def test_format_diff(tmp_path):
    write_previous(tmp_path, "2026-11-24", [("stay.example", "stay.example"), ("gone.example", "gone.example")])
    current = result(scored("stay.example"), scored("fresh.example", score=40.0))
    text = format_diff(compare(current, tmp_path), current)
    assert "New this run (compared with 2026-11-24): 1 account(s)" in text
    assert "#2 Fresh (40.0): Why fresh.example." in text
    assert "Dropped out since 2026-11-24: Gone" in text
    assert "Stay" not in text

    only_new = format_diff(compare(current, tmp_path), current, only_new=True)
    assert "Fresh" in only_new and "Dropped" not in only_new


def test_format_diff_first_run(tmp_path):
    current = result(scored("a.example"), scored("b.example"))
    diff = compare(current, tmp_path)
    assert format_diff(diff, current) == "New this run: no earlier run found, so all 2 accounts count as new."
    only_new = format_diff(diff, current, only_new=True)
    assert "#1 A" in only_new and "#2 B" in only_new


# --- end to end ----------------------------------------------------------------


def test_two_runs_flag_only_accounts_new_to_the_top_list(tmp_path, capsys):
    from pathlib import Path

    config = Path(__file__).resolve().parents[1] / "config.yaml"
    data_dir, runs = tmp_path / "data", tmp_path / "runs"
    cli.main(["generate", "--seed", "42", "--out", str(data_dir)])
    base = ["score", "--data", str(data_dir), "--runs", str(runs), "--config", str(config)]
    assert cli.main([*base, "--as-of", "2026-11-24"]) == 0
    capsys.readouterr()
    assert cli.main([*base, "--only-new"]) == 0
    printed = capsys.readouterr().out

    previous = {r["domain"] for r in csv.DictReader((runs / "2026-11-24.csv").open())}
    current = list(csv.DictReader((runs / "2026-12-01.csv").open()))
    flagged = {r["domain"] for r in current if r["new_to_top_n"] == "true"}

    assert len(current) == 25  # the run file keeps the full list even with --only-new
    assert flagged == {r["domain"] for r in current} - previous
    assert flagged  # the data changes enough in a week to bring someone new in
    for row in current:
        assert (row["company_name"] in printed) == (row["domain"] in flagged)
