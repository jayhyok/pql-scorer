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
from collections import Counter
from pathlib import Path

import pytest
import yaml

from pql_scorer.cli import main
from pql_scorer.v2 import checks

ROOT = Path(__file__).resolve().parents[1]
REPO_CONFIG = ROOT / "config.yaml"
DEMO_REQUESTS = ROOT / "demo" / "v2_requests" / "requests.csv"
HEADER = ["request_id", "received_date", "email", "company_name", "stated_need"]
CHECK_COUNT = 18  # 9 until the demo feedback (2026-12-30) added 10-14; 15-16 the same day, later; 17-18 2026-12-31
DEMO_ENRICHMENT = ROOT / "demo" / "v2_requests" / "enrichment.csv"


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


def _run_all(
    root: Path, data: Path, requests: Path, config: Path = REPO_CONFIG, enrichment: Path | None = None
) -> dict[str, Path]:
    paths = {"data": data, "config": config, "requests": requests}
    inbound = ["route-inbound-v2", "--data", str(data), "--requests", str(requests), "--as-of", "2026-12-15"]
    inbound += ["--enrichment", str(enrichment)] if enrichment else []
    for name, args in (
        ("evaluate", ["evaluate-v2", "--data", str(data)]),
        ("inbound", inbound),
        ("growth", ["growth-list-v2", "--data", str(data), "--inbound", str(root / "inbound")]),  # as the demo does
    ):
        paths[name] = root / name
        assert main([*args, "--out", str(paths[name]), "--config", str(config)]) == 0
    return paths


def _args(paths: dict) -> list[str]:
    """Command-line arguments; a value of True is a bare flag (``require-needs``)."""
    return [a for key, path in paths.items() for a in ((f"--{key}",) if path is True else (f"--{key}", str(path)))]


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
def demo_data(tmp_path_factory):
    """The demo's data: the base rows plus the --demo accounts (2026-12-30)."""
    root = tmp_path_factory.mktemp("demo")
    assert main(["generate-v2-data", "--demo", "--out", str(root / "data"), "--config", str(REPO_CONFIG)]) == 0
    return root / "data"


@pytest.fixture(scope="module")
def run(tmp_path_factory, demo_data):
    paths = _run_all(tmp_path_factory.mktemp("run"), demo_data, DEMO_REQUESTS, enrichment=DEMO_ENRICHMENT)
    return {**paths, "require-needs": True}  # every demo request names a need (check 14)


