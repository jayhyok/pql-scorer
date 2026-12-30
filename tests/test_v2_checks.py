"""Quality checks on the v2 outputs (2026-12-29), and the v2 demo script.

The checks read output files and work out segments, thresholds, owners and mismatches from config.yaml and
the input CSVs, without the rule code. Here each check passes on real outputs, then fails on a copy broken
on purpose. Expected values are written out by hand.
"""

from __future__ import annotations

import csv
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from pql_scorer.cli import main
from pql_scorer.v2 import checks

ROOT = Path(__file__).resolve().parents[1]
REPO_CONFIG = ROOT / "config.yaml"
DEMO_REQUESTS = ROOT / "demo" / "v2_requests" / "requests.csv"
HEADER = ["request_id", "received_date", "email", "company_name", "stated_need"]
CHECK_COUNT = 9


def _read(path: Path) -> list[dict]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def _write(path: Path, rows: list[dict], columns: list[str] | None = None) -> None:
    columns = columns or (list(rows[0]) if rows else next(csv.reader(path.open())))
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, columns, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _edit(path: Path, change) -> None:
    with path.open(newline="") as f:
        columns = next(csv.reader(f))
    _write(path, change(_read(path)), columns)


def _requests(folder: Path, rows: list[list[str]]) -> Path:
    folder.mkdir(parents=True)
    with (folder / "requests.csv").open("w", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows([HEADER, *rows])
    return folder / "requests.csv"


def _run_all(root: Path, data: Path, requests: Path, config: Path = REPO_CONFIG) -> dict[str, Path]:
    paths = {"data": data, "config": config, "requests": requests}
    for name, args in (
        ("evaluate", ["evaluate-v2", "--data", str(data)]),
        ("inbound", ["route-inbound-v2", "--data", str(data), "--requests", str(requests), "--as-of", "2026-12-15"]),
        ("growth", ["growth-list-v2", "--data", str(data)]),
    ):
        paths[name] = root / name
        assert main([*args, "--out", str(paths[name]), "--config", str(config)]) == 0
    return paths


def _args(paths: dict[str, Path]) -> list[str]:
    return [a for key, path in paths.items() for a in (f"--{key}", str(path))]


def _check(paths, capsys) -> tuple[int, str]:
    capsys.readouterr()
    code = checks.main(_args(paths))
    return code, capsys.readouterr().out


def _fails(out: str) -> dict[int, str]:
    """{check number: its FAIL block} from the printed report."""
    blocks: dict[int, str] = {}
    current = None
    for line in out.splitlines():
        if line.startswith(("PASS", "FAIL")):
            number = int(line.split()[1].rstrip("."))
            current = number if line.startswith("FAIL") else None
            if current:
                blocks[current] = line + "\n"
        elif current and line.startswith("  "):
            blocks[current] += line + "\n"
    return blocks


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    root = tmp_path_factory.mktemp("checks")
    assert main(["generate-v2-data", "--out", str(root / "data"), "--config", str(REPO_CONFIG)]) == 0
    return root / "data"


@pytest.fixture(scope="module")
def run(tmp_path_factory, generated):
    return _run_all(tmp_path_factory.mktemp("run"), generated, DEMO_REQUESTS)


@pytest.fixture
def broken(tmp_path, run):
    """A copy of the run's outputs (the inputs stay shared and untouched), to break on purpose."""
    paths = dict(run)
    for key in ("evaluate", "inbound", "growth"):
        paths[key] = Path(shutil.copytree(run[key], tmp_path / key))
    return paths


@pytest.fixture(scope="module")
def reseg(tmp_path_factory, generated):
    root = tmp_path_factory.mktemp("reseg")
    raw = yaml.safe_load(REPO_CONFIG.read_text())
    segs = {g["label"]: g for g in raw["v2"]["segments"]}
    segs["SMB"]["max"], segs["MM"]["min"] = 249, 250  # the demo's SMB 1-249, MM 250-2,499: Acme (400) becomes MM
    config = root / "config.yaml"
    config.write_text(yaml.safe_dump(raw, sort_keys=False))
    out = root / "evaluate"
    assert main(["evaluate-v2", "--data", str(generated), "--out", str(out), "--config", str(config)]) == 0
    return {"data": generated, "config": config, "evaluate": out}


# --- the demo requests, as the demo shows them ---------------------------------------------------------


def test_the_demo_requests_end_as_planned(run):
    routed = {r["request_id"]: (r["account_id"], r["owner_id"]) for r in _read(run["inbound"] / "routed.csv")}
    assert routed == {"D1": ("A-0004", "AE-8"), "D3": ("A-0002", "AE-2")}
    review = {r["request_id"]: r for r in _read(run["inbound"] / "inbound_review.csv")}
    assert set(review) == {"D2", "D4"}
    assert review["D2"]["reason_code"] == "need_unclear" and "AE-1" in review["D2"]["detail"]
    assert "stated need: SCIM" in review["D4"]["detail"]
    alerts = _read(run["inbound"] / "alerts.csv")
    assert [(a["account_id"], a["owner_id"], a["segment"], a["stated_needs"]) for a in alerts] == [
        ("A-0004", "AE-8", "Enterprise", "SCIM (2026-12-14); Audit logs (2026-12-14)")
    ]
    assert [(a["account_id"], a["owner_id"]) for a in _read(run["evaluate"] / "alerts.csv")] == [("A-0001", "AE-1")]


# --- every check passes on real outputs -----------------------------------------------------------------


def test_every_check_passes_on_the_default_run(run, capsys):
    code, out = _check(run, capsys)
    assert code == 0, out
    assert [line.split()[0] for line in out.splitlines() if line.startswith(("PASS", "FAIL"))] == ["PASS"] * 9
    assert f"All {CHECK_COUNT} checks passed." in out


def test_the_resegmented_run_passes_with_acme_as_mm_and_a_mismatch(reseg, capsys):
    alerts = _read(reseg["evaluate"] / "alerts.csv")
    assert [(a["account_id"], a["owner_id"], a["segment"]) for a in alerts] == [("A-0001", "AE-1", "MM")]
    review = _read(reseg["evaluate"] / "review_queue.csv")
    assert "A-0001" in {r["subject"] for r in review if r["reason_code"] == "owner_segment_mismatch"}
    code, out = _check(reseg, capsys)
    assert code == 0, out
    assert "not applicable without --requests, --inbound and --growth: 3, 4, 7" in out


# --- repeat requests: one run, a replayed row, and two separate runs -----------------------------------------


def test_a_two_day_repeat_in_one_run_is_one_alert_naming_both_requests(tmp_path, generated, capsys):
    requests = _requests(
        tmp_path / "req",
        [
            ["E1", "2026-12-13", "user0028@elm.example", "", "SCIM"],
            ["E2", "2026-12-14", "user0028@elm.example", "", "SCIM"],
            ["E2", "2026-12-14", "user0028@elm.example", "", "SCIM"],  # the same row replayed: processed once
        ],
    )
    paths = _run_all(tmp_path, generated, requests)
    alerts = _read(paths["inbound"] / "alerts.csv")
    assert [(a["account_id"], a["stated_needs"], a["request_ids"]) for a in alerts] == [
        ("A-0004", "SCIM (2026-12-14)", "E1;E2")
    ]
    assert [(r["request_id"], r["duplicate_count"]) for r in _read(paths["inbound"] / "routed.csv")] == [
        ("E1", "1"),
        ("E2", "2"),
    ]
    code, out = _check(paths, capsys)
    assert code == 0, out


def test_separate_runs_on_two_days_each_alert(tmp_path, generated, capsys):
    for day, rid in (("2026-12-13", "E1"), ("2026-12-14", "E2")):
        requests = _requests(tmp_path / rid / "req", [[rid, day, "user0028@elm.example", "", "SCIM"]])
        paths = _run_all(tmp_path / rid, generated, requests)
        alerts = _read(paths["inbound"] / "alerts.csv")
        assert [(a["account_id"], a["received_date"], a["request_ids"]) for a in alerts] == [("A-0004", day, rid)]
        code, out = _check(paths, capsys)
        assert code == 0, out


# --- growth alone: a synthetic comparison -------------------------------------------------------------------


def test_growth_history_changes_no_alert(tmp_path, generated, capsys):
    """Birch's gain made large (0 -> 5 over 91 days, still far below its threshold of 50): the same alerts as
    with no snapshot history at all, and every check passes."""
    grown, flat = (
        Path(shutil.copytree(generated, tmp_path / "grown")),
        Path(shutil.copytree(generated, tmp_path / "flat")),
    )
    _edit(
        grown / "account_snapshots.csv",
        lambda rows: [
            {**r, "active_people": "0"} if r["account_id"] == "A-0007" and r["snapshot_date"] == "2026-11-03" else r
            for r in rows
        ],
    )
    _edit(flat / "account_snapshots.csv", lambda rows: [])
    a = _run_all(tmp_path / "a", grown, DEMO_REQUESTS)
    b = _run_all(tmp_path / "b", flat, DEMO_REQUESTS)
    # Hazel (2,000, MM): Birch was used until the size filter (2026-12-29) took it off the list.
    hazel = next(r for r in _read(a["growth"] / "growth_list.csv") if r["account_id"] == "A-0007")
    assert (hazel["change"], hazel["adoption_alert"]) == ("6", "no")
    assert _read(b["growth"] / "growth_list.csv") == []  # no history: nobody can be ranked
    for name in ("alerts.csv", "review_queue.csv", "mock_crm_updates.csv"):
        assert (a["evaluate"] / name).read_bytes() == (b["evaluate"] / name).read_bytes(), name
    assert (a["inbound"] / "alerts.csv").read_bytes() == (b["inbound"] / "alerts.csv").read_bytes()
    for paths in (a, b):
        code, out = _check(paths, capsys)
        assert code == 0, out


# --- each check fails on a broken copy, naming what failed -----------------------------------------------------


def _first(rows, **match):
    return next(r for r in rows if all(r[k] == v for k, v in match.items()))


BREAKS = {
    "owner_changed": (
        lambda p: _edit(p["evaluate"] / "alerts.csv", lambda rows: [{**r, "owner_id": "AE-2"} for r in rows]),
        {1: ["A-0001", "AE-2", "AE-1"]},
    ),
    "segment_blank": (
        lambda p: _edit(p["inbound"] / "alerts.csv", lambda rows: [{**r, "segment": ""} for r in rows]),
        {1: ["A-0004", "no segment"]},
    ),
    "reason_blank": (
        lambda p: _edit(p["evaluate"] / "alerts.csv", lambda rows: [{**r, "reason": " "} for r in rows]),
        {1: ["A-0001", "no reason"]},
    ),
    "alert_twice": (
        lambda p: _edit(p["evaluate"] / "alerts.csv", lambda rows: rows + rows),
        {2: ["A-0001", "2 adoption alerts"]},
    ),
    "request_missing": (
        lambda p: _edit(p["inbound"] / "routed.csv", lambda rows: [r for r in rows if r["request_id"] != "D3"]),
        {3: ["D3", "no outcome"]},
    ),
    "request_in_both": (
        lambda p: _edit(
            p["inbound"] / "routed.csv", lambda rows: rows + [{**_first(rows, request_id="D3"), "request_id": "D4"}]
        ),
        {3: ["D4", "routed and in review"]},
    ),
    "request_routed_twice": (
        lambda p: _edit(p["inbound"] / "routed.csv", lambda rows: rows + [_first(rows, request_id="D3")]),
        {3: ["D3", "routed 2 times"]},
    ),
    "unknown_sender": (
        lambda p: _edit(
            p["inbound"] / "routed.csv",
            lambda rows: [{**r, "contact_id": ""} if r["request_id"] == "D1" else r for r in rows],
        ),
        {4: ["D1", "A-0004"]},
    ),
    "below_threshold": (  # Birch: 5 daily users, threshold 50 (SMB floor)
        lambda p: _edit(
            p["evaluate"] / "alerts.csv",
            lambda rows: (
                rows
                + [{**rows[0], "account_id": "A-0002", "account_name": "Birch", "owner_id": "AE-2", "segment": "SMB"}]
            ),
        ),
        # Check 6 also flagged Birch while it was on the growth list; the size filter (2026-12-29) took it off.
        {5: ["A-0002", "5 daily users", "threshold 50"]},
    ),
    "listed_account_alert_below_threshold": (  # Hazel: listed, 6 daily users, MM threshold 400
        lambda p: _edit(
            p["evaluate"] / "alerts.csv",
            lambda rows: (
                rows
                + [{**rows[0], "account_id": "A-0007", "account_name": "Hazel", "owner_id": "AE-5", "segment": "MM"}]
            ),
        ),
        {5: ["A-0007", "threshold 400"], 6: ["A-0007", "below its threshold"]},
    ),
    "alerts_in_growth_folder": (
        lambda p: shutil.copy(p["evaluate"] / "alerts.csv", p["growth"] / "alerts.csv"),
        {6: ["alerts.csv"]},
    ),
    "growth_row_claims_alert": (
        lambda p: _edit(
            p["growth"] / "growth_list.csv",
            lambda rows: [{**r, "adoption_alert": "yes"} if r["account_id"] == "A-0007" else r for r in rows],
        ),
        {6: ["A-0007"]},
    ),
    "growth_alert_type": (
        lambda p: _edit(
            p["evaluate"] / "alerts.csv",
            lambda rows: (
                rows + [{**rows[0], "account_id": "A-0007", "alert": "growth", "owner_id": "AE-5", "segment": "MM"}]
            ),
        ),
        {6: ["A-0007", "growth"]},
    ),
    "over_the_limit": (  # two real Strategic accounts (no size minimum) on AE-10's list, over a limit of 1 set here
        lambda p: (
            _limit_config(p, 1)
            or _edit(
                p["growth"] / "growth_list.csv",
                lambda rows: (
                    rows
                    + [
                        {**rows[0], "owner_id": "AE-10", "segment": "Strategic", "account_id": aid, "rank": rank}
                        for aid, rank in (("A-1005", "1"), ("A-1006", "2"))
                    ]
                ),
            )
        ),
        {7: ["AE-10", "Strategic", "2", "limit 1"]},
    ),
    "listed_under_minimum": (  # size filter (2026-12-29): Birch (60) is under SMB's minimum of 250
        lambda p: _edit(
            p["growth"] / "growth_list.csv",
            lambda rows: rows + [{**rows[0], "owner_id": "AE-2", "account_id": "A-0002", "adoption_alert": "no"}],
        ),
        {7: ["A-0002", "60 employees", "minimum of 250"]},
    ),
    "listed_without_count": (  # Fir has no employee count, so its size can't be told
        lambda p: _edit(
            p["growth"] / "growth_list.csv",
            lambda rows: rows + [{**rows[0], "owner_id": "AE-3", "account_id": "A-0005", "adoption_alert": "no"}],
        ),
        {7: ["A-0005", "no employee count"]},
    ),
    "expected_adoption_alert_removed": (
        lambda p: _edit(p["evaluate"] / "alerts.csv", lambda rows: []),
        {9: ["A-0001", "80 daily users", "threshold 80"]},
    ),
    "expected_stated_need_alert_removed": (
        lambda p: _edit(p["inbound"] / "alerts.csv", lambda rows: []),
        {9: ["D1", "A-0004", "SCIM"]},
    ),
}


@pytest.mark.parametrize("name", sorted(BREAKS))
def test_each_check_fails_on_a_broken_copy(broken, capsys, name):
    change, expected = BREAKS[name]
    change(broken)
    code, out = _check(broken, capsys)
    assert code == 1, out
    fails = _fails(out)
    assert set(expected) <= set(fails), out
    for number, words in expected.items():
        for word in words:
            assert word in fails[number], (number, word, out)
    assert "check(s) failed" in out


def test_a_missing_mismatch_row_fails(tmp_path, reseg, capsys):
    paths = dict(reseg, evaluate=Path(shutil.copytree(reseg["evaluate"], tmp_path / "evaluate")))
    _edit(
        paths["evaluate"] / "review_queue.csv",
        lambda rows: [
            r for r in rows if not (r["subject"] == "A-0001" and r["reason_code"] == "owner_segment_mismatch")
        ],
    )
    code, out = _check(paths, capsys)
    assert code == 1 and "A-0001" in _fails(out)[8] and "AE-1 covers SMB" in _fails(out)[8], out


# --- check 1 and an invalid employee count: a blank segment passes only with a size review row --------------


@pytest.fixture
def gorse_alert(tmp_path, generated):
    """A real run where Gorse (A-0006, employee count -20: no segment) gets a stated-need alert. The rules route
    it with a blank segment, and the evaluator puts Gorse in review for its size."""
    email = next(c["email"] for c in _read(generated / "contacts.csv") if c["account_id"] == "A-0006")
    requests = _requests(tmp_path / "req", [["G1", "2026-12-14", email, "", "SCIM"]])
    paths = _run_all(tmp_path, generated, requests)
    alerts = _read(paths["inbound"] / "alerts.csv")
    assert [(a["account_id"], a["owner_id"], a["segment"]) for a in alerts] == [("A-0006", "AE-2", "")]
    review = _read(paths["evaluate"] / "review_queue.csv")
    assert ("A-0006", "size_invalid") in {(r["subject"], r["reason_code"]) for r in review}
    return paths


def test_a_blank_segment_passes_for_an_invalid_count_in_size_review(gorse_alert, capsys):
    code, out = _check(gorse_alert, capsys)
    assert code == 0, out
    assert out.startswith("PASS 1.")


def test_a_blank_segment_fails_for_an_invalid_count_without_size_review(tmp_path, gorse_alert, capsys):
    paths = dict(gorse_alert, evaluate=Path(shutil.copytree(gorse_alert["evaluate"], tmp_path / "ev-copy")))
    _edit(
        paths["evaluate"] / "review_queue.csv",
        lambda rows: [r for r in rows if not (r["subject"] == "A-0006" and r["reason_code"] == "size_invalid")],
    )
    code, out = _check(paths, capsys)
    assert code == 1, out
    assert "A-0006 (stated_need): no segment" in _fails(out)[1] and "not in review for its size" in _fails(out)[1]


def test_a_blank_segment_still_fails_for_a_valid_or_missing_count(tmp_path, gorse_alert, capsys):
    """The same alert moved to Elm (3,000 employees) and to Fir (missing count: the default segment)."""
    for aid, owner in (("A-0004", "AE-8"), ("A-0005", "AE-3")):
        paths = dict(gorse_alert, inbound=Path(shutil.copytree(gorse_alert["inbound"], tmp_path / aid)))
        _edit(
            paths["inbound"] / "alerts.csv",
            lambda rows, a=aid, o=owner: [{**r, "account_id": a, "owner_id": o} for r in rows],
        )
        code, out = _check(paths, capsys)
        assert code == 1 and f"{aid} (stated_need): no segment" in _fails(out)[1], out


# --- fail closed: a missing file or column is a FAIL, never a pass or a crash ------------------------------------


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (lambda p: (p["evaluate"] / "review_queue.csv").unlink(), ["review_queue.csv", "missing"]),
        (lambda p: (p["inbound"] / "routed.csv").unlink(), ["routed.csv", "missing"]),
        (lambda p: (p["growth"] / "growth_list.csv").write_text(""), ["growth_list.csv", "no header"]),
        (
            lambda p: _drop_column(p["evaluate"] / "alerts.csv", "segment"),
            ["alerts.csv", "segment"],
        ),
        (
            lambda p: _drop_column(p["evaluate"] / "account_metrics.csv", "daily_contacts_window"),
            ["daily_contacts_window"],
        ),
        (
            lambda p: _edit(
                p["evaluate"] / "account_metrics.csv",
                lambda rows: [
                    {**r, "daily_contacts_window": "lots"} if r["account_id"] == "A-0001" else r for r in rows
                ],
            ),
            ["A-0001", "lots"],
        ),
    ],
)
def test_missing_or_unreadable_inputs_fail_closed(broken, capsys, change, words):
    change(broken)
    code, out = _check(broken, capsys)
    assert code == 1, out
    for word in words:
        assert word in out, (word, out)
    assert "All 9 checks passed" not in out


