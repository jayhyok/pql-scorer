"""v2 segments (2026-12-29): every alert rule belongs to a segment, so a rule or the segments themselves
change with a different config file only, on the same data.

One synthetic dataset is generated with the repo config. Each test writes a changed copy of config.yaml
to its own folder and runs the real CLI commands (evaluate-v2 and route-inbound-v2) on that same data.
Expected values are written out here; the segment of each account is worked out from TEST bands below.
"""

from __future__ import annotations

import copy
import csv
from pathlib import Path

import pytest
import yaml

from pql_scorer.cli import main

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
RAW = yaml.safe_load(REPO_CONFIG.read_text())
# The six synthetic requests from the CI smoke step: R1 Acme, R2 Birch, R6 Elm asking for SCIM; the rest review.
REQUESTS = [
    ["request_id", "received_date", "email", "company_name", "stated_need"],
    ["R1", "2026-12-14", "USER0001@acme.example", "", ""],
    ["R2", "2026-12-14", "user0021@birch.example", "", ""],
    ["R3", "2026-12-14", "user0030@northwind.example", "", ""],
    ["R4", "2026-12-14", "synthetic.user.0001@gmail.com", "", ""],
    ["R5", "2026-12-14", "new.person@birch.example", "", ""],
    ["R6", "2026-12-14", "user0028@elm.example", "", "SCIM"],
]
WINDOW = "each active on 10+ distinct dates in the 14 days 2026-12-02 to 2026-12-15"


def _read(folder: Path, name: str) -> list[dict]:
    with (folder / name).open(newline="") as f:
        return list(csv.DictReader(f))