@pytest.fixture
def broken(tmp_path, run):
    """A copy of the run's outputs (the inputs stay shared and untouched), to break on purpose."""
    paths = dict(run)
    for key in ("evaluate", "inbound", "growth"):
        paths[key] = Path(shutil.copytree(run[key], tmp_path / key))
    (tmp_path / "req").mkdir()
    paths["requests"] = Path(shutil.copy(run["requests"], tmp_path / "req" / "requests.csv"))  # never the repo file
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
    """The 20 demo requests (2026-12-30): every listed need, Other three ways, domain routing, round robin, and
    (later the same day) an existing conversation, a customer request and an expansion request."""
    requests = _read(DEMO_REQUESTS)
    assert len(requests) == 20 and all(r["stated_need"].strip() for r in requests)
    needs = {p.strip() for r in requests for p in r["stated_need"].split(";")}
    listed = yaml.safe_load(REPO_CONFIG.read_text())["v2"]["stated_need_list"]
    assert needs == set(listed)  # every value on the (unverified) need list, Other included
    routed = {r["request_id"]: (r["account_id"], r["owner_id"]) for r in _read(run["inbound"] / "routed.csv")}
    assert routed == {
        "D01": ("A-0004", "AE-8"),
        "D02": ("A-0001", "AE-1"),
        "D04": ("A-0002", "AE-2"),  # new.person@birch.example: a domain match, not a known contact
        "D05": ("A-0007", "AE-6"),
        "D07": ("A-2006", "AE-10"),
        "D08": ("A-2013", "AE-1"),  # no Sales owner: round robin among SMB AEs
        "D09": ("A-2004", "AE-9"),  # Maple, an Enterprise customer: an expansion request, no alert
        "D10": ("A-2001", "AE-2"),  # Other: billing (sales-facing), no alert
        "D11": ("A-2008", "AE-6"),
        "D16": ("", "AE-2"),  # 2026-12-31: a new company, no CRM account; 51-99 is SMB, the next SMB round-robin turn
    }
    assert [r["request_id"] for r in _read(run["inbound"] / "support.csv")] == ["D12"]  # an old support ticket
    existing = [
        (r["request_id"], r["account_id"], r["owner_id"], r["expected_close_date"])
        for r in _read(run["inbound"] / "existing_conversations.csv")
    ]
    assert existing == [("D06", "A-2002", "AE-5", "2027-01-29")]  # Kestrel: an open opportunity
    customer = [
        (r["request_id"], r["account_id"], r["cs_owner_id"], r["owner_id"])
        for r in _read(run["inbound"] / "customer_requests.csv")
    ]
    assert customer == [("D03", "A-0003", "CSM-1", "AE-5")]  # Dunlin, an Enterprise customer: not expansion
    review = {r["request_id"]: r["reason_code"] for r in _read(run["inbound"] / "inbound_review.csv")}
    assert review == {
        "D13": "personal_domain",
        "D14": "unassociated_contact",
        "D15": "ambiguous_domain",
        "D17": "need_unclear",
        "D18": "duplicate_identity",
        "D19": "sales_owner_conflict",
        "D20": "malformed_email",
    }
    d17 = next(r for r in requests if r["request_id"] == "D17")
    assert d17["other_text"] == "Can someone walk me through our account?"  # still unclear: RevOps (2026-12-30)
    d11 = next(a for a in _read(run["inbound"] / "alerts.csv") if a["request_ids"] == "D11")
    assert "also stated, sales-facing: Other (We also need a quote for the enterprise plan) (D11)" in d11["reason"]
    alerts = {a["request_ids"]: a["owner_id"] for a in _read(run["inbound"] / "alerts.csv")}
    assert alerts == {"D01": "AE-8", "D02": "AE-1", "D04": "AE-2", "D05": "AE-6", "D07": "AE-10", "D08": "AE-1"} | {
        "D11": "AE-6",
        "D16": "AE-2",  # 2026-12-31: Enforced data policy from a new company, keyed by its domain
    }  # no alert for D03 (Dunlin) or D06 (Kestrel) since their opportunities (2026-12-30)
    d16 = next(a for a in _read(run["inbound"] / "alerts.csv") if a["request_ids"] == "D16")
    assert (d16["account_id"], d16["new_company_domain"], d16["segment"]) == ("", "unknownco.example", "SMB")
    messages = _read(run["inbound"] / "mock_messages.csv")
    assert [m["request_id"] for m in messages] == sorted(routed)
    assert {(m["channels"], m["sent"]) for m in messages} == {("email; Slack", "no")}
    labels = {m["request_id"]: m["label"] for m in messages if m["label"]}
    assert labels == {"D09": "Expansion", "D16": "New company"}  # New company since 2026-12-31
    adoption = [(a["account_id"], a["segment"]) for a in _read(run["evaluate"] / "alerts.csv")]
    assert Counter(seg for _, seg in adoption) == {"SMB": 2, "MM": 1, "Enterprise": 1, "Strategic": 2}
    held = {r["subject"]: r["detail"] for r in _read(run["evaluate"] / "review_queue.csv")}
    assert held["A-2002"].startswith("adoption alert held, not routed (open opportunity)")  # Kestrel
    assert held["A-2004"].startswith("adoption alert held, not routed (Enterprise customer)")  # Maple
    listed = [(r["owner_id"], r["account_id"], r["change"]) for r in _read(run["growth"] / "growth_list.csv")]
    assert listed == [
        ("AE-1", "A-2020", "6"),  # five of the 66 accounts added 2026-12-31, one per AE
        ("AE-2", "A-2027", "8"),
        ("AE-3", "A-2031", "5"),
        ("AE-5", "A-2069", "9"),
        ("AE-6", "A-2009", "12"),  # Rowan: its request went to Support (no alert), so it stays
        ("AE-6", "A-2016", "7"),
        ("AE-6", "A-2017", "6"),
        ("AE-6", "A-2011", "5"),
        ("AE-6", "A-2010", "3"),  # Spruce: its request went to RevOps review (no alert), so it stays
        ("AE-7", "A-2071", "7"),
    ]
    left = {r["account_id"]: r["reason"] for r in _read(run["growth"] / "left_off.csv")}
    assert (left["A-0007"], left["A-2008"]) == ("stated_need_alert_sent", "stated_need_alert_sent")  # Hazel, Quince
    assert left["A-0001"] == "adoption_alert_sent;stated_need_alert_sent"  # Acme: both alerts