def test_a_missing_config_key_fails_closed(tmp_path, run, capsys):
    raw = yaml.safe_load(REPO_CONFIG.read_text())
    del raw["v2"]["segments"][0]["growth_list"]
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(raw))
    code, out = _check(dict(run, config=config), capsys)
    assert code == 1 and "growth_list" in out, out


def test_a_missing_size_filter_key_fails_closed(tmp_path, run, capsys):
    raw = yaml.safe_load(REPO_CONFIG.read_text())
    del raw["v2"]["segments"][1]["growth_list"]["min_share_of_segment_max"]
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(raw))
    code, out = _check(dict(run, config=config), capsys)
    assert code == 1 and "min_share_of_segment_max" in out, out


def _limit_config(paths: dict[str, Path], n: int) -> None:
    """Point the checks at a copy of config.yaml with every segment's growth_list.max_accounts set to ``n``."""
    raw = yaml.safe_load(REPO_CONFIG.read_text())
    for g in raw["v2"]["segments"]:
        g["growth_list"]["max_accounts"] = n
    paths["config"] = paths["growth"].parent / "limit-config.yaml"
    paths["config"].write_text(yaml.safe_dump(raw, sort_keys=False))


def _drop_column(path: Path, column: str) -> None:
    rows = _read(path)
    with path.open(newline="") as f:
        columns = [c for c in next(csv.reader(f)) if c != column]
    _write(path, [{k: v for k, v in r.items() if k != column} for r in rows], columns)


