import csv
import os
from datetime import date
from pathlib import Path

import pytest

from pql_scorer import cli
from pql_scorer.diff import FIX_HINT, RunFileError, compare, find_previous_run, format_diff
from pql_scorer.load import Account
from pql_scorer.score import AccountScore, Result, write_run

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"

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


def test_previous_run_ignores_files_not_named_like_runs(tmp_path):
    for name in ("2026-11-28_training.csv", "notes.csv", "2026-11-29.txt", ".2026-11-30.csv.ab12cd34.bak"):
        (tmp_path / name).write_text("domain\n")
    (tmp_path / "2026-11-10.csv").mkdir()  # an older oddity doesn't affect which run is newest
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


# --- damaged previous run files ----------------------------------------------------


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("rank,domain,company_name\n1\n", "line 2: expected 3 fields to match the header, got 1"),
        ("rank,domain,company_name\n1,a.example,A,extra\n", "line 2: expected 3 fields to match the header, got 4"),
        ("rank,domain,company_name\n\n1,a.example,A\n2\n", "line 4: expected 3 fields"),
        ("rank,domain,company_name,domains\n1,,Ghost,\n", "line 2: empty domain"),
        ("rank,domain,company_name\n1,  ,Ghost\n", "line 2: empty domain"),
    ],
)
def test_damaged_previous_run_is_refused_with_file_and_line(tmp_path, body, message):
    (tmp_path / "2026-11-24.csv").write_text(body)
    with pytest.raises(ValueError, match=message) as excinfo:
        compare(result(scored("a.example")), tmp_path)
    assert "2026-11-24.csv" in str(excinfo.value)


def test_previous_run_with_blank_lines_still_reads(tmp_path):
    (tmp_path / "2026-11-24.csv").write_text("rank,domain,company_name\n\n1,a.example,A\n\n")
    diff = compare(result(scored("a.example")), tmp_path)
    assert diff.new == frozenset() and diff.dropped == ()


# --- CLI: errors, refused dates and the comparison base ---------------------------------


def cli_args(tmp_path, *extra):
    from pql_scorer import generate as gen

    data_dir = tmp_path / "data"
    if not data_dir.exists():
        gen.generate(data_dir, seed=42)
    return ["score", "--data", str(data_dir), "--config", str(REPO_CONFIG), *extra]


def test_cli_damaged_previous_run_exits_2_and_writes_nothing(tmp_path, capsys):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "2026-11-24.csv").write_text("rank,domain,company_name\n1\n")
    assert cli.main(cli_args(tmp_path, "--runs", str(runs))) == 2
    assert "2026-11-24.csv line 2: expected 3 fields" in capsys.readouterr().err
    assert sorted(p.name for p in runs.iterdir()) == ["2026-11-24.csv"]


def test_cli_runs_path_that_is_a_file_exits_2(tmp_path, capsys):
    not_a_folder = tmp_path / "runs"
    not_a_folder.write_text("")
    assert cli.main(cli_args(tmp_path, "--runs", str(not_a_folder))) == 2
    err = capsys.readouterr().err
    assert "the runs folder" in err and "is not a folder" in err and "Traceback" not in err


def test_refused_run_never_becomes_the_comparison_base(tmp_path, capsys):
    runs = tmp_path / "runs"
    assert cli.main(cli_args(tmp_path, "--runs", str(runs), "--as-of", "2026-11-24")) == 0
    # A mistyped date between the two real runs, outside the observed events, is refused...
    assert cli.main(cli_args(tmp_path, "--runs", str(runs), "--as-of", "2026-11-30")) == 0  # inside: fine
    capsys.readouterr()
    assert cli.main(cli_args(tmp_path, "--runs", str(runs), "--as-of", "2027-11-30")) == 2
    assert not (runs / "2027-11-30.csv").exists()
    # ...so the next real run still compares against the last saved real run.
    assert cli.main(cli_args(tmp_path, "--runs", str(runs))) == 0
    assert "compared with 2026-11-30" in capsys.readouterr().out


def test_acknowledged_quiet_run_is_saved_and_compared_against(tmp_path, capsys):
    runs = tmp_path / "runs"
    assert cli.main(cli_args(tmp_path, "--runs", str(runs))) == 0
    capsys.readouterr()
    quiet = cli_args(tmp_path, "--runs", str(runs), "--as-of", "2026-12-20", "--allow-outside-observed-range")
    assert cli.main(quiet) == 0
    out = capsys.readouterr().out
    assert "Note: 2026-12-20 is outside the observed event dates" in out
    assert "compared with 2026-12-01" in out
    assert len((runs / "2026-12-20.csv").read_text().splitlines()) == 1  # a real, empty quiet-period list