# --- every check passes on real outputs -----------------------------------------------------------------


def test_every_check_passes_on_the_default_run(run, capsys):
    code, out = _check(run, capsys)
    assert code == 0, out
    assert [line.split()[0] for line in out.splitlines() if line.startswith(("PASS", "FAIL"))] == ["PASS"] * CHECK_COUNT
    assert f"All {CHECK_COUNT} checks passed." in out


def test_the_resegmented_run_passes_with_acme_as_mm_and_a_mismatch(reseg, capsys):
    alerts = _read(reseg["evaluate"] / "alerts.csv")
    assert [(a["account_id"], a["owner_id"], a["segment"]) for a in alerts] == [("A-0001", "AE-1", "MM")]
    review = _read(reseg["evaluate"] / "review_queue.csv")
    assert "A-0001" in {r["subject"] for r in review if r["reason_code"] == "owner_segment_mismatch"}
    code, out = _check(reseg, capsys)
    assert code == 0, out
    assert (
        "not applicable without --requests, --inbound, --growth and --require-needs: 3, 4, 7, 10, 11, 12, 13, 14" in out
    )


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


def test_growth_history_changes_no_alert(tmp_path, demo_data, capsys):
    """Birch's gain made large (0 -> 5 over 91 days, still far below its threshold of 50): the same alerts as
    with no snapshot history at all, and every check passes."""
    grown, flat = (
        Path(shutil.copytree(demo_data, tmp_path / "grown")),
        Path(shutil.copytree(demo_data, tmp_path / "flat")),
    )
    _edit(
        grown / "account_snapshots.csv",
        lambda rows: [
            {**r, "active_people": "0"} if r["account_id"] == "A-2009" and r["snapshot_date"] == "2026-09-16" else r
            for r in rows
        ],
    )
    _edit(flat / "account_snapshots.csv", lambda rows: [])
    a = _run_all(tmp_path / "a", grown, DEMO_REQUESTS)
    b = _run_all(tmp_path / "b", flat, DEMO_REQUESTS)
    # Rowan (1,800, MM; no alert): Hazel was used until its stated-need alert (2026-12-30) took it off the list.
    rowan = next(r for r in _read(a["growth"] / "growth_list.csv") if r["account_id"] == "A-2009")
    assert (rowan["change"], rowan["adoption_alert"]) == ("20", "no")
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
        lambda p: _edit(p["inbound"] / "routed.csv", lambda rows: [r for r in rows if r["request_id"] != "D02"]),
        {3: ["D02", "no outcome"]},
    ),
    "request_in_both": (
        lambda p: _edit(
            p["inbound"] / "routed.csv", lambda rows: rows + [{**_first(rows, request_id="D02"), "request_id": "D13"}]
        ),
        {3: ["D13", "routed and in review"]},
    ),
    "request_routed_twice": (
        lambda p: _edit(p["inbound"] / "routed.csv", lambda rows: rows + [_first(rows, request_id="D02")]),
        {3: ["D02", "routed 2 times"]},
    ),
    "unknown_sender": (  # a personal address with no contact behind it, on Elm's alert
        lambda p: _edit(
            p["inbound"] / "routed.csv",
            lambda rows: [
                {**r, "contact_id": "", "email": "someone@gmail.com"} if r["request_id"] == "D01" else r for r in rows
            ],
        ),
        {4: ["D01", "A-0004"], 12: ["D01", "gmail.com"]},
    ),
    "domain_route_to_another_account": (  # D04 (birch.example, claimed only by Birch) sent to Dunlin instead
        lambda p: _edit(
            p["inbound"] / "routed.csv",
            lambda rows: [{**r, "account_id": "A-0003"} if r["request_id"] == "D04" else r for r in rows],
        ),
        {12: ["D04", "birch.example", "A-0002"]},
    ),
    "round_robin_from_another_segment": (  # Violet (SMB, no Sales owner) sent to AE-5, who covers MM
        lambda p: _edit(
            p["inbound"] / "alerts.csv",
            lambda rows: [{**r, "owner_id": "AE-5"} if r["account_id"] == "A-2013" else r for r in rows],
        ),
        {1: ["A-2013", "AE-5", "SMB"]},
    ),
    "support_request_lost": (
        lambda p: _edit(p["inbound"] / "support.csv", lambda rows: []),
        {3: ["D12", "no outcome"], 11: ["D12", "Support"]},
    ),
    "sales_other_sent_to_support": (
        lambda p: _edit(
            p["inbound"] / "support.csv",
            lambda rows: rows + [{**rows[0], "request_id": "D09"}],
        ),
        {3: ["D09"], 11: ["D09", "sales-facing"]},
    ),
    "unclear_other_routed": (
        lambda p: _edit(
            p["inbound"] / "routed.csv",
            lambda rows: rows + [{**_first(rows, request_id="D11"), "request_id": "D17", "account_id": "A-2010"}],
        ),
        {11: ["D17", "unclear"]},
    ),
    "message_missing": (
        lambda p: _edit(p["inbound"] / "mock_messages.csv", lambda rows: [r for r in rows if r["request_id"] != "D02"]),
        {10: ["D02", "no mock message"]},
    ),
    "message_marked_sent": (
        lambda p: _edit(
            p["inbound"] / "mock_messages.csv",
            lambda rows: [{**r, "sent": "yes"} if r["request_id"] == "D01" else r for r in rows],
        ),
        {10: ["D01", "sent"]},
    ),
    "message_without_requester": (
        lambda p: _edit(
            p["inbound"] / "mock_messages.csv",
            lambda rows: [
                {**r, "message": r["message"].replace("Omar Haddad", "someone")} if r["request_id"] == "D05" else r
                for r in rows
            ],
        ),
        {10: ["D05", "Omar Haddad"]},
    ),
    "message_for_a_review_request": (
        lambda p: _edit(p["inbound"] / "mock_messages.csv", lambda rows: rows + [{**rows[0], "request_id": "D13"}]),
        {10: ["D13", "not routed"]},
    ),
    "listed_with_adoption_alert": (  # Juniper (300, SMB) has an adoption alert this run
        lambda p: _edit(
            p["growth"] / "growth_list.csv",
            lambda rows: (
                rows
                + [{**rows[0], "owner_id": "AE-2", "segment": "SMB", "account_id": "A-2001", "adoption_alert": "yes"}]
            ),
        ),
        {13: ["A-2001", "adoption alert"]},
    ),
    "listed_with_stated_need_alert": (  # Hazel (2,000, MM) has a stated-need alert this run (D05)
        lambda p: _edit(
            p["growth"] / "growth_list.csv",
            lambda rows: rows + [{**rows[0], "account_id": "A-0007", "adoption_alert": "no"}],
        ),
        {13: ["A-0007", "stated-need alert"]},
    ),
    "request_without_need": (
        lambda p: _edit(
            p["requests"], lambda rows: [{**r, "stated_need": ""} if r["request_id"] == "D16" else r for r in rows]
        ),
        {14: ["D16", "no stated need"]},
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
    "listed_account_alert_below_threshold": (  # Rowan: listed, MM threshold 360 (20% of 1,800)
        lambda p: _edit(
            p["evaluate"] / "alerts.csv",
            lambda rows: (
                rows
                + [{**rows[0], "account_id": "A-2009", "account_name": "Rowan", "owner_id": "AE-6", "segment": "MM"}]
            ),
        ),
        {5: ["A-2009", "threshold 360"], 6: ["A-2009", "below its threshold"], 13: ["A-2009", "adoption"]},
    ),
    "alerts_in_growth_folder": (
        lambda p: shutil.copy(p["evaluate"] / "alerts.csv", p["growth"] / "alerts.csv"),
        {6: ["alerts.csv"]},
    ),
    "growth_row_claims_alert": (
        lambda p: _edit(
            p["growth"] / "growth_list.csv",
            lambda rows: [{**r, "adoption_alert": "yes"} if r["account_id"] == "A-2009" else r for r in rows],
        ),
        {6: ["A-2009"]},
    ),
    "growth_alert_type": (
        lambda p: _edit(
            p["evaluate"] / "alerts.csv",
            lambda rows: (
                rows + [{**rows[0], "account_id": "A-0007", "alert": "growth", "owner_id": "AE-6", "segment": "MM"}]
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
        {9: ["A-0001", "82 daily users", "threshold 80"]},
    ),
    "expected_stated_need_alert_removed": (
        lambda p: _edit(p["inbound"] / "alerts.csv", lambda rows: []),
        {9: ["D1", "A-0004", "SCIM"]},
    ),
    # 2026-12-30 (later): the form, lookup, plans and opportunities
    "plans_miscounted": (  # Acme has 83 users signed up (81 until 2026-12-31), all Growth Full
        lambda p: _edit(
            p["inbound"] / "request_context.csv",
            lambda rows: [
                {**r, "plans_on_domain": "Growth Full - 80 users"} if r["request_id"] == "D02" else r for r in rows
            ],
        ),
        {15: ["D02", "add up to 80", "83 users are signed up"]},
    ),
    "plans_for_a_personal_domain": (
        lambda p: _edit(
            p["inbound"] / "request_context.csv",
            lambda rows: [{**r, "plans_on_domain": "none"} if r["request_id"] == "D13" else r for r in rows],
        ),
        {15: ["D13", "expected 'not available'"]},
    ),
    "last_closed_lost_wrong": (
        lambda p: _edit(
            p["inbound"] / "request_context.csv",
            lambda rows: [{**r, "last_closed_lost": "none"} if r["request_id"] == "D01" else r for r in rows],
        ),
        {10: ["D01", "2026-08-14, Budget"]},
    ),
    "context_row_missing": (
        lambda p: _edit(
            p["inbound"] / "request_context.csv", lambda rows: [r for r in rows if r["request_id"] != "D05"]
        ),
        {10: ["D05", "no row in request_context.csv"]},
    ),
    "message_without_a_context_line": (
        lambda p: _edit(
            p["inbound"] / "mock_messages.csv",
            lambda rows: [
                {**r, "message": r["message"].replace("Plans on this domain:", "Plans:")}
                if r["request_id"] == "D01"
                else r
                for r in rows
            ],
        ),
        {10: ["D01", "Plans on this domain:"]},
    ),
    "open_opportunity_alerted": (  # Kestrel has an open opportunity
        lambda p: _edit(p["inbound"] / "alerts.csv", lambda rows: rows + [{**rows[0], "account_id": "A-2002"}]),
        {16: ["A-2002", "an open opportunity"]},
    ),
    "enterprise_customer_listed": (  # Maple is an Enterprise customer
        lambda p: _edit(
            p["growth"] / "growth_list.csv",
            lambda rows: rows + [{**rows[0], "owner_id": "AE-9", "account_id": "A-2004", "segment": "Enterprise"}],
        ),
        {16: ["A-2004", "warm outbound list"]},
    ),
    "enterprise_customer_routed_without_expansion": (  # D03 (Dunlin) moved from customer engagement to an AE
        lambda p: (
            _edit(p["inbound"] / "customer_requests.csv", lambda rows: []),
            _edit(
                p["inbound"] / "routed.csv",
                lambda rows: (
                    rows
                    + [
                        {
                            **rows[0],
                            "request_id": "D03",
                            "email": "dana.kim@dunlin.example",
                            "contact_id": "",
                            "account_id": "A-0003",
                        }
                    ]
                ),
            ),
        ),
        {16: ["D03", "isn't an expansion request"]},
    ),
    "expansion_sent_to_customer_engagement": (
        lambda p: _edit(
            p["inbound"] / "customer_requests.csv",
            lambda rows: rows + [{**rows[0], "request_id": "D09", "account_id": "A-2004"}],
        ),
        {16: ["D09", "expansion request sent to customer engagement"]},
    ),
    # 2026-12-31: the closed lost pause (Aspen A-2018, 14 days; Bayberry A-2019, 60 of its rep's 90) and new companies
    "paused_account_alerted": (
        lambda p: _edit(
            p["evaluate"] / "alerts.csv", lambda rows: rows + [{**rows[0], "account_id": "A-2018", "owner_id": "AE-1"}]
        ),
        {17: ["A-2018", "closed lost recently", "2026-12-01, Budget"]},
    ),
    "paused_account_listed": (
        lambda p: _edit(
            p["growth"] / "growth_list.csv",
            lambda rows: rows + [{**rows[0], "owner_id": "AE-3", "segment": "SMB", "account_id": "A-2019"}],
        ),
        {17: ["A-2019", "warm outbound list"]},
    ),
    "paused_message_without_the_note": (  # D01's message moved onto Aspen, with no closed-lost line
        lambda p: _edit(
            p["inbound"] / "mock_messages.csv",
            lambda rows: [{**r, "account_id": "A-2018"} if r["request_id"] == "D01" else r for r in rows],
        ),
        {17: ["D01", "Closed lost recently: 2026-12-01, Budget"]},
    ),
    "new_company_to_another_segment": (
        lambda p: _edit(
            p["inbound"] / "routed.csv",
            lambda rows: [{**r, "owner_id": "AE-5"} if r["request_id"] == "D16" else r for r in rows],
        ),
        {18: ["D16", "AE-5 covers MM, not SMB", "51-99"]},
    ),
    "new_company_in_review": (
        lambda p: (
            _edit(p["inbound"] / "routed.csv", lambda rows: [r for r in rows if r["request_id"] != "D16"]),
            _edit(
                p["inbound"] / "inbound_review.csv",
                lambda rows: rows + [{**rows[0], "request_id": "D16", "reason_code": "no_match"}],
            ),
        ),
        {18: ["D16", "in review"]},
    ),
    "new_company_given_an_account": (
        lambda p: _edit(
            p["inbound"] / "routed.csv",
            lambda rows: [{**r, "account_id": "A-0001"} if r["request_id"] == "D16" else r for r in rows],
        ),
        {18: ["D16", "routed with account 'A-0001'"]},
    ),
    "new_company_alert_to_another_ae": (
        lambda p: _edit(
            p["inbound"] / "alerts.csv",
            lambda rows: [{**r, "owner_id": "AE-3"} if r["request_ids"] == "D16" else r for r in rows],
        ),
        {18: ["unknownco.example", "sent to AE-3"]},
    ),
    "new_company_on_two_aes": (  # a second request from unknownco.example, routed to another SMB AE
        lambda p: (
            _edit(
                p["requests"],
                lambda rows: rows + [{**next(r for r in rows if r["request_id"] == "D16"), "request_id": "D21"}],
            ),
            _edit(
                p["inbound"] / "routed.csv",
                lambda rows: (
                    rows
                    + [{**next(r for r in rows if r["request_id"] == "D16"), "request_id": "D21", "owner_id": "AE-3"}]
                ),
            ),
        ),
        {18: ["unknownco.example", "AE-2, AE-3", "not one AE"]},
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
    assert "checks passed" not in out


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


ALL_20 = str(DEMO_REQUESTS.parent)  # DEMO_REQUESTS=...: the demo itself uses demo/v2_requests_10 (test_v2_demo.py)


def _demo_env(tmp_path: Path, internal: bool = False, short: bool = False, **more: str) -> dict[str, str]:
    bin_dir = Path(sys.executable).parent
    if not (bin_dir / "pql-scorer").exists():
        pytest.skip("pql-scorer is not installed next to this Python")
    ours = ("DEMO_REQUESTS", "DEMO_COLOR", "NO_COLOR")  # never taken from the shell the tests run in
    return {
        **{k: v for k, v in os.environ.items() if k not in ours},
        "PQL": str(bin_dir / "pql-scorer"),
        "PY": sys.executable,
        "DEMO_RUNS": str(tmp_path / "runs"),
        "DEMO_INTERNAL": "1" if internal else "0",
        "DEMO_SHORT": "1" if short else "0",
        "DEMO_PAUSE": "7",  # counted, not waited for: ``sleep`` below only logs its argument
        "PATH": f"{_fake_sleep(tmp_path)}{os.pathsep}{os.environ['PATH']}",
        **more,
    }


def _demo(tmp_path: Path, internal: bool = False, short: bool = False, **more: str) -> tuple[str, Path]:
    env = _demo_env(tmp_path, internal, short, **more)
    done = subprocess.run(["bash", str(ROOT / "demo_v2.sh")], env=env, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stdout + done.stderr
    runs = list((tmp_path / "runs").iterdir())
    assert len(runs) == 1 and runs[0].name.startswith("demo-v2-")
    return done.stdout, runs[0]


def _fake_sleep(tmp_path: Path) -> Path:
    """A ``sleep`` first on PATH that records each pause in tmp_path/pauses.log instead of waiting."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    script = bin_dir / "sleep"
    script.write_text(f'#!/bin/sh\necho "$1" >> "{tmp_path / "pauses.log"}"\n')
    script.chmod(0o755)
    return bin_dir


def _pauses(tmp_path: Path) -> list[str]:
    log = tmp_path / "pauses.log"
    return log.read_text().split() if log.exists() else []


def test_the_short_demo_fits_120_columns_and_pauses_nine_times(tmp_path):
    """DEMO_SHORT=1 (2026-12-30): for a two-minute recording."""
    out, run = _demo(tmp_path, short=True, DEMO_REQUESTS=ALL_20)
    lines = out.splitlines()
    assert max(len(line) for line in lines) <= 120, max(lines, key=len)
    # steps 1-5, then in step 2 (2026-12-30, later) the form table, the lookup table, routed, three messages
    assert _pauses(tmp_path) == ["7"] * 9
    assert "Mock message (email + Slack, not sent)" not in out  # no message column in short mode
    for rid in ("D01", "D16", "D09"):  # closed lost, a new company, expansion (D16 since 2026-12-31)
        assert f"Talk to Sales request {rid} from" in out
    assert "request D02 from" not in out and "request D08 from" not in out
    for text in ("Submitted on the form:", "Looked up (synthetic", "Already have an owner", "Held, not sent"):
        assert text in out, text
    assert "Expansion: Talk to Sales request D09" in out and "    Last closed lost  2026-08-14, Budget" in out
    assert "(differs: 400" in out  # D02 Acme: the form's 500-2499 and our 400, both shown
    assert "linkedin.example" not in out.split("Mock messages")[0]  # links only in the messages and the CSV
    assert "The full message for every routed request, with the form answers, is in mock_messages.csv." in out
    assert "Left off the list, by reason (one account can have more than one reason):" in out
    assert "adoption_alert_sent" in out and "A-2012" not in out  # counts, not the account table
    assert f"All {CHECK_COUNT} checks passed." in out
    assert (run / "inbound" / "mock_messages.csv").exists()


def test_the_default_demo_pauses_only_before_each_step(tmp_path):
    _demo(tmp_path)
    assert _pauses(tmp_path) == ["7"] * 5


def test_the_demo_runs_end_to_end(tmp_path):
    """The order and content asked for in the demo feedback (2026-12-30)."""
    out, run = _demo(tmp_path, DEMO_REQUESTS=ALL_20)
    headings = [
        "1. Synthetic data",
        "2. Primary alert: inbound stated need",
        "3. Secondary alert: meaningful adoption",  # the deck's names (2026-12-31)
        "4. Warm outbound: high-fit accounts (at least half of their segment's top size; Strategic has no minimum)",
        "5. Quality checks",
    ]
    assert [out.index(h) for h in headings] == sorted(out.index(h) for h in headings)
    assert "Re-segmentation" not in out and "Internal:" not in out  # shown only with DEMO_INTERNAL=1
    assert "Segments are set in config.yaml" not in out  # removed 2026-12-30
    assert "100 accounts, 11 AEs, 4 segments" in out  # 34 until A-2020 to A-2085 (2026-12-31)
    for text in (
        # requester fields shown directly; since 2026-12-31 the department is the contact record's when it has one
        "Maria Lopez, IT Director, IT",
        "Pricing for 300 more seats",  # Other's text (the form table names only the need since 2026-12-30, later)
        "Submitted on the form:",
        "Looked up (synthetic",
        "Already have an owner",
        "Held, not sent",
        "Mock message (email + Slack, not sent)",
        "Sent to Support (not Sales):",
        "Sent to RevOps for review:",
        "Daily users needed",
        "List minimum (employees)",
        "Time period",
        "last 90 days",
        "+12",
        "adoption_alert_sent",
        "stated_need_alert_sent",
        "accounts with an alert in the same run are left off",
    ):
        assert text in out, text
    assert "Sent to a person for review" not in out and "Days compared" not in out
    assert out.count(f"All {CHECK_COUNT} checks passed.") == 1
    checks_txt = (run / "checks.txt").read_text()  # the re-segmented checks still ran, quietly
    assert (
        f"All {CHECK_COUNT} checks passed." in checks_txt and "All 7 checks passed." in checks_txt
    )  # 6 until check 17 (2026-12-31)
    assert (run / "reseg" / "config.yaml").exists()
    assert "owner_id,segment,rank" not in out and "account_id,account_name" not in out  # tables, not raw CSV


def test_the_internal_demo_also_shows_the_resegmentation(tmp_path):
    out, _ = _demo(tmp_path, internal=True)
    assert "Internal: re-segmentation" in out and "owner_segment_mismatch" in out
    assert out.count("All 7 checks passed.") == 1  # 6 until check 17 (2026-12-31)