# --- the demo script -----------------------------------------------------------------------------------------


def test_the_demo_runs_end_to_end(tmp_path):
    bin_dir = Path(sys.executable).parent
    if not (bin_dir / "pql-scorer").exists():
        pytest.skip("pql-scorer is not installed next to this Python")
    env = {
        **os.environ,
        "PQL": str(bin_dir / "pql-scorer"),
        "PY": sys.executable,
        "DEMO_RUNS": str(tmp_path / "runs"),
    }
    done = subprocess.run(["bash", str(ROOT / "demo_v2.sh")], env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    out = done.stdout
    for heading in (
        "1. Synthetic data",
        "2. Adoption alert",
        "3. Inbound requests",
        "4. Warm outbound list: larger growing accounts",
        "5. Re-segmentation",
        "6. Quality checks",
    ):
        assert heading in out, heading
    assert "15 accounts, 11 AEs, 4 segments" in out
    assert "Hazel" in out or "A-0007" in out
    assert "SCIM (2026-12-14); Audit logs (2026-12-14)" in out
    assert out.count(f"All {CHECK_COUNT} checks passed.") == 1 and "All 6 checks passed." in out
    runs = list((tmp_path / "runs").iterdir())
    assert len(runs) == 1 and runs[0].name.startswith("demo-v2-")
    assert (runs[0] / "reseg" / "config.yaml").exists() and (runs[0] / "checks.txt").exists()
    assert "owner_id,segment,rank" not in out and "account_id,account_name" not in out  # tables, not raw CSV
