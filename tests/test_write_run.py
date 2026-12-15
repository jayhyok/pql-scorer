"""Saving a run: a failed save must leave the run files exactly as they were.

Each test injects a failure at one step of write_run (staging either file, backing up the files it
replaces, swapping either file in, or undoing a swap) and checks what is left in the runs folder.
"""

import logging
import os
import stat
from datetime import date

import pytest

from pql_scorer import score as sc
from pql_scorer.load import Account
from pql_scorer.score import AccountScore, Result, RunWriteError, TrainingLead, run_paths, write_run

AS_OF = date(2026, 12, 1)
OLD_TOP = "rank,domain,company_name\n1,old.example,Old\n"
OLD_TRAINING = "rank,domain\n1,old.example\n"


def make_result(name="New"):
    account = Account("new.example", name, 100, "x", False, True, ["new.example"], ["u0"])
    scored = AccountScore(account, 5, 100, 50, 1, 5, dict.fromkeys(sc.WEIGHT_NAMES, 0.5), 50.0, "Why.")
    lead = TrainingLead(account, 5, 0, 50_000, 5000.0, "Heavy dictation.")
    return Result(AS_OF, [scored], [lead], 1, 0, 0, observed_first=AS_OF, observed_last=AS_OF)


def snapshot(runs):
    """Every entry in the runs folder (hidden ones included) with its bytes."""
    return {p.name: p.read_bytes() for p in sorted(runs.iterdir())} if runs.exists() else {}


@pytest.fixture
def runs(tmp_path):
    return tmp_path / "runs"


def seed_same_date_run(runs):
    runs.mkdir(exist_ok=True)
    top, training = run_paths(runs, AS_OF)
    top.write_text(OLD_TOP)
    training.write_text(OLD_TRAINING)
    (runs / "2026-11-24.csv").write_text(OLD_TOP)  # an earlier comparison base


def fail_nth_call(monkeypatch, target, name, fail_on):
    """Make target.name raise OSError on the listed (1-based) calls; other calls go through."""
    real = getattr(target, name)
    calls = {"n": 0}

    def wrapper(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] in fail_on:
            raise OSError(28, f"injected failure in {name} call {calls['n']}")
        return real(*args, **kwargs)

    monkeypatch.setattr(target, name, wrapper)


def fail_while_staging(monkeypatch, which):
    """Write part of the file, then fail, while staging the training file (1st) or top list (2nd)."""
    real = sc._write_rows
    calls = {"n": 0}

    def partial(f, header, rows):
        calls["n"] += 1
        if calls["n"] == which:
            f.write("rank,dom")  # a partial header reaches the staged file before the failure
            raise OSError(28, "injected failure while staging")
        return real(f, header, rows)

    monkeypatch.setattr(sc, "_write_rows", partial)


FAILURE_POINTS = {
    "staging the training file": lambda mp: fail_while_staging(mp, 1),
    "staging the top list": lambda mp: fail_while_staging(mp, 2),
    "backing up existing files": lambda mp: fail_nth_call(mp, sc.shutil, "copy2", {1}),
    "backing up the second file": lambda mp: fail_nth_call(mp, sc.shutil, "copy2", {2}),
    "swapping in the training file": lambda mp: fail_nth_call(mp, sc.os, "replace", {1}),
    "swapping in the top list": lambda mp: fail_nth_call(mp, sc.os, "replace", {2}),
}


@pytest.mark.parametrize("point", FAILURE_POINTS)
@pytest.mark.parametrize("same_date_run_exists", [True, False], ids=["rerun", "first-save"])
def test_failed_save_leaves_run_files_exactly_as_they_were(monkeypatch, runs, point, same_date_run_exists):
    if same_date_run_exists:
        seed_same_date_run(runs)
    elif point.startswith("backing up"):
        pytest.skip("a first save has no files to back up")
    else:
        runs.mkdir()
        (runs / "2026-11-24.csv").write_text(OLD_TOP)
    before = snapshot(runs)
    FAILURE_POINTS[point](monkeypatch)

    with pytest.raises(OSError, match="injected") as excinfo:
        write_run(make_result(), runs)

    assert not isinstance(excinfo.value, RunWriteError)  # the undo worked
    assert snapshot(runs) == before  # same files, same bytes, no hidden temp or backup files left


def test_failed_save_into_a_new_folder_leaves_it_empty(monkeypatch, runs):
    FAILURE_POINTS["swapping in the top list"](monkeypatch)
    with pytest.raises(OSError):
        write_run(make_result(), runs)
    assert snapshot(runs) == {}