def _seg(v2: dict, label: str) -> dict:
    return next(g for g in v2["segments"] if g["label"] == label)


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    root = tmp_path_factory.mktemp("segments")
    assert main(["generate-v2-data", "--out", str(root / "data"), "--config", str(REPO_CONFIG)]) == 0
    req = root / "requests"
    req.mkdir()
    with (req / "requests.csv").open("w", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(REQUESTS)
    return root / "data", req / "requests.csv"


def _run(tmp_path: Path, data, change=None) -> tuple[Path, Path]:
    """Both commands on the shared data with the repo config, or a copy changed by ``change(v2_block)``."""
    data_dir, requests = data
    config = REPO_CONFIG
    if change is not None:
        raw = copy.deepcopy(RAW)
        change(raw["v2"])
        (tmp_path / "cfg").mkdir(parents=True)
        config = tmp_path / "cfg" / "config.yaml"
        config.write_text(yaml.safe_dump(raw, sort_keys=False))
    ev_out, in_out = tmp_path / "evaluate", tmp_path / "inbound"
    assert main(["evaluate-v2", "--data", str(data_dir), "--out", str(ev_out), "--config", str(config)]) == 0
    args = ["route-inbound-v2", "--data", str(data_dir), "--requests", str(requests), "--as-of", "2026-12-15"]
    assert main([*args, "--out", str(in_out), "--config", str(config)]) == 0
    return ev_out, in_out


def _segment_of(employees: str, bands) -> str:
    """Worked out here from (label, min, max) bands written in the test, not by the engine's lookup."""
    text = employees.strip()
    if not text:
        return "SMB"  # the default segment in every config below
    if not (text.isascii() and text.isdigit()) or int(text) < 1:
        return ""
    return next(label for label, low, high in bands if low <= int(text) <= (high or 10**12))


def _expected_mismatches(data, bands) -> set[str]:
    """Accounts whose one current AE covers a different segment than the account's, under ``bands``."""
    data_dir, _ = data
    owner_segment = {o["owner_id"]: o["segment"] for o in _read(data_dir, "owners.csv")}
    current = {a["account_id"]: a["owner_id"] for a in _read(data_dir, "owner_assignments.csv") if a["role"] == "sales"}
    current["A-0002"] = "AE-2"  # Birch's AE-3 ended before as-of; AE-2 is current (both SMB)
    out = set()
    for a in _read(data_dir, "accounts.csv"):
        segment = _segment_of(a["employee_count"], bands)
        if segment and owner_segment[current[a["account_id"]]] != segment:
            out.add(a["account_id"])
    return out


def _mismatch_rows(ev_out: Path) -> set[str]:
    return {r["subject"] for r in _read(ev_out, "review_queue.csv") if r["reason_code"] == "owner_segment_mismatch"}


def _inbound_mismatch(in_out: Path) -> dict[str, str]:
    rows = _read(in_out, "inbound_review.csv")
    return {r["candidate_accounts"]: r["request_id"] for r in rows if r["reason_code"] == "owner_segment_mismatch"}


# The repo config's cutoffs since 2026-12-29 (the Talk to Sales form's sizes; still an assumption).
DEFAULT_BANDS = (("SMB", 1, 499), ("MM", 500, 2499), ("Enterprise", 2500, 9999), ("Strategic", 10000, None))


# --- the default config: the same two alerts (Acme's now in SMB), and no owner mismatch since the new AE split ---


def test_default_config_gives_the_same_alerts_as_before(tmp_path, data):
    ev_out, in_out = _run(tmp_path, data)
    assert _read(ev_out, "alerts.csv") == [
        {
            "account_id": "A-0001",
            "account_name": "Acme",
            "alert": "adoption",
            "owner_id": "AE-1",
            "segment": "SMB",
            "reason": f"80 distinct contacts {WINDOW}: 20.0% of 400 employees, at or above the SMB threshold of 20%",
            "as_of": "2026-12-15",
        }
    ]
    assert _read(in_out, "alerts.csv") == [
        {
            "alert_type": "stated_need",
            "account_id": "A-0004",
            "owner_id": "AE-8",  # was AE-1 before the AE split; the alert itself is unchanged
            "segment": "Enterprise",
            "stated_needs": "SCIM (2026-12-14)",
            "received_date": "2026-12-14",
            "request_ids": "R6",
            "reason": "stated need from known contacts on A-0004 (Enterprise): SCIM (2026-12-14; R6)",
            "new_company_domain": "",  # a column since 2026-12-31; blank for an account's alert
        }
    ]
    assert _mismatch_rows(ev_out) == set() == _expected_mismatches(data, DEFAULT_BANDS)
    assert _inbound_mismatch(in_out) == {}
    review = sorted((r["subject"], r["reason_code"]) for r in _read(ev_out, "review_queue.csv"))
    assert review == [
        ("A-0006", "size_invalid"),
        ("C-0030", "unassociated_contact"),
        ("C-0031", "unassociated_contact"),
        ("C-0032", "unassociated_contact"),
        ("C-0033", "unassociated_contact"),
    ]
    routed = {r["request_id"]: r["owner_id"] for r in _read(in_out, "routed.csv")}
    # R5 (new.person@birch.example) routes to Birch's AE as a domain match since 2026-12-30 (route_unique_domain).
    assert routed == {"R1": "AE-1", "R2": "AE-2", "R5": "AE-2", "R6": "AE-8"}


# --- a: a stricter adoption rule for one segment changes only that segment -----------------------------


def test_a_stricter_rule_for_one_segment_changes_only_that_segment(tmp_path, data):
    base_ev, base_in = _run(tmp_path / "base", data)
    ev_out, in_out = _run(tmp_path / "strict", data, lambda v2: _seg(v2, "SMB")["adoption"].update(share=0.3))
    assert _read(ev_out, "alerts.csv") == []  # Acme's 80 daily users are now under 30% of 400 (120)
    base = {m["account_id"]: m for m in _read(base_ev, "account_metrics.csv")}
    for m in _read(ev_out, "account_metrics.csv"):
        before = base[m["account_id"]]
        if m["size_tier"] == "SMB" and m["size_status"] == "ok":
            changed = {k for k in m if m[k] != before[k]}
            assert changed <= {"adoption_threshold", "adoption"}, m["account_id"]
            assert int(m["adoption_threshold"]) >= int(before["adoption_threshold"])
        else:
            assert m == before, m["account_id"]  # every other segment, and the no-segment account, as before
    acme = next(m for m in _read(ev_out, "account_metrics.csv") if m["account_id"] == "A-0001")
    assert (acme["adoption_threshold"], acme["adoption"]) == ("120", "no")
    assert _read(ev_out, "review_queue.csv") == _read(base_ev, "review_queue.csv")
    assert _read(in_out, "alerts.csv") == _read(base_in, "alerts.csv")  # Elm (Enterprise) is untouched


# --- b: moving a size band moves accounts and applies the new segment's rules ---------------------------


def _move_band(v2):  # the demo's step 5 cutoffs: SMB 1-249, MM 250-2,499
    _seg(v2, "SMB")["max"] = 249
    _seg(v2, "MM")["min"] = 250
    _seg(v2, "MM")["adoption"]["share"] = 0.1  # different from SMB's 20%, so the new rules show


def test_moving_a_band_moves_accounts_and_applies_the_new_rules(tmp_path, data):
    ev_out, in_out = _run(tmp_path, data, _move_band)
    alerts = _read(ev_out, "alerts.csv")
    assert [(a["account_id"], a["owner_id"], a["segment"]) for a in alerts] == [("A-0001", "AE-1", "MM")]
    assert alerts[0]["reason"] == f"80 distinct contacts {WINDOW}: 50 or more, the MM floor (400 employees)"
    acme = next(m for m in _read(ev_out, "account_metrics.csv") if m["account_id"] == "A-0001")
    assert (acme["size_tier"], acme["adoption_rule"], acme["adoption_threshold"]) == ("MM", "floor", "50")
    bands = (("SMB", 1, 249), ("MM", 250, 2499), ("Enterprise", 2500, 9999), ("Strategic", 10000, None))
    expected = _expected_mismatches(data, bands)
    assert expected == {"A-0001"} == _mismatch_rows(ev_out)  # AE-1 covers SMB; Acme is now MM
    assert _inbound_mismatch(in_out) == {"A-0001": "R1"}  # R1 still routes to AE-1
    assert {r["request_id"]: r["owner_id"] for r in _read(in_out, "routed.csv")}["R1"] == "AE-1"


# --- c: a fifth segment works ---------------------------------------------------------------------------


def _fifth(v2):
    large = copy.deepcopy(_seg(v2, "Enterprise"))
    large.update(label="Large", min=3000)  # a made-up label for this test only
    large["adoption"]["share"] = 0.1
    large["stated_need_alerts"] = [n for n in large["stated_need_alerts"] if n != "SCIM"]
    _seg(v2, "Enterprise")["max"] = 2999
    v2["segments"].insert(3, large)


def test_a_fifth_segment_works(tmp_path, data):
    ev_out, in_out = _run(tmp_path, data, _fifth)
    metrics = {m["account_id"]: m for m in _read(ev_out, "account_metrics.csv")}
    assert (metrics["A-0004"]["size_tier"], metrics["A-0004"]["adoption_threshold"]) == ("Large", "300")  # 10% of 3,000
    assert [a["account_id"] for a in _read(ev_out, "alerts.csv")] == ["A-0001"]
    bands = (
        ("SMB", 1, 499),
        ("MM", 500, 2499),
        ("Enterprise", 2500, 2999),
        ("Large", 3000, 9999),
        ("Strategic", 10000, None),
    )
    expected = _expected_mismatches(data, bands)
    assert "A-0004" in expected and _mismatch_rows(ev_out) == expected  # AE-8 covers Enterprise; Elm is Large
    # Large doesn't alert on SCIM: R6 still routes to AE-8, with no alert, and the reason says why.
    assert _read(in_out, "alerts.csv") == []
    r6 = next(r for r in _read(in_out, "routed.csv") if r["request_id"] == "R6")
    assert r6["owner_id"] == "AE-8" and r6["reason"].endswith("; stated need SCIM is not an alert need for Large")
    assert _inbound_mismatch(in_out) == {"A-0004": "R6"}


# --- d: merging two segments works ----------------------------------------------------------------------


def _merge(v2):
    _seg(v2, "MM").update(label="MM-Ent", max=9999)  # 500-9,999; a made-up label for this test only
    v2["segments"] = [g for g in v2["segments"] if g["label"] != "Enterprise"]


def test_merging_two_segments_works(tmp_path, data):
    ev_out, in_out = _run(tmp_path, data, _merge)
    alerts = _read(ev_out, "alerts.csv")
    assert [(a["account_id"], a["owner_id"], a["segment"]) for a in alerts] == [("A-0001", "AE-1", "SMB")]  # as before
    bands = (("SMB", 1, 499), ("MM-Ent", 500, 9999), ("Strategic", 10000, None))
    expected = _expected_mismatches(data, bands)
    # Dunlin (AE-4, MM), Hazel (AE-5, MM) and Elm (AE-8, Enterprise) are MM-Ent now, which no AE covers.
    assert {"A-0003", "A-0004", "A-0007"} <= expected and "A-0001" not in expected
    assert _mismatch_rows(ev_out) == expected
    in_alerts = _read(in_out, "alerts.csv")
    assert [(a["account_id"], a["owner_id"], a["segment"]) for a in in_alerts] == [("A-0004", "AE-8", "MM-Ent")]
    assert _inbound_mismatch(in_out) == {"A-0004": "R6"}  # Dunlin and Hazel had no routed request