# --- previous run files: refuse what write_run can't produce, accept what it can ----------------

H = "rank,domain,company_name,domains\n"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("", "not a pql-scorer run file \\(no domain column\\)"),
        ("rank,company_name\n1,A\n", "no domain column"),
        (H + "1,a.example,A,a.example\n2,A.Example,A2,\n", "line 3: domain a.example already appears on line 2"),
        (
            H + "1,a.example,A,a.example;x.example\n2,x.example,X,\n",
            "line 3: domain x.example already appears on line 2",
        ),
        (
            "rank,domain,domain,company_name\n1,a.example,b.example,A\n",
            "line 1: column\\(s\\) domain appear more than once",
        ),
        (H + "one,a.example,A,\n", "line 2: rank 'one' is not a positive whole number"),
        (H + "0,a.example,A,\n", "line 2: rank '0' is not a positive whole number"),
        (H + "-1,a.example,A,\n", "line 2: rank '-1' is not a positive whole number"),
        (H + ",a.example,A,\n", "line 2: rank '' is not a positive whole number"),
        (H + "1.5,a.example,A,\n", "line 2: rank '1.5' is not a positive whole number"),
        (H + "\u00b2,a.example,A,\n", "line 2: rank '\u00b2' is not a positive whole number"),
        (H + "1,a.example,A,\n1,b.example,B,\n", "line 3: rank 1 is repeated \\(also on line 2\\)"),
        (H + "9" * 5000 + ",a.example,A,\n", "line 2: rank 999999999999\\.\\.\\. \\(5000 digits\\) is too large"),
        (H + "1234567890,a.example,A,\n", "line 2: rank 1234567890\\.\\.\\. \\(10 digits\\) is too large"),
    ],
)
def test_malformed_previous_run_is_refused_never_guessed(tmp_path, body, message):
    path = tmp_path / "2026-11-24.csv"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(RunFileError, match=message) as excinfo:
        compare(result(scored("a.example"), scored("b.example")), tmp_path)  # no RunDiff, so nothing invented
    assert str(path) in str(excinfo.value) and FIX_HINT in str(excinfo.value)


def test_header_only_previous_run_is_valid(tmp_path):
    (tmp_path / "2026-11-24.csv").write_text(H)
    diff = compare(result(scored("a.example"), scored("b.example")), tmp_path)
    assert not diff.first_run  # compared with a real (empty) run, not treated as "no earlier run"
    assert diff.new == {"a.example", "b.example"} and diff.dropped == ()


@pytest.mark.parametrize(
    "body",
    [
        "domain,company_name\nA.EXAMPLE ,A\n",  # older file: no rank or domains column; case and spaces normalized
        H + "2,a.example,A,a.example\n1,gone.example,Gone,\n",  # ranks out of order: membership is what counts
        H.replace("domains", "domains,new_to_top_n,future_column")
        + "1,a.example,A,a.example,true,x\n2,gone.example,Gone,,false,y\n",
        "\ufeff" + H + "1,a.example,A,a.example\n2,gone.example,Gone,\n",  # BOM from a spreadsheet app
    ],
    ids=["older-columns", "ranks-out-of-order", "extra-columns", "utf8-bom"],
)
def test_legitimate_previous_runs_still_compare(tmp_path, body):
    (tmp_path / "2026-11-24.csv").write_text(body, encoding="utf-8")
    diff = compare(result(scored("a.example"), scored("b.example")), tmp_path)
    assert diff.new == {"b.example"}
    assert [d for d, _ in diff.dropped] == (["gone.example"] if "gone" in body else [])


def test_previous_run_that_is_not_utf8_is_refused(tmp_path):
    (tmp_path / "2026-11-24.csv").write_bytes((H + "1,a.example,Caf\xe9,\n").encode("latin-1"))
    with pytest.raises(RunFileError, match=r"not UTF-8 text \(bad byte at position \d+\).*CSV UTF-8"):
        compare(result(scored("a.example")), tmp_path)


def chmod_blocks_reading(path):
    """True if removing permissions really blocks reading here (not, for example, when running as root)."""
    return os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() != 0


