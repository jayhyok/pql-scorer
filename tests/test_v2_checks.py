"""Quality checks on the v2 outputs (2026-12-29), and the v2 demo script.

The checks read output files and work out segments, thresholds, owners and mismatches from config.yaml and
the input CSVs, without the rule code. Here each check passes on real outputs, then fails on a copy broken
on purpose. Expected values are written out by hand.
"""

from __future__ import annotations

import csv
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from adoption_on import ADOPTION_CONFIG, RAW_ON
from small_orgs_off import SMALL_ORGS_OFF

from pql_scorer.cli import main
from pql_scorer.v2 import checks

ROOT = Path(__file__).resolve().parents[1]
REPO_CONFIG = ROOT / "config.yaml"
DEMO_REQUESTS = ROOT / "demo" / "v2_requests" / "requests.csv"
HEADER = ["request_id", "received_date", "email", "company_name", "stated_need"]
CHECK_COUNT = 21  # 9 until the demo feedback (2026-12-30) added 10-14; 15-16 the same day, later; 17-21 2026-12-31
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
        # the same requests as the checks get: without them the evaluator can't run admin_clicks, and check 19 says so
        ("evaluate", ["evaluate-v2", "--data", str(data), "--requests", str(requests)]),
        ("inbound", inbound),
        (
            "high-fit",  # as the demo does
            [
                "high-fit-alerts-v2",
                "--data",
                str(data),
                "--inbound",
                str(root / "inbound"),
                "--requests",
                str(requests),
            ],
        ),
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
    """The 20 requests, with the small-org rule off so every one still ends where it was planned to."""
    root = tmp_path_factory.mktemp("run")
    paths = _run_all(root, demo_data, DEMO_REQUESTS, config=SMALL_ORGS_OFF, enrichment=DEMO_ENRICHMENT)
    return {**paths, "require-needs": True}  # every demo request names a need (check 14)


@pytest.fixture
def broken(tmp_path, run):
    """A copy of the run's outputs (the inputs stay shared and untouched), to break on purpose."""
    paths = dict(run)
    for key in ("evaluate", "inbound", "high-fit"):
        paths[key] = Path(shutil.copytree(run[key], tmp_path / key))
    (tmp_path / "req").mkdir()
    paths["requests"] = Path(shutil.copy(run["requests"], tmp_path / "req" / "requests.csv"))  # never the repo file
    return paths


@pytest.fixture(scope="module")
def reseg(tmp_path_factory, generated):
    root = tmp_path_factory.mktemp("reseg")
    raw = yaml.safe_load(ADOPTION_CONFIG.read_text())  # the base data's one alert is Acme's adoption alert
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
        "D07": ("A-2006", "AE-11"),
        "D08": ("A-2013", "AE-1"),  # no Sales owner: round robin among SMB AEs
        "D09": ("A-2004", "AE-9"),  # Maple, an Enterprise customer: an expansion request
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
    assert alerts == {"D01": "AE-8", "D02": "AE-1", "D04": "AE-2", "D05": "AE-6", "D07": "AE-11", "D08": "AE-1"} | {
        "D09": "AE-9",  # 2026-12-31: Maple, a Closed Won account: an expansion request alerts
        "D11": "AE-6",
        "D16": "AE-2",  # 2026-12-31: Enforced data policy from a new company, keyed by its domain
        "D03": "CSM-1",  # 2027-01-01: Dunlin, a Closed Won account: its CSM, not its AE
        "D06": "AE-5",  # 2027-01-01: Kestrel, an open opportunity: the AE who has it
    }
    d16 = next(a for a in _read(run["inbound"] / "alerts.csv") if a["request_ids"] == "D16")
    assert (d16["account_id"], d16["new_company_domain"], d16["segment"]) == ("", "unknownco.example", "SMB")
    messages = _read(run["inbound"] / "mock_messages.csv")
    assert [m["request_id"] for m in messages] == sorted([*routed, "D03", "D06"])
    assert {(m["channels"], m["sent"]) for m in messages} == {("email; Slack", "no")}
    labels = {m["request_id"]: m["label"] for m in messages if m["label"]}
    assert labels == {"D09": "Expansion", "D16": "New company"} | {  # New company since 2026-12-31
        "D03": "Customer request",
        "D06": "Existing conversation",
    }
    signals = [(a["account_id"], a["alert"]) for a in _read(run["evaluate"] / "alerts.csv")]
    # Juniper (A-2001) isn't here: D10, its own request, came after the admin's clicks.
    alerted = ("A-0001", "A-2003", "A-2005", "A-2006", "A-2007", "A-2043", "A-2070", "A-2078")  # the last 3: new
    assert signals == [(aid, "meaningful_signal") for aid in alerted]
    held = {r["subject"]: r["detail"] for r in _read(run["evaluate"] / "review_queue.csv")}
    assert held["A-2002"].startswith("high-intent alert held, not routed (open opportunity)")  # Kestrel
    assert held["A-2004"].startswith("high-intent alert held, not routed (Enterprise customer)")  # Maple
    today = [(r["owner_id"], r["account_id"]) for r in _read(run["high-fit"] / "high_fit_alerts.csv")]
    # Fennimore and Ellesquay, and Cinder Studios (18 employees) only because the small-org rule is off here
    assert today == [("AE-3", "A-1001"), ("AE-2", "A-2027"), ("AE-8", "A-2079")]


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
        "not applicable without --requests, --inbound, --high-fit and --require-needs: 3, 4, 6, 7, 10, 11, 12, 13, 14"
        in out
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