def test_interrupt_while_saving_is_undone_too(monkeypatch, runs):
    seed_same_date_run(runs)
    before = snapshot(runs)
    real = sc.os.replace
    calls = {"n": 0}

    def interrupted(*args):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt
        return real(*args)

    monkeypatch.setattr(sc.os, "replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        write_run(make_result(), runs)
    assert snapshot(runs) == before


def test_failed_undo_keeps_the_top_list_and_the_previous_training_file(monkeypatch, runs):
    seed_same_date_run(runs)
    top, training = run_paths(runs, AS_OF)
    # Call 1 swaps in the training file, call 2 (the top list) fails, call 3 (the undo) fails too.
    fail_nth_call(monkeypatch, sc.os, "replace", {2, 3})

    with pytest.raises(RunWriteError) as excinfo:
        write_run(make_result(), runs)

    message = str(excinfo.value)
    assert str(training) in message and "may be from the failed run" in message
    assert f"The top list {top} is unchanged" in message
    assert top.read_text() == OLD_TOP  # the comparison base is untouched
    kept = [p for p in runs.iterdir() if p.name.startswith(f".{training.name}.") and p.suffix == ".bak"]
    assert len(kept) == 1 and kept[0].read_text() == OLD_TRAINING  # previous version kept, and named
    assert str(kept[0]) in message
    assert not [p for p in runs.iterdir() if p.suffix == ".tmp"]


def test_failed_undo_of_a_first_save_reports_the_new_training_file(monkeypatch, runs):
    runs.mkdir()
    top, training = run_paths(runs, AS_OF)
    fail_nth_call(monkeypatch, sc.os, "replace", {2})
    real_unlink = type(training).unlink

    def unlink(self, *args, **kwargs):
        if self == training:
            raise OSError(13, "injected: can't remove")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(type(training), "unlink", unlink)
    with pytest.raises(RunWriteError, match=r"may be from the failed run \(it didn't exist before this save\)"):
        write_run(make_result(), runs)
    assert not top.exists()  # no new comparison base appeared


def test_successful_rerun_after_a_failure(monkeypatch, runs):
    seed_same_date_run(runs)
    with monkeypatch.context() as mp:
        FAILURE_POINTS["swapping in the top list"](mp)
        with pytest.raises(OSError):
            write_run(make_result("First try"), runs)

    top, training = write_run(make_result("Second try"), runs)

    assert "Second try" in top.read_text() and "Second try" in training.read_text()
    assert (runs / "2026-11-24.csv").read_text() == OLD_TOP  # earlier run untouched
    assert sorted(p.name for p in runs.iterdir()) == ["2026-11-24.csv", "2026-12-01.csv", "2026-12-01_training.csv"]


def test_successful_overwrite_replaces_both_files_and_cleans_up(runs):
    seed_same_date_run(runs)
    top, training = write_run(make_result(), runs)
    assert top.read_text().splitlines()[1].startswith("1,new.example,New,")
    assert training.read_text().splitlines()[1].startswith("1,new.example,New,")
    assert not [p.name for p in runs.iterdir() if p.name.startswith(".")]


def test_backup_cleanup_failure_after_saving_only_warns(monkeypatch, runs, caplog):
    seed_same_date_run(runs)
    real_unlink = type(runs).unlink

    def unlink(self, *args, **kwargs):
        if self.suffix == ".bak":
            raise OSError(13, "injected: can't remove backup")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(type(runs), "unlink", unlink)
    with caplog.at_level(logging.WARNING):
        top, _ = write_run(make_result(), runs)
    assert "New" in top.read_text()  # the run was saved
    assert "couldn't be removed" in caplog.text and "keep it until you've checked it" in caplog.text
    assert "safe to delete" not in caplog.text
    leftovers = [p.name for p in runs.iterdir() if p.suffix == ".bak"]
    assert len(leftovers) == 2 and all(name.startswith(".") for name in leftovers)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_saved_files_get_normal_permissions(runs, tmp_path):
    plain = tmp_path / "plain.csv"
    plain.write_text("x")  # what an ordinary new file gets under the current umask
    top, training = write_run(make_result(), runs)
    expected = stat.S_IMODE(plain.stat().st_mode)
    assert stat.S_IMODE(top.stat().st_mode) == expected
    assert stat.S_IMODE(training.stat().st_mode) == expected


def test_refused_outside_range_run_writes_nothing(runs):
    outside = Result(AS_OF, [], [], 0, 0, 0, observed_first=date(2026, 11, 1), observed_last=date(2026, 11, 30))
    with pytest.raises(sc.OutsideObservedRangeError):
        write_run(outside, runs)
    assert not runs.exists()


# --- a swap that succeeds but is interrupted before it can be recorded ----------------------


def replace_then_raise(monkeypatch, on_call, exc=None):
    """os.replace call number on_call really renames the file, then raises."""
    real = sc.os.replace
    calls = {"n": 0}

    def wrapper(*args, **kwargs):
        calls["n"] += 1
        real(*args, **kwargs)
        if calls["n"] == on_call:
            raise exc or OSError(5, "injected: failed after the rename")

    monkeypatch.setattr(sc.os, "replace", wrapper)


@pytest.mark.parametrize("on_call", [1, 2], ids=["training-swapped", "top-list-swapped"])
@pytest.mark.parametrize("same_date_run_exists", [True, False], ids=["rerun", "first-save"])
def test_swap_that_lands_before_an_error_is_still_undone(monkeypatch, runs, on_call, same_date_run_exists):
    if same_date_run_exists:
        seed_same_date_run(runs)
    else:
        runs.mkdir()
    before = snapshot(runs)
    replace_then_raise(monkeypatch, on_call)

    with pytest.raises(OSError, match="failed after the rename") as excinfo:
        write_run(make_result(), runs)

    assert not isinstance(excinfo.value, RunWriteError)
    assert snapshot(runs) == before  # both files back as they were, backups and temp files gone


def test_interrupt_right_after_the_top_list_swap_is_undone(monkeypatch, runs):
    seed_same_date_run(runs)
    before = snapshot(runs)
    replace_then_raise(monkeypatch, 2, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        write_run(make_result(), runs)
    assert snapshot(runs) == before


def test_top_list_swapped_and_not_restored_is_reported_truthfully(monkeypatch, runs):
    seed_same_date_run(runs)
    top, _ = run_paths(runs, AS_OF)
    real = sc.os.replace
    calls = {"n": 0}

    def wrapper(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 3:  # the undo of the top list
            raise OSError(5, "injected: can't restore")
        real(*args, **kwargs)
        if calls["n"] == 2:  # the top list was swapped in, then something failed
            raise OSError(5, "injected: failed after the rename")

    monkeypatch.setattr(sc.os, "replace", wrapper)
    with pytest.raises(RunWriteError) as excinfo:
        write_run(make_result(), runs)

    message = str(excinfo.value)
    assert f"The top list {top} may be from the failed run" in message
    assert "is unchanged" not in message and "not changed" not in message
    assert "no other save of the same date ran at the same time" in message
    assert "New" in top.read_text()  # it really is the new file, as the message says
    kept = [p for p in runs.iterdir() if p.name.startswith(f".{top.name}.") and p.suffix == ".bak"]
    assert len(kept) == 1 and kept[0].read_text() == OLD_TOP  # the only copy of the old top list survives
    assert str(kept[0]) in message and "Keep any backup named above" in message


# --- undo steps that complete and then raise, or whose outcome can't be checked ---------------


def test_restore_that_lands_before_an_error_counts_as_restored(monkeypatch, runs):
    seed_same_date_run(runs)
    before = snapshot(runs)
    real = sc.os.replace
    calls = {"n": 0}

    def wrapper(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:  # the top list swap fails, so the training file must be put back
            raise OSError(28, "injected: top swap fails")
        real(*args, **kwargs)
        if calls["n"] == 3:  # putting the training file back works, then raises
            raise OSError(5, "injected: raised after the restore landed")

    monkeypatch.setattr(sc.os, "replace", wrapper)
    with pytest.raises(OSError, match="top swap fails") as excinfo:
        write_run(make_result(), runs)
    assert not isinstance(excinfo.value, RunWriteError)  # nothing uncertain to report
    assert snapshot(runs) == before


def test_removal_that_lands_before_an_error_counts_as_removed(monkeypatch, runs):
    runs.mkdir()
    _, training = run_paths(runs, AS_OF)
    fail_nth_call(monkeypatch, sc.os, "replace", {2})
    real_unlink = type(training).unlink

    def unlink(self, *args, **kwargs):
        real_unlink(self, *args, **kwargs)
        if self == training:
            raise OSError(5, "injected: raised after the unlink landed")

    monkeypatch.setattr(type(training), "unlink", unlink)
    with pytest.raises(OSError) as excinfo:
        write_run(make_result(), runs)
    assert not isinstance(excinfo.value, RunWriteError)
    assert snapshot(runs) == {}


def test_undo_that_cannot_check_a_swap_reports_uncertainty_and_keeps_the_backup(monkeypatch, runs):
    seed_same_date_run(runs)
    top, training = run_paths(runs, AS_OF)
    fail_nth_call(monkeypatch, sc.os, "replace", {2})
    real_lstat = sc.os.lstat

    def lstat(path, *args, **kwargs):
        name = os.fspath(path).rsplit("/", 1)[-1]
        if name.startswith(f".{training.name}.") and name.endswith(".tmp"):
            raise OSError(5, "injected: can't stat")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(sc.os, "lstat", lstat)
    with pytest.raises(RunWriteError) as excinfo:
        write_run(make_result(), runs)
    message = str(excinfo.value)
    assert f"couldn't tell whether {training} was replaced, so it may be from the failed run" in message
    kept = [p for p in runs.iterdir() if p.name.startswith(f".{training.name}.") and p.suffix == ".bak"]
    assert len(kept) == 1 and kept[0].read_text() == OLD_TRAINING and str(kept[0]) in message
    assert f"The top list {top} is unchanged" in message and top.read_text() == OLD_TOP