@pytest.mark.skipif(not chmod_blocks_reading(None), reason="needs POSIX permissions and a non-root user")
def test_unreadable_previous_run_is_refused(tmp_path):
    path = tmp_path / "2026-11-24.csv"
    path.write_text(H)
    path.chmod(0)
    try:
        with pytest.raises(
            RunFileError, match=r"can't read .*2026-11-24\.csv: Permission denied\. Check its permissions"
        ):
            compare(result(scored("a.example")), tmp_path)
    finally:
        path.chmod(0o644)


@pytest.mark.skipif(not chmod_blocks_reading(None), reason="needs POSIX permissions and a non-root user")
def test_unreadable_runs_folder_is_refused(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    runs.chmod(0)
    try:
        with pytest.raises(RunFileError, match="can't read the runs folder .*: Permission denied"):
            find_previous_run(runs, AS_OF)
    finally:
        runs.chmod(0o755)


def test_hidden_leftovers_from_a_killed_save_are_never_read_as_runs(tmp_path):
    (tmp_path / "2026-11-20.csv").write_text(H)
    for name in [".2026-11-30.csv.ab12cd34.tmp", ".2026-11-29.csv.ab12cd34.bak", ".2026-11-28.csv"]:
        (tmp_path / name).write_text("garbage\n")
    assert find_previous_run(tmp_path, AS_OF).name == "2026-11-20.csv"


# --- CLI: malformed or unreadable previous runs, and failed saves -------------------------------


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (H + "1,a.example,A,\n2,a.example,A,\n", "line 3: domain a.example already appears on line 2"),
        ("rank,domain,domain\n1,a.example,b.example\n", "line 1: column(s) domain appear more than once"),
        (H + "x,a.example,A,\n", "line 2: rank 'x' is not a positive whole number"),
        (b"\xff\xfe", "not UTF-8 text"),
    ],
    ids=["duplicate-domain", "duplicate-header", "bad-rank", "encoding"],
)
def test_cli_refuses_malformed_previous_run_and_saves_nothing(tmp_path, capsys, body, message):
    runs = tmp_path / "runs"
    runs.mkdir()
    previous = runs / "2026-11-24.csv"
    previous.write_bytes(body if isinstance(body, bytes) else body.encode())
    before = previous.read_bytes()
    assert cli.main(cli_args(tmp_path, "--runs", str(runs))) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: ") and message in err and FIX_HINT in err and "Traceback" not in err
    assert sorted(p.name for p in runs.iterdir()) == ["2026-11-24.csv"]  # no new run saved
    assert previous.read_bytes() == before  # the existing file is left alone


@pytest.mark.skipif(not chmod_blocks_reading(None), reason="needs POSIX permissions and a non-root user")
def test_cli_unreadable_previous_run_exits_2(tmp_path, capsys):
    runs = tmp_path / "runs"
    runs.mkdir()
    previous = runs / "2026-11-24.csv"
    previous.write_text(H)
    previous.chmod(0)
    try:
        assert cli.main(cli_args(tmp_path, "--runs", str(runs))) == 2
    finally:
        previous.chmod(0o644)
    err = capsys.readouterr().err
    assert "can't read" in err and "Permission denied" in err and "Traceback" not in err
    assert sorted(p.name for p in runs.iterdir()) == ["2026-11-24.csv"]


def test_cli_header_only_previous_run_compares_normally(tmp_path, capsys):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "2026-11-24.csv").write_text(H)
    assert cli.main(cli_args(tmp_path, "--runs", str(runs))) == 0
    out = capsys.readouterr().out
    assert "New this run (compared with 2026-11-24): 25 account(s)" in out
    assert "Nobody dropped out since 2026-11-24." in out


def test_cli_save_failure_whose_undo_also_fails_says_what_may_be_wrong(tmp_path, capsys, monkeypatch):
    from pql_scorer import score as sc

    runs = tmp_path / "runs"
    assert cli.main(cli_args(tmp_path, "--runs", str(runs))) == 0  # an existing same-date run
    capsys.readouterr()
    real = sc.os.replace
    calls = {"n": 0}

    def failing(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] in (2, 3):  # the top list swap fails, then restoring the training file fails
            raise OSError(5, "injected")
        return real(*args, **kwargs)

    monkeypatch.setattr(sc.os, "replace", failing)
    assert cli.main(cli_args(tmp_path, "--runs", str(runs))) == 2
    err = capsys.readouterr().err
    assert "undoing it failed too" in err and "2026-12-01_training.csv may be from the failed run" in err
    assert "is unchanged" in err and "are as they were" not in err


# --- choosing the comparison base: never skip a broken latest run, never guess "first run" ------

