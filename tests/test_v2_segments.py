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
from adoption_on import ADOPTION_CONFIG, RAW_ON, REPO_CONFIG

from pql_scorer.cli import main

RAW = RAW_ON  # the adoption tests; the high-intent ones below use the repo config as it is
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
    config = ADOPTION_CONFIG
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
    assert routed == {"R1": "AE-1", "R6": "AE-8"}
    # R2 and R5 are from Birch (60 employees): not to its AE since the small-org rule (2026-12-31).
    small = {r["request_id"]: (r["account_id"], r["handled_by"]) for r in _read(in_out, "self_serve.csv")}
    assert small == {"R2": ("A-0002", "self-serve"), "R5": ("A-0002", "self-serve")}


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
    # Dunlin (AE-5, MM), Hazel (AE-6, MM) and Elm (AE-8, Enterprise) are MM-Ent now, which no AE covers.
    assert {"A-0003", "A-0004", "A-0007"} <= expected and "A-0001" not in expected
    assert _mismatch_rows(ev_out) == expected
    in_alerts = _read(in_out, "alerts.csv")
    assert [(a["account_id"], a["owner_id"], a["segment"]) for a in in_alerts] == [("A-0004", "AE-8", "MM-Ent")]
    assert _inbound_mismatch(in_out) == {"A-0004": "R6"}  # Dunlin and Hazel had no routed request


# --- e: the meaningful signals (2026-12-31), on the demo data with the repo config: one segment, one rule ------------

TEN = REPO_CONFIG.parent / "demo" / "v2_requests_10" / "requests.csv"
SIGNAL_ALERTS = {
    ("A-0001", "AE-1", "SMB"),  # Acme: 2 workspaces
    ("A-2001", "AE-2", "SMB"),  # Juniper: admin clicks
    ("A-2003", "AE-7", "MM"),  # Larch: 3 workspaces
    ("A-2005", "AE-9", "Enterprise"),  # Nettle: admin clicks
    ("A-2006", "AE-11", "Strategic"),  # Oak: 4 workspaces
    ("A-2007", "AE-11", "Strategic"),  # Pine: both
    ("A-2043", "AE-3", "SMB"),  # adoption_spread, champion_move and usage_dip (2026-12-31)
    ("A-2070", "AE-5", "MM"),
    ("A-2078", "AE-9", "Enterprise"),
}


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    folder = tmp_path_factory.mktemp("segments-demo") / "data"
    assert main(["generate-v2-data", "--demo", "--out", str(folder), "--config", str(REPO_CONFIG)]) == 0
    return folder


def _signals(tmp_path: Path, demo: Path, change=None) -> Path:
    raw = yaml.safe_load(REPO_CONFIG.read_text())
    if change:
        change(raw["v2"])
    tmp_path.mkdir(parents=True, exist_ok=True)
    config, out = tmp_path / "config.yaml", tmp_path / "evaluate"
    config.write_text(yaml.safe_dump(raw, sort_keys=False))
    args = ["evaluate-v2", "--data", str(demo), "--requests", str(TEN), "--config", str(config), "--out", str(out)]
    assert main(args) == 0
    return out


def _alerts(out: Path) -> set[tuple[str, str, str]]:
    rows = _read(out, "alerts.csv")
    assert {r["alert"] for r in rows} <= {"meaningful_signal"}
    return {(r["account_id"], r["owner_id"], r["segment"]) for r in rows}


def test_raising_smbs_workspace_minimum_stops_acme_and_changes_no_other_segment(tmp_path, demo):
    base = _signals(tmp_path / "base", demo)
    assert _alerts(base) == SIGNAL_ALERTS

    def three(v2):
        _seg(v2, "SMB")["meaningful_signal"]["workspaces"]["min_workspaces"] = 3

    changed = _signals(tmp_path / "three", demo, three)
    assert _alerts(changed) == SIGNAL_ALERTS - {("A-0001", "AE-1", "SMB")}
    for name in ("alerts.csv", "signals.csv"):  # every other row is the same, word for word
        assert [r for r in _read(base, name) if r["account_id"] != "A-0001"] == _read(changed, name), name
    assert _read(base, "review_queue.csv") == _read(changed, "review_queue.csv")


def test_a_moved_band_applies_the_new_segments_signal_rules(tmp_path, demo):
    def move(v2):
        _seg(v2, "SMB")["max"], _seg(v2, "MM")["min"] = 249, 250
        _seg(v2, "MM")["meaningful_signal"]["workspaces"]["min_workspaces"] = 3

    alerts = _alerts(_signals(tmp_path, demo, move))
    assert ("A-2001", "AE-2", "MM") in alerts  # Juniper (300) is MM now, and an admin click still counts
    assert "A-0001" not in {a for a, _, _ in alerts}  # Acme (400) is MM now, and MM asks for 3 workspaces
    assert ("A-2003", "AE-7", "MM") in alerts  # Larch has 3


def test_a_fifth_segment_and_a_merge_work_for_the_signals(tmp_path, demo):
    def fifth(v2):
        large = copy.deepcopy(_seg(v2, "Enterprise"))
        large.update(label="Large", min=3000)
        large["meaningful_signal"]["admin_clicks"]["features"] = ["SCIM"]  # Nettle's admin clicked two others
        _seg(v2, "Enterprise")["max"] = 2999
        v2["segments"].insert(3, large)

    enterprise = {("A-2005", "AE-9", "Enterprise"), ("A-2078", "AE-9", "Enterprise")}
    large = {("A-2078", "AE-9", "Large")}  # Brantmoor's usage dip: the same rules under the new label
    assert _alerts(_signals(tmp_path / "fifth", demo, fifth)) == (SIGNAL_ALERTS - enterprise) | large

    def merge(v2):
        _seg(v2, "MM").update(label="MM-Ent", max=9999)
        v2["segments"] = [g for g in v2["segments"] if g["label"] != "Enterprise"]

    merged = {(a, o, "MM-Ent" if seg in ("MM", "Enterprise") else seg) for a, o, seg in SIGNAL_ALERTS}
    assert _alerts(_signals(tmp_path / "merge", demo, merge)) == merged