# --- each check fails on a broken copy, naming what failed -----------------------------------------------------


def _change(path: Path, aid: str, key: str = "account_id", **values) -> None:
    """Set cells on one account's rows; a callable gets the old value."""
    rows = _read(path)
    assert any(r[key] == aid for r in rows), (path.name, aid)
    for r in rows:
        if r[key] == aid:
            r.update({k: v(r[k]) if callable(v) else v for k, v in values.items()})
    _edit(path, lambda _: rows)


def _swap(path: Path, aid: str, old: str, new: str, column: str = "reason") -> None:
    """Replace text that is there in one account's cell, so a case can't pass by changing nothing."""
    key = "subject" if path.name == "review_queue.csv" else "account_id"
    assert any(old in r[column] for r in _read(path) if r[key] == aid), (path.name, aid, old)
    _change(path, aid, key, **{column: lambda text: text.replace(old, new)})


def _without(path: Path, key: str, aid: str) -> None:
    assert any(r[key] == aid for r in _read(path)), (path.name, aid)
    _edit(path, lambda rows: [r for r in rows if r[key] != aid])


def _more_fit(p: dict, **values) -> None:
    """One more high-fit alert, a copy of the first with ``values``."""
    _edit(p["high-fit"] / "high_fit_alerts.csv", lambda rows: [*rows, {**rows[0], **values}])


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
        {2: ["A-0001", "2 meaningful_signal alerts"]},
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
    "request_without_need": (
        lambda p: _edit(
            p["requests"], lambda rows: [{**r, "stated_need": ""} if r["request_id"] == "D16" else r for r in rows]
        ),
        {14: ["D16", "no stated need"]},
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
    "open_opportunity_alert_for_another_request": (  # Kestrel's own alert is for D06 only
        lambda p: _change(p["inbound"] / "alerts.csv", "A-2002", request_ids="D06;D01"),
        {4: ["D01", "A-2002"], 16: ["A-2002", "D01", "isn't on file there"]},
    ),
    "open_opportunity_routed": (
        lambda p: _edit(
            p["inbound"] / "routed.csv",
            lambda rows: rows + [{**rows[0], "request_id": "D06", "account_id": "A-2002", "owner_id": "AE-5"}],
        ),
        {3: ["D06"], 16: ["D06", "has an open opportunity"]},
    ),
    # 2027-01-01: whoever already has the account gets an alert and a message (D06 Kestrel's AE-5, D03 Dunlin's CSM-1)
    "open_opportunity_alert_missing": (
        lambda p: _without(p["inbound"] / "alerts.csv", "account_id", "A-2002"),
        {9: ["D06", "no alert to its AE, AE-5"]},
    ),
    "open_opportunity_alert_to_another_ae": (
        lambda p: _change(p["inbound"] / "alerts.csv", "A-2002", owner_id="AE-6"),
        {1: ["A-2002", "AE-6", "its current Sales owner is AE-5"]},
    ),
    "open_opportunity_message_missing": (
        lambda p: _without(p["inbound"] / "mock_messages.csv", "request_id", "D06"),
        {10: ["D06", "no mock message"]},
    ),
    "open_opportunity_message_to_another_ae": (
        lambda p: _change(p["inbound"] / "mock_messages.csv", "D06", key="request_id", owner_id="AE-6"),
        {10: ["D06", "message for AE-6", "not AE-5"]},
    ),
    "open_opportunity_message_reads_as_an_assignment": (
        lambda p: _change(
            p["inbound"] / "mock_messages.csv",
            "D06",
            key="request_id",
            message=lambda m: m.replace("you have the open opportunity", "picked by round robin for the opportunity"),
        ),
        {16: ["D06", "doesn't say 'you have the open opportunity'"]},
    ),
    "open_opportunity_alert_without_the_close_date": (
        lambda p: _swap(p["inbound"] / "alerts.csv", "A-2002", "expected close 2027-01-29", "expected close soon"),
        {16: ["A-2002", "expected close 2027-01-29"]},
    ),
    "customer_alert_missing": (
        lambda p: _without(p["inbound"] / "alerts.csv", "account_id", "A-0003"),
        {9: ["D03", "no alert to its CSM, CSM-1"]},
    ),
    "customer_alert_to_the_ae": (
        lambda p: _change(p["inbound"] / "alerts.csv", "A-0003", owner_id="AE-5"),
        {1: ["A-0003", "AE-5", "its current CSM is CSM-1"]},
    ),
    "customer_message_missing": (
        lambda p: _without(p["inbound"] / "mock_messages.csv", "request_id", "D03"),
        {10: ["D03", "no mock message"]},
    ),
    "customer_message_to_the_ae": (
        lambda p: _change(p["inbound"] / "mock_messages.csv", "D03", key="request_id", owner_id="AE-5"),
        {10: ["D03", "message for AE-5", "not CSM-1"]},
    ),
    "customer_alert_without_the_words": (
        lambda p: _swap(p["inbound"] / "alerts.csv", "A-0003", "Enforced data policy", "a need"),
        {16: ["A-0003", "D03", "Enforced data policy"]},
    ),
    "customer_alert_on_an_account_with_no_deal": (
        lambda p: _change(p["inbound"] / "alerts.csv", "A-0004", alert_type="customer_request"),
        {1: ["A-0004", "0 current CSMs"], 9: ["D01"], 16: ["A-0004", "not an Enterprise customer"]},
    ),
    "owner_missing_row_with_an_owner": (
        lambda p: _edit(
            p["inbound"] / "inbound_review.csv",
            lambda rows: [
                *rows,
                {**rows[0], "request_id": "D06", "reason_code": "alert_owner_missing", "candidate_accounts": "A-2002"},
            ],
        ),
        {9: ["D06", "AE-5 is its one current AE"]},
    ),
    "enterprise_customer_routed_without_expansion": (  # D03 (Dunlin) moved from the CSM to an AE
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
        {16: ["D09", "expansion request sent to the CSM"]},
    ),
    # 2026-12-31: a Closed Won account's only alert is a stated-need one, labeled, for its expansion requests
    "expansion_request_not_alerted": (
        lambda p: _without(p["inbound"] / "alerts.csv", "account_id", "A-2004"),
        {16: ["D09", "an expansion request with no stated-need alert"]},
    ),
    "expansion_alert_not_labeled": (
        lambda p: _change(
            p["inbound"] / "alerts.csv", "A-2004", reason=lambda r: r.replace("expansion request", "stated need")
        ),
        {16: ["A-2004", "not labeled as expansion"]},
    ),
    "expansion_alert_without_the_text": (
        lambda p: _change(p["inbound"] / "alerts.csv", "A-2004", reason=lambda r: r.replace("300 more seats", "more")),
        {16: ["A-2004", "D09", "300 more seats"]},
    ),
    "customer_request_alerted_as_a_stated_need": (  # Dunlin's D03 is for the CSM
        lambda p: _edit(
            p["inbound"] / "alerts.csv",
            lambda rows: (
                rows + [{**rows[0], "account_id": "A-0003", "owner_id": "AE-5", "segment": "MM", "request_ids": "D03"}]
            ),
        ),
        {16: ["A-0003", "D03", "isn't an expansion request"]},
    ),
    "high_intent_alert_on_a_customer": (  # Maple's is held; its expansion alert doesn't excuse another
        lambda p: _edit(
            p["evaluate"] / "alerts.csv",
            lambda rows: rows + [{**rows[0], "account_id": "A-2004", "owner_id": "AE-9", "segment": "Enterprise"}],
        ),
        {16: ["A-2004", "meaningful_signal alert", "an Enterprise customer"]},
    ),
    "high_fit_alert_on_a_customer": (
        lambda p: _more_fit(p, account_id="A-2004", owner_id="AE-9", segment="Enterprise"),
        {16: ["A-2004", "a high-fit alert"]},
    ),
    # 2026-12-31: the closed lost pause (Aspen A-2018, 14 days; Bayberry A-2019, 60 of its owner's 90) and new companies
    "paused_account_alerted": (
        lambda p: _edit(
            p["evaluate"] / "alerts.csv", lambda rows: rows + [{**rows[0], "account_id": "A-2018", "owner_id": "AE-1"}]
        ),
        {17: ["A-2018", "closed lost recently", "2026-12-01, Budget"]},
    ),
    "pause_window_wrongly_in_review": (  # Bayberry's window is approved
        lambda p: _edit(
            p["evaluate"] / "review_queue.csv",
            lambda rows: rows + [{**rows[0], "subject": "A-2019", "reason_code": "pause_window_not_approved"}],
        ),
        {17: ["A-2019", "needs no review row"]},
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
    # high-fit alerts (2026-12-31): Fennimore (A-2027) and Ellesquay (A-2079) today; Greywether (A-2082) stays quiet
    "high_fit_beside_a_stated_need_alert": (  # Hazel has a stated-need alert this run (D05)
        lambda p: _more_fit(p, account_id="A-0007", owner_id="AE-6", segment="MM"),
        {13: ["A-0007", "stated-need alert"]},
    ),
    "high_fit_beside_a_high_intent_alert": (
        lambda p: _more_fit(p, account_id="A-2007", owner_id="AE-11", segment="Strategic"),
        {13: ["A-2007", "high-intent alert"], 7: ["A-2007", "nothing in today's sign-ups"]},
    ),
    "high_fit_on_an_enterprise_customer": (
        lambda p: _more_fit(p, account_id="A-2004", owner_id="AE-9", segment="Enterprise"),
        {16: ["A-2004", "a high-fit alert"]},
    ),
    "high_fit_on_a_paused_account": (
        lambda p: _more_fit(p, account_id="A-2019", owner_id="AE-3", segment="SMB"),
        {17: ["A-2019", "a high-fit alert"]},
    ),
    "high_fit_twice": (
        lambda p: _edit(p["high-fit"] / "high_fit_alerts.csv", lambda rows: rows + rows[:1]),
        {6: ["A-1001", "2 high-fit alerts"]},
    ),
    "high_fit_to_another_ae": (
        lambda p: _change(p["high-fit"] / "high_fit_alerts.csv", "A-2079", owner_id="AE-9"),
        {6: ["A-2079", "sent to AE-9", "AE-8"]},
    ),
    "high_fit_about_an_earlier_day": (
        lambda p: _change(p["high-fit"] / "high_fit_alerts.csv", "A-2079", signup_date="2026-12-12"),
        {6: ["A-2079", "2026-12-12, not today (2026-12-15)"]},
    ),
    "high_fit_with_another_trigger": (
        lambda p: _change(p["high-fit"] / "high_fit_alerts.csv", "A-2027", triggers="high_fit_contact"),
        {7: ["A-2027", "expected ['new_workspace']"]},
    ),
    "high_fit_naming_another_person": (
        lambda p: _change(p["high-fit"] / "high_fit_alerts.csv", "A-2079", people="someone@ellesquay.example, CIO"),
        {7: ["A-2079", "someone@ellesquay.example", "marco.silva@ellesquay.example"]},
    ),
    "high_fit_account_called_ordinary": (
        lambda p: _change(p["high-fit"] / "high_fit_alerts.csv", "A-2027", high_fit_account="no"),
        {7: ["A-2027", "high_fit_account"]},
    ),
    "upper_market_workspace_alerted": (  # Greywether: a new workspace, but Enterprise alerts on contacts only
        lambda p: _more_fit(p, account_id="A-2082", owner_id="AE-9", segment="Enterprise"),
        {7: ["A-2082", "nothing in today's sign-ups"], 20: ["A-2082"]},
    ),
    "small_org_alerted": (  # Cinder Studios: a Head of Operations today, but 18 employees
        lambda p: p.update(config=REPO_CONFIG),  # the outputs from the run with the rule off
        {20: ["A-1001", "a reason not to send one"]},
    ),
    "high_fit_missing": (
        lambda p: _without(p["high-fit"] / "high_fit_alerts.csv", "account_id", "A-2079"),
        {20: ["A-2079", "no alert and no reason"]},
    ),
    "high_fit_silenced_for_no_reason": (
        lambda p: (
            _without(p["high-fit"] / "high_fit_alerts.csv", "account_id", "A-2079"),
            _change(p["high-fit"] / "not_alerted.csv", "A-2082", account_id="A-2079"),
        ),
        {20: ["A-2079", "nothing in the data stops it"]},
    ),
    # the three signals added 2026-12-31: Cobbleton (A-2043), Castlereigh (A-2070) and Brantmoor (A-2078)
    "spread_person_missing": (
        lambda p: _swap(
            p["evaluate"] / "alerts.csv", "A-2043", "noah.finch@cobbleton.example in Art", "someone in Art"
        ),
        {19: ["A-2043", "adoption_spread evidence missing", "noah.finch@cobbleton.example"]},
    ),
    "move_from_another_company": (
        lambda p: _swap(p["evaluate"] / "alerts.csv", "A-2070", "from Cresswater Analytics", "from Acme"),
        {19: ["A-2070", "Cresswater Analytics", "Acme"]},
    ),
    "dip_with_other_words": (
        lambda p: _swap(p["evaluate"] / "alerts.csv", "A-2078", "to 47,316", "to 37,316"),
        {19: ["A-2078", "usage_dip evidence", "47316", "37316"]},
    ),
    "dip_alert_missing": (
        lambda p: _without(p["evaluate"] / "alerts.csv", "account_id", "A-2078"),
        {19: ["A-2078", "usage_dip in the data, but no alert or hold"]},
    ),
    # check 19 (2026-12-31): a missing or extra alert, signal, date or piece of evidence, and wrong holds
    "signal_alert_missing": (
        lambda p: _without(p["evaluate"] / "alerts.csv", "account_id", "A-2005"),
        {19: ["A-2005", "admin_clicks in the data, but no alert or hold"]},
    ),
    "signal_alert_for_a_near_miss": (  # Elstead: its second workspace has 2 active people, not 3
        lambda p: _edit(
            p["evaluate"] / "alerts.csv",
            lambda rows: rows + [{**rows[0], "account_id": "A-2058"}],
        ),
        {19: ["A-2058", "names workspaces, the data doesn't show it"]},
    ),
    "signal_left_out_of_the_alert": (  # Pine has both; its alert names only one
        lambda p: _change(p["evaluate"] / "alerts.csv", "A-2007", reason=lambda r: r[r.index("workspaces: ") :]),
        {19: ["A-2007", "doesn't name admin_clicks"]},
    ),
    "workspace_missing_from_the_evidence": (
        lambda p: _swap(p["evaluate"] / "alerts.csv", "A-0001", ", Sales (12 people)", ""),
        {19: ["A-0001", "workspaces evidence missing: Sales / 12"]},
    ),
    "extra_workspace_in_the_evidence": (
        lambda p: _swap(p["evaluate"] / "alerts.csv", "A-0001", "(12 people)", "(12 people), Legal (9 people)"),
        {19: ["A-0001", "the data doesn't show: Legal / 9"]},
    ),
    "wrong_people_count": (
        lambda p: _swap(p["evaluate"] / "alerts.csv", "A-2006", "Legal (22 people)", "Legal (220 people)"),
        {19: ["A-2006", "missing: Legal / 22", "doesn't show: Legal / 220"]},
    ),
    "click_missing_from_the_evidence": (  # the middle of three would keep first and last date; here the first goes
        lambda p: _swap(p["evaluate"] / "alerts.csv", "A-2005", "MDM on 2026-12-09, ", ""),
        {19: ["A-2005", "admin_clicks evidence missing", "MDM / 2026-12-09"]},
    ),
    "extra_click_in_the_evidence": (  # between the real first and last dates, so only the evidence check sees it
        lambda p: _swap(
            p["evaluate"] / "alerts.csv", "A-2005", "MDM on 2026-12-09, ", "MDM on 2026-12-09, SCIM on 2026-12-10, "
        ),
        {19: ["A-2005", "the data doesn't show", "SCIM / 2026-12-10"]},
    ),
    "another_admin_in_the_evidence": (
        lambda p: _swap(p["evaluate"] / "alerts.csv", "A-2005", "admin user0930@", "admin someone@"),
        {19: ["A-2005", "someone@nettle.example"]},
    ),
    "signals_file_evidence_changed": (
        lambda p: _swap(
            p["evaluate"] / "signals.csv", "A-2003", "Dispatch (18 people)", "Dispatch (81 people)", "evidence"
        ),
        {19: ["A-2003", "signals.csv's evidence for workspaces"]},
    ),
    "signals_row_twice": (
        lambda p: _edit(p["evaluate"] / "signals.csv", lambda rows: rows + rows[:1]),
        {19: ["A-0001", "in signals.csv twice"]},
    ),
    "hold_missing": (
        lambda p: _without(p["evaluate"] / "review_queue.csv", "subject", "A-2002"),
        {19: ["A-2002", "workspaces in the data, but no alert or hold"]},
    ),
    "held_alert_also_sent": (  # Kestrel: an open opportunity
        lambda p: _edit(
            p["evaluate"] / "alerts.csv",
            lambda rows: rows + [{**rows[0], "account_id": "A-2002", "owner_id": "AE-5", "segment": "MM"}],
        ),
        {16: ["A-2002"], 19: ["A-2002", "both sent and held", "must be held (open opportunity)"]},
    ),
    "held_for_no_reason": (  # Acme: nothing holds it
        lambda p: (
            _without(p["evaluate"] / "alerts.csv", "account_id", "A-0001"),
            _change(p["evaluate"] / "review_queue.csv", "A-2002", key="subject", subject="A-0001"),
        ),
        {19: ["A-0001", "nothing in the data holds it"]},
    ),
    "held_with_the_wrong_reason": (
        lambda p: _swap(
            p["evaluate"] / "review_queue.csv", "A-2018", "2026-12-01, Budget", "2026-11-01, Timing", "detail"
        ),
        {19: ["A-2018", "the hold doesn't say 'closed lost recently: 2026-12-01, Budget'"]},
    ),
    "hold_evidence_missing": (
        lambda p: _swap(p["evaluate"] / "review_queue.csv", "A-2004", ", Treasury (60 people)", "", "detail"),
        {19: ["A-2004", "evidence missing: Treasury / 60"]},
    ),
    "hold_evidence_extra": (
        lambda p: _swap(
            p["evaluate"] / "review_queue.csv",
            "A-2018",
            "workspace: ",
            "workspace: x@aspen.example in Billing on 2026-12-09, ",
            "detail",
        ),
        {19: ["A-2018", "the data doesn't show", "x@aspen.example"]},
    ),
}

# the adoption alert's cases, on a run with that alert on (it is off by default since 2026-12-31)
ADOPTION_BREAKS = {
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
    "expected_adoption_alert_removed": (
        lambda p: _edit(p["evaluate"] / "alerts.csv", lambda rows: []),
        {9: ["A-0001", "82 daily users", "threshold 80"]},
    ),
}


def _assert_fails(paths, capsys, expected) -> None:
    code, out = _check(paths, capsys)
    assert code == 1, out
    fails = _fails(out)
    assert set(expected) <= set(fails), out
    for number, words in expected.items():
        for word in words:
            assert word in fails[number], (number, word, out)
    assert "check(s) failed" in out


@pytest.mark.parametrize("name", sorted(BREAKS))
def test_each_check_fails_on_a_broken_copy(broken, capsys, name):
    change, expected = BREAKS[name]
    change(broken)
    _assert_fails(broken, capsys, expected)


@pytest.mark.parametrize("role", ["sales", "cs"])
def test_no_single_owner_to_alert_passes_only_with_a_revops_row(tmp_path, demo_data, capsys, role):
    """Kestrel with two current AEs, or Dunlin with no current CSM: nobody is alerted, and RevOps has a row."""
    data = Path(shutil.copytree(demo_data, tmp_path / "data"))
    aid, rid = ("A-2002", "D06") if role == "sales" else ("A-0003", "D03")
    _edit(
        data / "owner_assignments.csv",
        lambda old: (
            [*old, {**_first(old, account_id=aid, role="sales"), "owner_id": "AE-6"}]
            if role == "sales"
            else [r for r in old if (r["account_id"], r["role"]) != (aid, "cs")]
        ),
    )
    paths = _run_all(tmp_path, data, DEMO_REQUESTS, config=SMALL_ORGS_OFF, enrichment=DEMO_ENRICHMENT)
    review = {r["request_id"]: r["reason_code"] for r in _read(paths["inbound"] / "inbound_review.csv")}
    assert review[rid] == "alert_owner_missing"
    assert aid not in {a["account_id"] for a in _read(paths["inbound"] / "alerts.csv")}
    code, out = _check(paths, capsys)
    assert code == 0, out
    _edit(paths["inbound"] / "inbound_review.csv", lambda old: [r for r in old if r["request_id"] != rid])
    _assert_fails(paths, capsys, {9: [rid, aid, "no alert_owner_missing row"]})


def test_a_pause_window_without_approval_must_be_in_review(tmp_path, run, capsys):
    """The approval is taken away after the run: no review row, and nothing in the data holds Bayberry's alert."""
    paths = dict(run, data=Path(shutil.copytree(run["data"], tmp_path / "data")))  # the other tests share the data
    _edit(
        paths["data"] / "mock_salesforce_accounts.csv",
        lambda rows: [{**r, "closed_lost_pause_approved": ""} for r in rows],
    )
    _assert_fails(paths, capsys, {17: ["A-2019", "has no review row"], 19: ["A-2019"]})


@pytest.fixture(scope="module")
def adoption_run(tmp_path_factory, demo_data):
    """The same run with the adoption alert turned on in the config."""
    root = tmp_path_factory.mktemp("adoption")
    config = root / "config.yaml"  # small orgs off too, as in ``run``
    config.write_text(yaml.safe_dump({**RAW_ON, "v2": {**RAW_ON["v2"], "small_orgs": None}}, sort_keys=False))
    return _run_all(root, demo_data, DEMO_REQUESTS, config=config, enrichment=DEMO_ENRICHMENT)


@pytest.mark.parametrize("name", [None, *sorted(ADOPTION_BREAKS)])
def test_the_adoption_checks_still_work_with_the_alert_on(tmp_path, adoption_run, capsys, name):
    paths = dict(adoption_run)
    for key in ("evaluate", "high-fit"):
        paths[key] = Path(shutil.copytree(adoption_run[key], tmp_path / key))
    if name is None:
        code, out = _check(paths, capsys)
        assert code == 0, out
        return
    change, expected = ADOPTION_BREAKS[name]
    change(paths)
    _assert_fails(paths, capsys, expected)


def test_an_adoption_alert_fails_while_the_config_has_it_off(run, adoption_run, capsys):
    code, out = _check(dict(run, evaluate=adoption_run["evaluate"]), capsys)
    assert code == 1 and "adoption_alert is off in the config" in _fails(out)[5], out


def test_check_19_catches_an_evaluator_run_without_the_requests(tmp_path, run, capsys):
    """How check 19 first failed here (2026-12-31): evaluate-v2 ran without --requests, so admin_clicks didn't run,
    while the checks had the requests. That is a real gap in the alerts, and the check has to say so."""
    out_dir = tmp_path / "evaluate"
    args = ["evaluate-v2", "--data", str(run["data"]), "--out", str(out_dir), "--config", str(REPO_CONFIG)]
    assert main(args) == 0
    code, out = _check(dict(run, evaluate=out_dir), capsys)
    assert code == 1 and "A-2005: admin_clicks in the data, but no alert or hold" in _fails(out)[19], out
    assert "A-2007: the alert or hold doesn't name admin_clicks" in _fails(out)[19]


def test_the_checks_import_no_rule_code():
    source = (ROOT / "src" / "pql_scorer" / "v2" / "checks.py").read_text()
    assert "import pql_scorer" not in source and "from pql_scorer" not in source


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
        (lambda p: (p["high-fit"] / "high_fit_alerts.csv").write_text(""), ["high_fit_alerts.csv", "no header"]),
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
    del raw["v2"]["segments"][0]["high_fit"]
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(raw))
    code, out = _check(dict(run, config=config), capsys)
    assert code == 1 and "high_fit" in out, out