needs_posix_user = pytest.mark.skipif(
    not chmod_blocks_reading(None), reason="needs POSIX permissions and a non-root user"
)


def test_genuinely_absent_runs_folder_means_first_run(tmp_path):
    assert find_previous_run(tmp_path / "not" / "yet" / "created", AS_OF) is None


@pytest.mark.parametrize("kind", ["dangling-link", "link-loop", "directory", "link-to-directory"])
def test_broken_latest_run_is_refused_not_skipped(tmp_path, kind):
    (tmp_path / "2026-11-20.csv").write_text(H)  # an older, valid run that must not be used silently
    latest = tmp_path / "2026-11-24.csv"
    if kind == "dangling-link":
        latest.symlink_to(tmp_path / "gone.csv")
    elif kind == "link-loop":
        latest.symlink_to(latest)
    elif kind == "directory":
        latest.mkdir()
    else:
        (tmp_path / "somewhere").mkdir()
        latest.symlink_to(tmp_path / "somewhere")
    with pytest.raises(RunFileError, match="latest earlier run .*2026-11-24\\.csv") as excinfo:
        find_previous_run(tmp_path, AS_OF)
    assert FIX_HINT in str(excinfo.value)


def test_symlinked_latest_run_that_is_valid_is_used(tmp_path):
    (tmp_path / "2026-11-20.csv").write_text(H)
    real = tmp_path / "archive.txt"
    real.write_text(H + "1,a.example,A,\n")
    (tmp_path / "2026-11-24.csv").symlink_to(real)
    assert compare(result(scored("a.example")), tmp_path).new == frozenset()


@needs_posix_user
def test_latest_run_behind_an_unsearchable_folder_is_refused(tmp_path):
    (tmp_path / "2026-11-20.csv").write_text(H)
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "run.csv").write_text(H)
    (tmp_path / "2026-11-24.csv").symlink_to(locked / "run.csv")
    locked.chmod(0)
    try:
        with pytest.raises(RunFileError, match="can't read the latest earlier run .*Permission denied"):
            find_previous_run(tmp_path, AS_OF)
    finally:
        locked.chmod(0o755)


def test_impossible_date_in_a_run_name_is_refused(tmp_path):
    (tmp_path / "2026-11-20.csv").write_text(H)
    (tmp_path / "2026-11-31.csv").write_text(H)
    with pytest.raises(RunFileError, match="2026-11-31 isn't a real date"):
        find_previous_run(tmp_path, AS_OF)


@pytest.mark.parametrize("kind", ["regular-file", "under-a-file", "dangling-link", "link-loop"])
def test_runs_path_that_is_not_a_usable_folder_is_refused(tmp_path, kind):
    runs = tmp_path / "runs"
    if kind == "regular-file":
        runs.write_text("")
        match = "is not a folder"
    elif kind == "under-a-file":
        (tmp_path / "file").write_text("")
        runs = tmp_path / "file" / "runs"
        match = "can't use the runs folder"
    elif kind == "dangling-link":
        runs.symlink_to(tmp_path / "nowhere")
        match = "is a link to something that doesn't exist"
    else:
        runs.symlink_to(runs)
        match = "can't use the runs folder"
    with pytest.raises(RunFileError, match=match):
        find_previous_run(runs, AS_OF)


def test_cli_broken_latest_run_exits_2_and_saves_nothing(tmp_path, capsys):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "2026-11-20.csv").write_text(H)
    (runs / "2026-11-24.csv").symlink_to(runs / "gone.csv")
    assert cli.main(cli_args(tmp_path, "--runs", str(runs))) == 2
    err = capsys.readouterr().err
    assert "can't read the latest earlier run" in err and "Traceback" not in err
    assert sorted(p.name for p in runs.iterdir()) == ["2026-11-20.csv", "2026-11-24.csv"]


@needs_posix_user
def test_cli_unwritable_runs_folder_reports_files_as_they_were(tmp_path, capsys):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "2026-11-24.csv").write_text(H)
    runs.chmod(0o555)  # readable, so the comparison works; not writable, so the save fails
    try:
        assert cli.main(cli_args(tmp_path, "--runs", str(runs))) == 2
    finally:
        runs.chmod(0o755)
    err = capsys.readouterr().err
    assert err.startswith("error: can't save the run to") and "Permission denied" in err
    assert "The run files for 2026-12-01 are as they were." in err
    assert sorted(p.name for p in runs.iterdir()) == ["2026-11-24.csv"]