def test_a_missing_high_fit_key_fails_closed(tmp_path, run, capsys):
    raw = yaml.safe_load(REPO_CONFIG.read_text())
    del raw["v2"]["segments"][1]["high_fit"]["account_share"]
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(raw))
    code, out = _check(dict(run, config=config), capsys)
    assert code == 1 and "account_share" in out, out


def _drop_column(path: Path, column: str) -> None:
    rows = _read(path)
    with path.open(newline="") as f:
        columns = [c for c in next(csv.reader(f)) if c != column]
    _write(path, [{k: v for k, v in r.items() if k != column} for r in rows], columns)


# --- the demo script -----------------------------------------------------------------------------------------


ALL_20 = str(DEMO_REQUESTS.parent)  # DEMO_REQUESTS=...: the demo itself uses demo/v2_requests_11 (test_v2_demo.py)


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


def test_the_short_demo_fits_120_columns_and_pauses_ten_times(tmp_path):
    """DEMO_SHORT=1 (2026-12-30): for a two-minute recording."""
    out, run = _demo(tmp_path, short=True, DEMO_REQUESTS=ALL_20)
    lines = out.splitlines()
    assert max(len(line) for line in lines) <= 120, max(lines, key=len)
    # steps 1-5, then in step 2 small orgs, the requests, the lookup table, two messages, the rest
    assert _pauses(tmp_path) == ["7"] * 10
    assert "Mock message (email + Slack, not sent)" not in out  # no message column
    for rid in ("D01",):  # closed lost before; none of the 20 is a new company of 100 or more
        assert f"Talk to Sales request {rid} from" in out
    assert not any(f"request {rid} from" in out for rid in ("D02", "D08", "D09"))  # D09 (Maple): not featured
    for text in (
        "What came with each request:",
        "Looked up (synthetic",
        "Already have an owner",
        "Held, not sent",
    ):
        assert text in out, text
    saved = {m["request_id"]: m["message"] for m in _read(run / "inbound" / "mock_messages.csv")}
    assert "Expansion: Talk to Sales request D09" in saved["D09"]  # still routed and saved
    assert "    Last closed lost  2026-08-14, Budget" in out
    assert re.search(r"500-2499 \(differs: .*\n +400 employees in", out)  # D02 Acme: the form's size and our 400
    assert "linkedin.example" not in out.split("Mock messages")[0]  # links only in the messages and the CSV
    assert (
        "The full message for every request sent to an AE or a CSM, with the form answers, is in mock_messages.csv."
        in out
    )
    assert "Signed up today, but no alert:" in out
    for word in ("warm outbound", "batch list", "growth list", "left off"):
        assert word not in out.casefold(), word  # gone since the high-fit alerts (2026-12-31)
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
        "2. Clear inbound signals: stated needs on Talk to Sales",  # the deck's three buckets (2026-12-31)
        "3. High-intent signals: existing workspaces and users (placeholders)",
        "4. High-fit signals: new users and workspaces today",
        "5. Quality checks",
    ]
    assert [out.index(h) for h in headings] == sorted(out.index(h) for h in headings)
    assert "Re-segmentation" not in out and "Internal:" not in out  # shown only with DEMO_INTERNAL=1
    assert "Segments are set in config.yaml" not in out  # removed 2026-12-30
    assert "100 accounts, 11 AEs, 4 segments" in out  # 34 until A-2020 to A-2085 (2026-12-31)
    for text in (
        # requester fields shown directly; since 2026-12-31 the department is the contact record's when it has one
        "Maria Lopez, IT Director, IT",
        "What came with each request:",
        "The form and its workflow are in the deck, not built here.",
        "Lookups: synthetic, from a local file. No real lookup runs.",
        "20 requests: 8 to an AE; 1 to the CSM; 2 from small orgs, to no rep; ",
        "Looked up (synthetic",
        "Already have an owner",
        "Held, not sent",
        "Mock messages (email + Slack, not sent)",
        "Sent to Support (not Sales):",
        "Sent to RevOps for review:",
        # the deck's story (2026-12-31): what alerts, one alert as its AE reads it, what is held, and the batch list
        "synthetic data as of 2026-12-15, local files only, nothing is sent",
        "made-up fixtures, not market data",
        "that Wispr logs admin clicks this way is an assumption",
        "Only admin_clicks looks at requests",
        "a request on the same day counts as since",
        "The other signals are independent of requests.",
        "To         AE-11, the account's current Sales owner (mock: a local file, not sent)",
        "Next step  suggested: ",
        "Limit: no history is kept between runs, so the same click alerts again",
        "There is no list to work through.",
        "This run plays one day, 2026-12-15, as today",
        "the top 20% of each segment's own accounts by employee count",
        "Greywether Telecom",
    ):
        assert text in out, text
    assert "haven't asked for Sales" not in out  # only the click signal looks at requests
    assert "Sent to a person for review" not in out and "Days compared" not in out
    assert out.count(f"All {CHECK_COUNT} checks passed.") == 1
    checks_txt = (run / "checks.txt").read_text()  # the re-segmented checks still ran, quietly
    assert (
        f"All {CHECK_COUNT} checks passed." in checks_txt and "All 7 checks passed." in checks_txt
    )  # 7 since check 6 needs --high-fit (2026-12-31)
    assert (run / "reseg" / "config.yaml").exists()
    assert "account_id,account_name,alert" not in out and "account_id,account_name" not in out  # tables, not raw CSV


def test_the_internal_demo_also_shows_the_resegmentation(tmp_path):
    out, _ = _demo(tmp_path, internal=True)
    assert "Internal: re-segmentation" in out and "owner_segment_mismatch" in out
    assert out.count("All 7 checks passed.") == 1  # 7 since check 6 needs --high-fit (2026-12-31)
