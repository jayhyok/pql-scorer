"""v2 inbound matcher (Day 5): actual CLI CSV outputs on hand-built synthetic data.

Expected values are written out here, not recomputed with the matcher's own logic.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import random
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml
from adoption_on import ADOPTION_CONFIG

from pql_scorer.cli import main
from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2 import generate as gen
from pql_scorer.v2 import inbound
from pql_scorer.v2.settings import load_v2_settings

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
AS_OF = date(2026, 12, 15)
HEADER = ["request_id", "received_date", "email", "company_name", "stated_need"]
OLD_HEADER = HEADER[:4]


def _day(offset: int) -> str:
    return (AS_OF - timedelta(days=offset)).isoformat()


def _snapshot(folder: Path) -> dict[str, str]:
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.rglob("*"))}


def _read(folder: Path, name: str) -> list[dict]:
    with (folder / name).open(newline="") as f:
        return list(csv.DictReader(f))


# The repo config's bands, written out here (not looked up) so the helper can give owners a segment.
TEST_BANDS = (("SMB", 1, 499), ("MM", 500, 2499), ("Enterprise", 2500, 9999), ("Strategic", 10000, 10**9))


def _test_segment(employees: str) -> str:
    text = employees.strip()
    if not text:
        return "SMB"  # the default segment for a missing count
    if not (text.isascii() and text.isdigit()) or int(text) < 1:
        return "MM"  # an invalid count has no segment; any label will do, it is never compared
    return next(label for label, low, high in TEST_BANDS if low <= int(text) <= high)


class Data:
    """A minimal v2 data folder. Every account gets a primary domain <id>.example and 400 employees (SMB).

    A Sales owner's segment is, unless a test sets it with ``owner_segment``, the segment of the first
    account it is assigned to, so ordinary cases have no owner_segment_mismatch."""

    def __init__(self):
        self.rows = {name: [] for name in ev.INPUT_FILES}
        self.rows["owners.csv"] = [[oid, role, None if role == "sales" else ""] for oid, role, _ in gen.OWNERS]

    def owner_segment(self, owner, segment):
        next(r for r in self.rows["owners.csv"] if r[0] == owner)[2] = segment
        return self

    def account(self, aid, owner="AE-1", start=300, end=None, domains=(), signed=""):
        self.rows["accounts.csv"].append([aid, f"Account {aid}", "400"])
        for i, d in enumerate((f"{aid.lower()}.example", *domains)):
            self.rows["account_domains.csv"].append([aid, d, "primary" if i == 0 else "alias"])
        self.rows["mock_salesforce_accounts.csv"].append([aid, "", "", "", signed])
        if owner:
            self.assign(aid, owner, start, end)
        return self

    def assign(self, aid, owner, start, end=None, role="sales"):
        self.rows["owner_assignments.csv"].append([aid, owner, role, _day(start), "" if end is None else _day(end), ""])
        return self

    def contact(self, cid, aid, email, used=1):
        """``used``: days before AS_OF of the contact's one usage row (1 = 2026-12-14)."""
        self.rows["contacts.csv"].append([cid, aid, email, "engineering", "", _day(400)])
        self.rows["usage.csv"].append([cid, _day(used), 100])
        return self

    def write(self, folder: Path) -> Path:
        employees = {r[0]: r[2] for r in self.rows["accounts.csv"]}
        for row in self.rows["owners.csv"]:
            if row[2] is None:
                first = next((a[0] for a in self.rows["owner_assignments.csv"] if a[1] == row[0]), None)
                row[2] = _test_segment(employees.get(first, "400"))
        folder.mkdir(parents=True)
        for name, columns in ev.INPUT_FILES.items():
            if name == "contacts.csv":  # these rows have no department: the older header, which still loads
                columns = ev.ALSO_ACCEPTED[name][0]
            with (folder / name).open("w", newline="") as f:
                writer = csv.writer(f, lineterminator="\n")
                writer.writerow(columns)
                writer.writerows(self.rows[name])
        return folder


def _requests(folder: Path, rows: list[list[str]], header=HEADER, pad=True) -> Path:
    """Write a requests CSV. With ``pad`` (the default), a 4-field row written for the Day 5 tests gets a
    blank stated_need, so those tests keep checking exactly what they did; ``pad=False`` writes rows as given."""
    if pad and header == HEADER:
        rows = [row + [""] if len(row) == 4 else row for row in rows]
    folder.mkdir(parents=True)
    path = folder / "requests.csv"
    with path.open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    return path


def _req(rid, email, received=None, company="", need=""):
    return [rid, _day(1) if received is None else received, email, company, need]


RAW = yaml.safe_load(REPO_CONFIG.read_text())


def _config_file(folder: Path, change) -> Path:
    """A copy of the repo config with ``change(v2_block)`` applied, written to its own new folder."""
    raw = copy.deepcopy(RAW)
    change(raw["v2"])
    folder.mkdir(parents=True)
    path = folder / "config.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False))
    return path


def _seg(v2: dict, label: str) -> dict:
    return next(g for g in v2["segments"] if g["label"] == label)


def _run(
    tmp_path: Path, data: Data, rows: list[list[str]], as_of: date = AS_OF, out_name="out", config=REPO_CONFIG
) -> Path:
    data_dir = data.write(tmp_path / "data")
    req = _requests(tmp_path / "req", rows)
    before = (_snapshot(data_dir), _snapshot(req.parent))
    out = tmp_path / out_name
    args = ["route-inbound-v2", "--data", str(data_dir), "--requests", str(req), "--as-of", as_of.isoformat()]
    assert main([*args, "--out", str(out), "--config", str(config)]) == 0
    assert (_snapshot(data_dir), _snapshot(req.parent)) == before  # inputs untouched
    return out


def _outcomes(out: Path) -> dict[str, tuple]:
    """request_id -> ("route", owner, account, contact) or ("review", reason_code, candidates)."""
    got = {
        r["request_id"]: ("route", r["owner_id"], r["account_id"], r["contact_id"]) for r in _read(out, "routed.csv")
    }
    for r in _read(out, "inbound_review.csv"):
        if r["reason_code"] == "owner_segment_mismatch":
            continue  # an account-level RevOps row naming routed requests, not a request outcome
        assert r["request_id"] not in got  # exactly one outcome per request
        got[r["request_id"]] = ("review", r["reason_code"], r["candidate_accounts"])
    return got


def _base() -> Data:
    return Data().account("A-0001", owner="AE-1").contact("C-1", "A-0001", "alice@a-0001.example")


# --- known routing and normalization ---------------------------------------------------------------


def test_known_contact_routes_to_its_one_owner(tmp_path):
    out = _run(tmp_path, _base(), [_req("R1", "alice@a-0001.example", company="Somebody Else Inc")])
    assert _read(out, "routed.csv") == [
        {
            "request_id": "R1",
            "lines": "2",
            "duplicate_count": "1",
            "email": "alice@a-0001.example",
            "contact_id": "C-1",
            "account_id": "A-0001",
            "owner_id": "AE-1",
            "reason": "known contact C-1 (exact email match) on A-0001; Sales owner AE-1 on 2026-12-15",
        }
    ]
    assert _read(out, "inbound_review.csv") == []


@pytest.mark.parametrize("raw", ["  ALICE@A-0001.Example  ", "Alice@a-0001.EXAMPLE", "alice@a-0001.example"])
def test_email_is_trimmed_and_lowercased_before_matching(tmp_path, raw):
    out = _run(tmp_path, _base(), [_req("R1", raw)])
    assert _outcomes(out) == {"R1": ("route", "AE-1", "A-0001", "C-1")}
    assert _read(out, "routed.csv")[0]["email"] == "alice@a-0001.example"


def test_stored_contact_email_is_normalized_too(tmp_path):
    data = Data().account("A-0001").contact("C-1", "A-0001", " Alice@A-0001.EXAMPLE ")
    assert _outcomes(_run(tmp_path, data, [_req("R1", "alice@a-0001.example")])) == {
        "R1": ("route", "AE-1", "A-0001", "C-1")
    }


# --- duplicate identities --------------------------------------------------------------------------


def test_two_rows_on_one_account_are_a_duplicate_identity(tmp_path):
    data = _base().contact("C-2", "A-0001", "ALICE@a-0001.example")
    out = _run(tmp_path, data, [_req("R1", "alice@a-0001.example")])
    assert _read(out, "routed.csv") == []
    row = _read(out, "inbound_review.csv")[0]
    assert (row["reason_code"], row["candidate_accounts"]) == ("duplicate_identity", "A-0001")
    assert row["detail"] == "2 contact rows share this email (C-1, C-2); no contact or owner chosen"


def test_rows_on_two_accounts_are_a_duplicate_identity(tmp_path):
    data = _base().account("A-0002", owner="AE-2").contact("C-2", "A-0002", "alice@a-0001.example")
    out = _run(tmp_path, data, [_req("R1", "alice@a-0001.example")])
    assert _outcomes(out) == {"R1": ("review", "duplicate_identity", "A-0001;A-0002")}


def test_an_associated_and_an_unassociated_row_are_a_duplicate_identity(tmp_path):
    data = _base().contact("C-2", "", "alice@a-0001.example")
    out = _run(tmp_path, data, [_req("R1", "alice@a-0001.example")])
    row = _read(out, "inbound_review.csv")[0]
    assert (row["reason_code"], row["candidate_accounts"]) == ("duplicate_identity", "A-0001")
    assert row["detail"] == "2 contact rows share this email (C-1, C-2; 1 unassociated); no contact or owner chosen"


def test_two_unassociated_rows_are_a_duplicate_identity_with_no_candidates(tmp_path):
    data = Data().account("A-0001").contact("C-1", "", "x@a-0001.example").contact("C-2", "", "x@a-0001.example")
    assert _outcomes(_run(tmp_path, data, [_req("R1", "x@a-0001.example")])) == {
        "R1": ("review", "duplicate_identity", "")
    }


# --- invalid links -----------------------------------------------------------------------------------


def test_a_single_unassociated_row_is_not_a_known_match(tmp_path):
    data = Data().account("A-0001").contact("C-1", "", "bob@a-0001.example")
    out = _run(tmp_path, data, [_req("R1", "bob@a-0001.example")])
    assert _read(out, "routed.csv") == []  # even though a-0001.example belongs to exactly one account
    row = _read(out, "inbound_review.csv")[0]
    assert (row["reason_code"], row["candidate_accounts"]) == ("unassociated_contact", "A-0001")
    assert "not a known match" in row["detail"] and "a candidate, not proof" in row["detail"]


def test_a_dangling_account_link_is_rejected_before_any_output(tmp_path, capsys):
    data = _base().contact("C-2", "A-9999", "carol@a-0001.example")
    data_dir = data.write(tmp_path / "data")
    req = _requests(tmp_path / "req", [_req("R1", "carol@a-0001.example")])
    out = tmp_path / "out"
    args = ["route-inbound-v2", "--data", str(data_dir), "--requests", str(req), "--as-of", "2026-12-15"]
    assert main([*args, "--out", str(out), "--config", str(REPO_CONFIG)]) == 2
    assert "account_id 'A-9999' doesn't exist" in capsys.readouterr().err
    assert not out.exists()


# --- owners on the routing date -------------------------------------------------------------------


def _strict(tmp_path: Path) -> Path:
    """The repo config with the 2026-12-30 domain routing and round robin, and the 2026-12-31 new-company routing,
    turned off, so the tests that check the underlying owner status and domain classification keep checking
    exactly what they did."""
    return _config_file(
        tmp_path / "strict-cfg",
        lambda v2: v2.update(route_unique_domain=False, round_robin_unowned=False, route_new_company=False),
    )


def _owner_case(tmp_path, data: Data, as_of: date = AS_OF) -> tuple:
    # Usage on 2026-11-25, before every as-of used below: later rows would make the loader reject the data.
    data.contact("C-1", "A-0001", "alice@a-0001.example", used=20)
    rows = [_req("R1", "alice@a-0001.example", received=_day(30))]
    return _outcomes(_run(tmp_path, data, rows, as_of, config=_strict(tmp_path)))["R1"]


def test_no_sales_assignment_is_missing(tmp_path):
    assert _owner_case(tmp_path, Data().account("A-0001", owner="")) == ("review", "sales_owner_missing", "A-0001")


def test_a_cs_assignment_alone_is_missing(tmp_path):
    data = Data().account("A-0001", owner="").assign("A-0001", "CSM-1", 100, role="cs")
    assert _owner_case(tmp_path, data) == ("review", "sales_owner_missing", "A-0001")


def test_an_ended_assignment_is_a_gap_not_missing(tmp_path):
    data = Data().account("A-0001", owner="AE-1", start=300, end=1)  # ended 12-14
    assert _owner_case(tmp_path, data) == ("review", "sales_owner_gap", "A-0001")


def test_a_gap_between_two_assignments(tmp_path):
    data = Data().account("A-0001", owner="AE-3", start=300, end=1).assign("A-0001", "AE-2", start=-1)
    assert _owner_case(tmp_path, data) == ("review", "sales_owner_gap", "A-0001")  # 12-14 then 12-16: none on 12-15


def test_two_distinct_current_owners_conflict(tmp_path):
    data = Data().account("A-0001", owner="AE-1").assign("A-0001", "AE-2", start=10)
    out = _owner_case(tmp_path, data)
    assert out == ("review", "sales_owner_conflict", "A-0001")


def test_the_same_owner_twice_is_not_a_conflict(tmp_path):
    data = Data().account("A-0001", owner="AE-1").assign("A-0001", "AE-1", start=10)
    assert _owner_case(tmp_path, data) == ("route", "AE-1", "A-0001", "C-1")


@pytest.mark.parametrize(
    ("as_of", "owner"),
    [
        (date(2026, 12, 9), "AE-3"),
        (date(2026, 12, 10), "AE-3"),
        (date(2026, 12, 11), "AE-2"),
        (date(2026, 12, 15), "AE-2"),
    ],
)
def test_reassignment_boundaries_are_inclusive(tmp_path, as_of, owner):
    # AE-3 through 2026-12-10 inclusive, AE-2 from 2026-12-11 inclusive.
    data = Data().account("A-0001", owner="AE-3", start=300, end=5).assign("A-0001", "AE-2", start=4)
    assert _owner_case(tmp_path, data, as_of) == ("route", owner, "A-0001", "C-1")


def test_overlap_on_the_handover_day_is_a_conflict(tmp_path):
    def handover() -> Data:  # AE-3 through 12-10 and AE-2 from 12-10: both own it on 12-10
        return Data().account("A-0001", owner="AE-3", start=300, end=5).assign("A-0001", "AE-2", start=5)

    assert _owner_case(tmp_path, handover(), date(2026, 12, 10)) == ("review", "sales_owner_conflict", "A-0001")
    assert _owner_case(tmp_path / "next", handover(), date(2026, 12, 11)) == ("route", "AE-2", "A-0001", "C-1")


def test_signature_never_swaps_the_owner(tmp_path):
    data = Data().account("A-0001", owner="AE-1", signed=_day(10)).assign("A-0001", "CSM-1", 10, role="cs")
    assert _owner_case(tmp_path, data) == ("route", "AE-1", "A-0001", "C-1")


# --- malformed, incomplete, and unknown senders --------------------------------------------------


@pytest.mark.parametrize(
    ("row", "code"),
    [
        (["", _day(1), "alice@a-0001.example", ""], "incomplete_request"),
        (["R1", "", "alice@a-0001.example", ""], "incomplete_request"),
        (["R1", _day(1), "   ", ""], "incomplete_request"),
        (["R1", "2026-02-30", "alice@a-0001.example", ""], "malformed_request"),
        (["R1", "15/12/2026", "alice@a-0001.example", ""], "malformed_request"),
        (["R1", _day(-1), "alice@a-0001.example", ""], "received_after_as_of"),
        (["R1", _day(1), "alice.a-0001.example", ""], "malformed_email"),
        (["R1", _day(1), "alice@@a-0001.example", ""], "malformed_email"),
        (["R1", _day(1), "a@b@a-0001.example", ""], "malformed_email"),
        (["R1", _day(1), "@a-0001.example", ""], "malformed_email"),
        (["R1", _day(1), "alice@", ""], "malformed_email"),
        (["R1", _day(1), "alice@localhost", ""], "malformed_email"),
        (["R1", _day(1), "alice@a-0001..example", ""], "malformed_email"),
        (["R1", _day(1), "alice@.example", ""], "malformed_email"),
        (["R1", _day(1), "al ice@a-0001.example", ""], "malformed_email"),
    ],
)
def test_malformed_or_incomplete_requests_go_to_review(tmp_path, row, code):
    out = _run(tmp_path, _base(), [row])
    assert _read(out, "routed.csv") == []
    assert [r["reason_code"] for r in _read(out, "inbound_review.csv")] == [code]


def test_unknown_senders_always_go_to_review(tmp_path):
    data = (
        _base()
        .account("A-0002", owner="AE-2", domains=("shared.example",))
        .account("A-0003", owner="AE-3", domains=("shared.example",))
    )
    rows = [
        _req("P1", "someone@gmail.com"),
        _req("P2", "someone@Outlook.com"),
        _req("S1", "new@shared.example"),
        _req("U1", "new@a-0001.example"),  # one account's domain: a candidate only with domain routing off
        _req("N1", "new@nowhere.example"),
    ]
    out = _run(tmp_path, data, rows, config=_strict(tmp_path))  # default config: see the domain routing tests
    assert _read(out, "routed.csv") == []
    assert _outcomes(out) == {
        "P1": ("review", "personal_domain", ""),
        "P2": ("review", "personal_domain", ""),
        "S1": ("review", "ambiguous_domain", "A-0002;A-0003"),
        "U1": ("review", "unique_domain_only", "A-0001"),
        "N1": ("review", "no_match", ""),
    }


def test_company_name_is_never_used_to_match(tmp_path):
    out = _run(tmp_path, _base(), [_req("R1", "new@nowhere.example", company="Account A-0001")])
    # Since 2026-12-31 a domain no account claims is a new company: a round-robin AE, never A-0001's owner.
    assert _outcomes(out) == {"R1": ("route", "AE-1", "", "")}
    assert "no account claims nowhere.example" in _read(out, "routed.csv")[0]["reason"]


# --- repeated requests ------------------------------------------------------------------------------


def test_identical_repeats_collapse_once_with_a_count(tmp_path):
    row = _req("R1", "alice@a-0001.example")
    out = _run(tmp_path, _base(), [row, _req("R2", "x@gmail.com"), row, row])
    routed = _read(out, "routed.csv")
    assert [(r["request_id"], r["lines"], r["duplicate_count"]) for r in routed] == [("R1", "2;4;5", "3")]
    summary = {r["metric"]: r["value"] for r in _read(out, "summary.csv")}
    assert (summary["rows_read"], summary["unique_requests"], summary["duplicate_rows_collapsed"]) == ("4", "2", "2")


@pytest.mark.parametrize(
    "second",
    [
        _req("R1", "alice@a-0001.example", received=_day(2)),
        _req("R1", "ALICE@a-0001.example"),  # same after normalization, but the raw payload differs
        _req("R1", "alice@a-0001.example", company="Other"),
        [" R1", _day(1), "alice@a-0001.example", ""],
    ],
)
def test_a_conflicting_repeat_stops_before_any_output(tmp_path, capsys, second):
    data_dir = _base().write(tmp_path / "data")
    req = _requests(tmp_path / "req", [_req("R1", "alice@a-0001.example"), second])
    out = tmp_path / "out"
    args = ["route-inbound-v2", "--data", str(data_dir), "--requests", str(req), "--as-of", "2026-12-15"]
    assert main([*args, "--out", str(out), "--config", str(REPO_CONFIG)]) == 2
    assert "repeats line 2 with a different payload" in capsys.readouterr().err
    assert not out.exists()


def test_blank_request_ids_are_never_merged(tmp_path):
    row = ["", _day(1), "alice@a-0001.example", ""]
    out = _run(tmp_path, _base(), [row, row])
    review = _read(out, "inbound_review.csv")
    assert [(r["lines"], r["reason_code"]) for r in review] == [
        ("2", "incomplete_request"),
        ("3", "incomplete_request"),
    ]


@pytest.mark.parametrize(
    ("header", "rows", "message"),
    [
        (["request_id", "date", "email", "company_name", "stated_need"], [], "expected columns"),
        (OLD_HEADER, [["R1", _day(1), "alice@a-0001.example", ""]], "expected columns"),  # the Day 5 format
        (HEADER, [["R1", _day(1), "alice@a-0001.example", ""]], "expected 5 fields"),
    ],
)
def test_a_structurally_bad_requests_file_stops_before_any_output(tmp_path, capsys, header, rows, message):
    data_dir = _base().write(tmp_path / "data")
    req = _requests(tmp_path / "req", rows, header=header, pad=False)
    out = tmp_path / "out"
    args = ["route-inbound-v2", "--data", str(data_dir), "--requests", str(req), "--as-of", "2026-12-15"]
    assert main([*args, "--out", str(out), "--config", str(REPO_CONFIG)]) == 2
    assert message in capsys.readouterr().err and not out.exists()


def test_as_of_is_required(tmp_path):
    with pytest.raises(SystemExit) as err:
        main(["route-inbound-v2", "--requests", str(tmp_path / "r.csv")])
    assert err.value.code == 2


# --- determinism and fixture end to end ---------------------------------------------------------


def test_request_order_does_not_change_the_outputs(tmp_path):
    data = _base().account("A-0002", owner="AE-2").contact("C-2", "A-0002", "dan@a-0002.example")
    rows = [
        _req("R1", "alice@a-0001.example"),
        _req("R2", "dan@a-0002.example"),
        _req("R3", "x@gmail.com"),
        _req("R4", "y@nowhere.example"),
        _req("R5", "bad"),
    ]
    first = _run(tmp_path / "a", data, rows)
    shuffled = rows[:]
    random.Random(3).shuffle(shuffled)
    second = _run(tmp_path / "b", data, shuffled)
    for name in inbound.OUTPUT_FILES:
        a, b = _read(first, name), _read(second, name)
        for r in a + b:
            r.pop("lines", None)  # line numbers follow the file order; everything else must match
        assert a == b, name


def test_same_input_gives_identical_bytes(tmp_path):
    rows = [_req("R1", "alice@a-0001.example"), _req("R2", "x@gmail.com")]
    first = _run(tmp_path / "a", _base(), rows)
    second = _run(tmp_path / "b", _base(), rows)
    assert _snapshot(first) == _snapshot(second)


def test_on_the_day3_fixtures(tmp_path):
    data_dir = tmp_path / "data"
    assert main(["generate-v2-data", "--out", str(data_dir), "--config", str(REPO_CONFIG)]) == 0
    rows = [
        _req("R1", "USER0001@acme.example"),  # Acme's known contact C-0001
        _req("R2", "user0021@birch.example"),  # Birch's known contact; reassigned to AE-2 before signing
        _req("R3", "user0030@northwind.example"),  # unassociated contact on the shared domain
        _req("R4", "synthetic.user.0001@gmail.com"),  # unassociated contact on a personal domain
        _req("R5", "new.person@birch.example"),  # unknown sender on a single-account domain: routes since 12-30
        _req("R6", "user0028@elm.example", need="SCIM"),  # Elm's known contact (3,000 employees); also in CI
    ]
    req = _requests(tmp_path / "req", rows)
    out = tmp_path / "out"
    args = ["route-inbound-v2", "--data", str(data_dir), "--requests", str(req), "--as-of", "2026-12-15"]
    assert main([*args, "--out", str(out), "--config", str(REPO_CONFIG)]) == 0
    assert _outcomes(out) == {
        "R1": ("route", "AE-1", "A-0001", "C-0001"),
        "R3": ("review", "unassociated_contact", "A-0003;A-0004"),
        "R4": ("review", "unassociated_contact", ""),
        "R6": ("route", "AE-8", "A-0004", "C-0028"),  # Elm moved to AE-8 (Enterprise) on 2026-12-29
    }
    # Birch has 60 employees, so since the small-org rule (2026-12-31) neither request goes to its AE.
    assert [(r["request_id"], r["account_id"]) for r in _read(out, "self_serve.csv")] == [
        ("R2", "A-0002"),
        ("R5", "A-0002"),
    ]
    assert [(a["alert_type"], a["account_id"], a["owner_id"], a["segment"]) for a in _read(out, "alerts.csv")] == [
        ("stated_need", "A-0004", "AE-8", "Enterprise")
    ]
    assert not [r for r in _read(out, "inbound_review.csv") if r["reason_code"] == "owner_segment_mismatch"]


# --- output safety ----------------------------------------------------------------------------------


def _ready(tmp_path):
    data_dir = _base().write(tmp_path / "data")
    req = _requests(tmp_path / "req", [_req("R1", "alice@a-0001.example")])
    s = load_v2_settings(REPO_CONFIG)
    return data_dir, req, s


@pytest.mark.parametrize("where", ["data", "data/sub", "req", "req/deeper/out"])
def test_outputs_inside_either_input_tree_are_refused(tmp_path, where):
    data_dir, req, s = _ready(tmp_path)
    before = (_snapshot(data_dir), _snapshot(req.parent))
    with pytest.raises(gen.OutputCollisionError, match="inside the input folder"):
        inbound.run(data_dir, req, s, AS_OF, tmp_path / where)
    assert (_snapshot(data_dir), _snapshot(req.parent)) == before


def test_an_existing_output_folder_is_refused_and_untouched(tmp_path, capsys):
    data_dir, req, _ = _ready(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    (out / "routed.csv").write_text("someone else's\n")
    args = ["route-inbound-v2", "--data", str(data_dir), "--requests", str(req), "--as-of", "2026-12-15"]
    assert main([*args, "--out", str(out), "--config", str(REPO_CONFIG)]) == 2
    assert "already exists" in capsys.readouterr().err
    assert [p.name for p in out.iterdir()] == ["routed.csv"] and (out / "routed.csv").read_text() == "someone else's\n"


def test_a_file_appearing_mid_write_is_not_truncated(tmp_path, monkeypatch):
    """A collision: another writer creates a file after the folder check. Distinct from a disk failure."""
    data_dir, req, s = _ready(tmp_path)
    real_open = inbound._open_new

    def collide(path):
        if path.name == "inbound_review.csv":
            path.write_text("another writer\n")
        return real_open(path)

    monkeypatch.setattr(inbound, "_open_new", collide)
    with pytest.raises(gen.OutputCollisionError) as err:
        inbound.run(data_dir, req, s, AS_OF, tmp_path / "out")
    assert (tmp_path / "out" / "inbound_review.csv").read_text() == "another writer\n"
    assert "inbound_review.csv appeared while writing" in str(err.value) and "routed.csv" in str(err.value)


def test_a_disk_failure_mid_file_names_all_created_files_and_deletes_nothing(tmp_path, monkeypatch):
    data_dir, req, s = _ready(tmp_path)
    (tmp_path / "unrelated.txt").write_text("keep\n")
    inputs = (_snapshot(data_dir), _snapshot(req.parent))
    real_open = inbound._open_new

    class Fails:
        def __init__(self, f):
            self.f = f

        def write(self, text):
            self.f.write(text[:3])
            self.f.flush()
            raise OSError(28, "No space left on device")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.f.close()

    monkeypatch.setattr(
        inbound, "_open_new", lambda p: Fails(real_open(p)) if p.name == "summary.csv" else real_open(p)
    )
    with pytest.raises(gen.OutputWriteError) as err:
        inbound.run(data_dir, req, s, AS_OF, tmp_path / "out")
    message = str(err.value)
    assert "can't write summary.csv: No space left on device" in message
    assert "routed.csv, inbound_review.csv, alerts.csv, summary.csv (the last may be incomplete)" in message
    assert "nothing was deleted" in message
    out = tmp_path / "out"
    assert sorted(p.name for p in out.iterdir()) == ["alerts.csv", "inbound_review.csv", "routed.csv", "summary.csv"]
    assert (out / "summary.csv").read_text() == "met"  # partial, left for a person
    assert (tmp_path / "unrelated.txt").read_text() == "keep\n"
    assert (_snapshot(data_dir), _snapshot(req.parent)) == inputs


# --- conservative address subset (prototype; not full RFC validation) ----------------------------


@pytest.mark.parametrize(
    "email",
    [
        "x@bad!.com",
        "x!@a-0001.example",
        "a..b@a-0001.example",
        ".a@a-0001.example",
        "a.@a-0001.example",
        "a@-x.example",
        "a@x-.example",
        "a@x.e1",
        "a@x.c",
        "a@[10.0.0.1]",
        '"q"@a-0001.example',
        "a@x_y.example",
    ],
)
def test_malformed_punctuation_goes_to_review(tmp_path, email):
    out = _run(tmp_path, _base(), [_req("R1", email)])
    assert _outcomes(out) == {"R1": ("review", "malformed_email", "")}


def test_a_contact_with_the_same_malformed_address_never_routes(tmp_path):
    data = Data().account("A-0001").contact("C-1", "A-0001", "x@bad!.com")
    out = _run(tmp_path, data, [_req("R1", "x@bad!.com")])
    assert _read(out, "routed.csv") == []
    assert _outcomes(out) == {"R1": ("review", "malformed_email", "")}


@pytest.mark.parametrize(
    "email", ["alice+news@a-0001.example", "Alice+News@A-0001.Example", "a.b_c%d-e+f@a-0001.example"]
)
def test_common_valid_addresses_including_plus_addressing_route(tmp_path, email):
    data = Data().account("A-0001").contact("C-1", "A-0001", email.strip().lower())
    out = _run(tmp_path, data, [_req("R1", email)])
    assert _outcomes(out) == {"R1": ("route", "AE-1", "A-0001", "C-1")}


def test_plus_addressing_is_not_stripped(tmp_path):
    # alice+news@ is a different address from alice@ here: no sub-address folding.
    out = _run(tmp_path, _base(), [_req("R1", "alice+news@a-0001.example")])
    assert _outcomes(out) == {"R1": ("route", "AE-1", "A-0001", "")}  # a domain match only: never C-1


# --- synthetic precedence: a unique linked contact routes even on personal or shared domains -------
# Prototype assumption, not confirmed live policy: the whole known address matches, not the domain.


def test_unique_linked_contact_on_a_personal_domain_routes(tmp_path):
    data = Data().account("A-0001").contact("C-1", "A-0001", "pat.k@gmail.com")
    out = _run(tmp_path, data, [_req("R1", "pat.k@gmail.com"), _req("R2", "someone.else@gmail.com")])
    assert _outcomes(out) == {
        "R1": ("route", "AE-1", "A-0001", "C-1"),
        "R2": ("review", "personal_domain", ""),  # an unknown sender on the same domain still reviews
    }


def test_unique_linked_contact_on_a_shared_domain_routes(tmp_path):
    data = (
        Data()
        .account("A-0001", owner="AE-1", domains=("shared.example",))
        .account("A-0002", owner="AE-2", domains=("shared.example",))
        .contact("C-1", "A-0002", "lee@shared.example")
        .contact("C-2", "", "kim@shared.example")
    )
    rows = [_req("R1", "lee@shared.example"), _req("R2", "kim@shared.example"), _req("R3", "new@shared.example")]
    assert _outcomes(_run(tmp_path, data, rows)) == {
        "R1": ("route", "AE-2", "A-0002", "C-1"),
        "R2": ("review", "unassociated_contact", "A-0001;A-0002"),
        "R3": ("review", "ambiguous_domain", "A-0001;A-0002"),
    }


# --- historical as-of: the full loader rejects data dated after it ------------------------------


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: None, "usage dated 2026-12-14 is after as-of 2026-12-10"),  # _base() has usage on 12-14
        (
            lambda d: d.rows["usage.csv"].clear() or d.rows["mock_salesforce_accounts.csv"][0].__setitem__(4, _day(2)),
            "signed_date 2026-12-13 is after as-of 2026-12-10",
        ),
    ],
)
def test_a_historical_as_of_before_the_data_rejects_the_dataset(tmp_path, capsys, mutate, message):
    data = _base()
    mutate(data)
    data_dir = data.write(tmp_path / "data")
    req = _requests(tmp_path / "req", [_req("R1", "alice@a-0001.example", received="2026-12-01")])
    out = tmp_path / "out"
    args = ["route-inbound-v2", "--data", str(data_dir), "--requests", str(req), "--as-of", "2026-12-10"]
    assert main([*args, "--out", str(out), "--config", str(REPO_CONFIG)]) == 2
    assert message in capsys.readouterr().err
    assert not out.exists()  # not a snapshot tool for arbitrary past dates


def test_a_historical_as_of_works_only_when_no_row_is_later(tmp_path):
    data = Data().account("A-0001")
    data.rows["contacts.csv"].append(["C-1", "A-0001", "alice@a-0001.example", "engineering", "", _day(400)])
    data.rows["usage.csv"].append(["C-1", _day(20), 100])  # 2026-11-25, before the as-of below
    out = _run(tmp_path, data, [_req("R1", "alice@a-0001.example", received="2026-12-01")], as_of=date(2026, 12, 10))
    assert _outcomes(out) == {"R1": ("route", "AE-1", "A-0001", "C-1")}


# --- blank request IDs and exact raw payloads -------------------------------------------------------


def test_blank_request_ids_are_independent_of_each_other_and_of_real_ids(tmp_path):
    blank = ["", _day(1), "alice@a-0001.example", ""]
    spaced = ["   ", _day(1), "alice@a-0001.example", ""]
    out = _run(tmp_path, _base(), [blank, _req("R1", "alice@a-0001.example"), spaced, blank])
    assert [(r["request_id"], r["lines"]) for r in _read(out, "routed.csv")] == [("R1", "3")]
    review = _read(out, "inbound_review.csv")
    assert [(r["request_id"], r["lines"], r["duplicate_count"], r["reason_code"]) for r in review] == [
        ("", "2", "1", "incomplete_request"),
        ("", "4", "1", "incomplete_request"),
        ("", "5", "1", "incomplete_request"),
    ]
    summary = {r["metric"]: r["value"] for r in _read(out, "summary.csv")}
    assert (summary["unique_requests"], summary["duplicate_rows_collapsed"]) == ("4", "0")


def test_identical_raw_payloads_with_whitespace_still_collapse(tmp_path):
    row = ["R1", _day(1), "  alice@a-0001.example ", " note "]
    out = _run(tmp_path, _base(), [row, list(row)])
    assert [(r["request_id"], r["duplicate_count"]) for r in _read(out, "routed.csv")] == [("R1", "2")]


@pytest.mark.parametrize(
    "second",
    [
        ["R1", _day(1), " alice@a-0001.example", ""],  # whitespace in the email
        ["R1", _day(1), "alice@a-0001.example", " "],  # whitespace in company_name
        ["R1 ", _day(1), "alice@a-0001.example", ""],  # whitespace in the request_id itself
    ],
)
def test_raw_payload_differences_are_conflicts_even_when_normalized_values_agree(tmp_path, capsys, second):
    data_dir = _base().write(tmp_path / "data")
    req = _requests(tmp_path / "req", [["R1", _day(1), "alice@a-0001.example", ""], second])
    out = tmp_path / "out"
    args = ["route-inbound-v2", "--data", str(data_dir), "--requests", str(req), "--as-of", "2026-12-15"]
    assert main([*args, "--out", str(out), "--config", str(REPO_CONFIG)]) == 2
    assert "request_id R1 repeats line 2 with a different payload" in capsys.readouterr().err
    assert not out.exists()


# --- stated needs (2026-12-28; placeholder list in config.yaml) -----------------------------------------
# The data has no plan field: the prototype treats every account as being on the Growth plan.

ALERT_COLUMNS = [
    "alert_type",
    "account_id",
    "owner_id",
    "segment",
    "stated_needs",
    "received_date",
    "request_ids",
    "reason",
    "new_company_domain",  # 2026-12-31
]
ELM = "user0028@elm.example"  # C-0028, a known contact on A-0004 Elm Partners (3,000 employees: Enterprise, AE-8)


def _fixtures(tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    assert main(["generate-v2-data", "--out", str(data_dir), "--config", str(REPO_CONFIG)]) == 0
    return data_dir


def _route(tmp_path: Path, data_dir: Path, rows: list[list[str]], config=REPO_CONFIG) -> Path:
    req = _requests(tmp_path / "req", rows)
    out = tmp_path / "out"
    args = ["route-inbound-v2", "--data", str(data_dir), "--requests", str(req), "--as-of", AS_OF.isoformat()]
    assert main([*args, "--out", str(out), "--config", str(config)]) == 0
    return out


def _alerts(out: Path) -> list[dict]:
    with (out / "alerts.csv").open(newline="") as f:
        assert next(csv.reader(f)) == ALERT_COLUMNS
    return _read(out, "alerts.csv")


def test_elm_scim_request_makes_one_stated_need_alert_and_no_adoption_alert(tmp_path):
    data_dir = _fixtures(tmp_path)
    out = _route(tmp_path / "in", data_dir, [_req("R1", ELM, received=_day(1), need="SCIM")])
    assert _outcomes(out) == {"R1": ("route", "AE-8", "A-0004", "C-0028")}
    assert _alerts(out) == [
        {
            "alert_type": "stated_need",
            "account_id": "A-0004",
            "owner_id": "AE-8",
            "segment": "Enterprise",
            "stated_needs": "SCIM (2026-12-14)",
            "received_date": "2026-12-14",
            "request_ids": "R1",
            "reason": "stated need from known contacts on A-0004 (Enterprise): SCIM (2026-12-14; R1)",
            "new_company_domain": "",  # 2026-12-31: blank for an account's alert
        }
    ]
    # Elm's adoption: 2 daily users against 20% of 3,000 (600), so with the adoption alert on (it is off by default
    # since 2026-12-31) the evaluator alerts only Acme.
    ev_out = tmp_path / "ev"
    assert main(["evaluate-v2", "--data", str(data_dir), "--out", str(ev_out), "--config", str(ADOPTION_CONFIG)]) == 0
    assert [a["account_id"] for a in _read(ev_out, "alerts.csv")] == ["A-0001"]


def test_elm_blank_need_routes_with_no_alert(tmp_path):
    out = _route(tmp_path, _fixtures(tmp_path), [_req("R1", ELM, need="")])
    assert _outcomes(out) == {"R1": ("route", "AE-8", "A-0004", "C-0028")}
    assert _alerts(out) == []


@pytest.mark.parametrize(
    ("email", "code"),
    [("new.person@elm.example", "unique_domain_only"), ("someone@gmail.com", "personal_domain")],
)
def test_unknown_sender_asking_for_scim_goes_to_review_with_no_alert(tmp_path, email, code):
    out = _route(tmp_path, _fixtures(tmp_path), [_req("R1", email, need="SCIM")], config=_strict(tmp_path))
    review = _read(out, "inbound_review.csv")
    assert [r["reason_code"] for r in review] == [code]
    assert review[0]["detail"].endswith("; stated need: SCIM")
    assert _read(out, "routed.csv") == [] and _alerts(out) == []


def test_owner_problem_keeps_its_review_and_shows_the_need(tmp_path):
    data = _base().account("A-0002", owner="").contact("C-2", "A-0002", "dan@a-0002.example")
    out = _run(tmp_path, data, [_req("R1", "dan@a-0002.example", need="SCIM; MDM")], config=_strict(tmp_path))
    review = _read(out, "inbound_review.csv")
    assert [r["reason_code"] for r in review] == ["sales_owner_missing"]
    assert review[0]["detail"].endswith("; stated need: SCIM; MDM")
    assert _alerts(out) == []


def test_two_needs_in_one_request_make_one_alert(tmp_path):
    out = _run(tmp_path, _base(), [_req("R1", "alice@a-0001.example", need="SCIM; Audit logs")])
    alerts = _alerts(out)
    assert [(a["account_id"], a["owner_id"], a["stated_needs"], a["received_date"]) for a in alerts] == [
        ("A-0001", "AE-1", "SCIM (2026-12-14); Audit logs (2026-12-14)", "2026-12-14")
    ]
    assert alerts[0]["reason"] == (
        "stated needs from known contacts on A-0001 (SMB): SCIM (2026-12-14; R1); Audit logs (2026-12-14; R1)"
    )


def test_needs_in_separate_requests_on_different_dates_make_one_alert(tmp_path):
    data = _base().contact("C-3", "A-0001", "bob@a-0001.example")
    rows = [
        _req("R1", "alice@a-0001.example", received=_day(3), need="MDM"),
        _req("R2", "bob@a-0001.example", received=_day(1), need="SCIM"),
    ]
    alerts = _alerts(_run(tmp_path, data, rows))
    assert len(alerts) == 1
    a = alerts[0]
    # Config order (SCIM before MDM), each need with its own date; received_date is the latest.
    assert (a["stated_needs"], a["received_date"], a["request_ids"]) == (
        "SCIM (2026-12-14); MDM (2026-12-12)",
        "2026-12-14",
        "R1;R2",
    )
    assert (
        a["reason"] == "stated needs from known contacts on A-0001 (SMB): SCIM (2026-12-14; R2); MDM (2026-12-12; R1)"
    )


def test_a_repeated_need_is_shown_once_with_its_latest_date(tmp_path):
    rows = [
        _req("R1", "alice@a-0001.example", received=_day(5), need="SCIM"),
        _req("R2", "alice@a-0001.example", received=_day(2), need="scim"),
    ]
    (a,) = _alerts(_run(tmp_path, _base(), rows))
    assert (a["stated_needs"], a["received_date"], a["request_ids"]) == ("SCIM (2026-12-13)", "2026-12-13", "R1;R2")
    assert a["reason"] == "stated need from known contacts on A-0001 (SMB): SCIM (2026-12-13; R2)"  # R1 was earlier


def test_requests_sharing_the_latest_date_are_all_named(tmp_path):
    rows = [_req(rid, "alice@a-0001.example", need="SCIM") for rid in ("R1", "R2")]
    (a,) = _alerts(_run(tmp_path, _base(), rows))
    assert a["reason"] == "stated need from known contacts on A-0001 (SMB): SCIM (2026-12-14; R1, R2)"


def test_one_alert_per_account_and_one_for_each_account(tmp_path):
    data = _base().account("A-0002", owner="AE-2").contact("C-2", "A-0002", "dan@a-0002.example")
    rows = [
        _req("R1", "alice@a-0001.example", need="SCIM"),
        _req("R2", "alice@a-0001.example", received=_day(2), need="MDM"),
        _req("R3", "dan@a-0002.example", need="App blocking"),
    ]
    alerts = _alerts(_run(tmp_path, data, rows))
    assert [(a["account_id"], a["owner_id"], a["stated_needs"]) for a in alerts] == [
        ("A-0001", "AE-1", "SCIM (2026-12-14); MDM (2026-12-13)"),
        ("A-0002", "AE-2", "App blocking (2026-12-14)"),
    ]


def test_a_listed_need_plus_other_routes_with_an_alert_and_no_review(tmp_path):
    out = _run(tmp_path, _base(), [_req("R1", "alice@a-0001.example", need="SCIM; Other")])
    assert _outcomes(out) == {"R1": ("route", "AE-1", "A-0001", "C-1")}
    (a,) = _alerts(out)
    assert a["stated_needs"] == "SCIM (2026-12-14)"
    assert (
        a["reason"] == "stated need from known contacts on A-0001 (SMB): SCIM (2026-12-14; R1); also stated, unclear: "
        "Other (no text given) (R1)"  # Other is shown with its free text since 2026-12-30
    )


@pytest.mark.parametrize("need", ["Other", "other", "Single sign-on", "Other; Single sign-on", "SCIM, MDM"])
def test_only_unclear_needs_go_to_review_naming_the_owner(tmp_path, need):
    out = _run(tmp_path, _base(), [_req("R1", "alice@a-0001.example", need=need)])
    review = _read(out, "inbound_review.csv")
    assert [(r["reason_code"], r["candidate_accounts"]) for r in review] == [("need_unclear", "A-0001")]
    shown = "; ".join(f"{p} (no text given)" if p.lower() == "other" else p for p in need.split("; "))
    assert review[0]["detail"] == (  # since 2026-12-30 Other is shown with its free text, here none
        f"stated need {shown!r} is not a listed need; known contact C-1 on A-0001; Sales owner AE-1 on 2026-12-15"
    )
    assert _read(out, "routed.csv") == [] and _alerts(out) == []
    summary = {r["metric"]: r["value"] for r in _read(out, "summary.csv")}
    assert (summary["review:need_unclear"], summary["alerts"]) == ("1", "0")


@pytest.mark.parametrize("need", ["  scim  ", "SCIM;", ";SCIM; ;", "Scim"])
def test_needs_are_trimmed_case_blind_and_empty_parts_ignored(tmp_path, need):
    (a,) = _alerts(_run(tmp_path, _base(), [_req("R1", "alice@a-0001.example", need=need)]))
    assert a["stated_needs"] == "SCIM (2026-12-14)"


@pytest.mark.parametrize("need", ["", "   ", ";", " ; ; "])
def test_a_blank_need_routes_as_before_with_no_alert(tmp_path, need):
    out = _run(tmp_path, _base(), [_req("R1", "alice@a-0001.example", need=need)])
    assert _outcomes(out) == {"R1": ("route", "AE-1", "A-0001", "C-1")}
    assert _alerts(out) == []


@pytest.mark.parametrize("employees", ["", "-5", "abc", "100"])  # under 100: test_v2_small_orgs.py
def test_a_missing_invalid_or_larger_employee_count_never_blocks_a_stated_need_alert(tmp_path, employees):
    data = _base()
    data.rows["accounts.csv"][0][2] = employees
    (a,) = _alerts(_run(tmp_path, data, [_req("R1", "alice@a-0001.example", need="MDM")]))
    segment = {"": "SMB", "100": "SMB"}.get(employees, "")  # an invalid count has no segment
    assert (a["account_id"], a["owner_id"], a["segment"]) == ("A-0001", "AE-1", segment)
    where = f"A-0001 ({segment})" if segment else "A-0001 (no segment: invalid employee count)"
    assert a["reason"] == f"stated need from known contacts on {where}: MDM (2026-12-14; R1)"


def test_the_stated_need_is_part_of_the_repeat_payload(tmp_path, capsys):
    data_dir = _base().write(tmp_path / "data")
    rows = [_req("R1", "alice@a-0001.example", need="SCIM"), _req("R1", "alice@a-0001.example", need="MDM")]
    req = _requests(tmp_path / "req", rows)
    out = tmp_path / "out"
    args = ["route-inbound-v2", "--data", str(data_dir), "--requests", str(req), "--as-of", "2026-12-15"]
    assert main([*args, "--out", str(out), "--config", str(REPO_CONFIG)]) == 2
    assert "repeats line 2 with a different payload" in capsys.readouterr().err


# --- segments (2026-12-29): which listed needs alert, and owners from another segment ------------------


def _without(*needs):
    def change(v2):
        _seg(v2, "SMB")["stated_need_alerts"] = [n for n in _seg(v2, "SMB")["stated_need_alerts"] if n not in needs]

    return change


def test_a_listed_need_this_segment_does_not_alert_on_routes_with_no_alert(tmp_path):
    config = _config_file(tmp_path / "cfg", _without("SCIM"))
    out = _run(tmp_path, _base(), [_req("R1", "alice@a-0001.example", need="SCIM")], config=config)
    assert _outcomes(out) == {"R1": ("route", "AE-1", "A-0001", "C-1")}
    assert _alerts(out) == []
    assert _read(out, "routed.csv")[0]["reason"].endswith("; stated need SCIM is not an alert need for SMB")


def test_a_segment_alerts_on_the_needs_it_lists_and_names_the_rest(tmp_path):
    config = _config_file(tmp_path / "cfg", _without("SCIM"))
    out = _run(tmp_path, _base(), [_req("R1", "alice@a-0001.example", need="SCIM; MDM")], config=config)
    (a,) = _alerts(out)
    assert (a["stated_needs"], a["segment"]) == ("MDM (2026-12-14)", "SMB")
    assert a["reason"] == (
        "stated need from known contacts on A-0001 (SMB): MDM (2026-12-14; R1); not an alert need for SMB: SCIM (R1)"
    )


def test_the_same_need_alerts_in_one_segment_and_not_another(tmp_path):
    config = _config_file(tmp_path / "cfg", _without("SCIM"))
    data = _base().account("A-0002", owner="AE-2").contact("C-2", "A-0002", "dan@a-0002.example")
    data.rows["accounts.csv"][1][2] = "600"  # A-0002 is MM, which still alerts on SCIM
    rows = [_req("R1", "alice@a-0001.example", need="SCIM"), _req("R2", "dan@a-0002.example", need="SCIM")]
    alerts = _alerts(_run(tmp_path, data, rows, config=config))
    assert [(a["account_id"], a["owner_id"], a["segment"]) for a in alerts] == [("A-0002", "AE-2", "MM")]


def test_an_owner_from_another_segment_still_routes_and_revops_gets_one_row_per_account(tmp_path):
    data = _base().contact("C-3", "A-0001", "bob@a-0001.example").owner_segment("AE-1", "MM")
    rows = [
        _req("R1", "alice@a-0001.example", need="SCIM"),
        _req("R2", "bob@a-0001.example"),
        _req("R3", "new@gmail.com"),
    ]
    out = _run(tmp_path, data, rows)
    assert _outcomes(out) == {
        "R1": ("route", "AE-1", "A-0001", "C-1"),  # never reassigned automatically
        "R2": ("route", "AE-1", "A-0001", "C-3"),
        "R3": ("review", "personal_domain", ""),
    }
    mismatch = [r for r in _read(out, "inbound_review.csv") if r["reason_code"] == "owner_segment_mismatch"]
    assert mismatch == [
        {
            "request_id": "R1;R2",
            "lines": "2;3",
            "duplicate_count": "",
            "email": "",
            "reason_code": "owner_segment_mismatch",
            "detail": "A-0001 is SMB (400 employees) but its Sales owner AE-1 covers MM; requests R1, R2 still "
            "routed to AE-1; never reassigned automatically: RevOps decides",
            "candidate_accounts": "A-0001",
        }
    ]
    assert [(a["owner_id"], a["segment"]) for a in _alerts(out)] == [("AE-1", "SMB")]
    summary = {r["metric"]: r["value"] for r in _read(out, "summary.csv")}
    assert (summary["routed"], summary["review"], summary["review:owner_segment_mismatch"]) == ("2", "2", "1")


def test_no_mismatch_row_without_a_routed_request(tmp_path):
    data = _base().owner_segment("AE-1", "MM")
    out = _run(tmp_path, data, [_req("R1", "new@gmail.com")])
    assert [r["reason_code"] for r in _read(out, "inbound_review.csv")] == ["personal_domain"]


# --- demo feedback (2026-12-30): form fields, "Other" text, Support, domain routing, round robin, mock messages --
# All of these rules are prototype assumptions (placeholders in config.yaml), not verified Wispr policy.

FULL_HEADER = [
    "request_id",
    "received_date",
    "email",
    "company_name",
    "requester_name",
    "job_title",
    "department",
    "stated_need",
    "other_text",
]


def _form(rid, email, need, other="", name="Pat Lee", title="IT Manager", dept="IT", company="", received=None):
    return [rid, _day(1) if received is None else received, email, company, name, title, dept, need, other]


def _run_form(tmp_path: Path, data: Data, rows: list[list[str]], config=REPO_CONFIG) -> Path:
    data_dir = data.write(tmp_path / "data")
    req = _requests(tmp_path / "req", rows, header=FULL_HEADER)
    out = tmp_path / "out"
    args = ["route-inbound-v2", "--data", str(data_dir), "--requests", str(req), "--as-of", AS_OF.isoformat()]
    assert main([*args, "--out", str(out), "--config", str(config)]) == 0
    return out


def _support(out: Path) -> dict[str, dict]:
    return {r["request_id"]: r for r in _read(out, "support.csv")}


def _messages(out: Path) -> dict[str, dict]:
    return {r["request_id"]: r for r in _read(out, "mock_messages.csv")}


def test_the_form_columns_are_read_and_the_old_five_columns_still_work(tmp_path):
    out = _run_form(tmp_path / "new", _base(), [_form("R1", "alice@a-0001.example", "SCIM", name="Alice Wong")])
    assert _outcomes(out) == {"R1": ("route", "AE-1", "A-0001", "C-1")}
    assert "Alice Wong" in _messages(out)["R1"]["message"]
    old = _run(tmp_path / "old", _base(), [_req("R1", "alice@a-0001.example", need="SCIM")])
    assert _outcomes(old) == {"R1": ("route", "AE-1", "A-0001", "C-1")}


@pytest.mark.parametrize(
    ("other", "where"),
    [
        ("Pricing for 300 more seats on an annual contract", "routed"),
        ("A question about our annual billing if we add a workspace", "routed"),  # billing is sales-facing
        ("Following up on support ticket #4821 I sent three weeks ago", "support"),
        ("Can someone call me back?", "review"),  # no keyword: unclear
        ("We're writing an article about voice tools", "review"),  # not sales-facing, not support: unclear
        ("Pricing question about my open support ticket", "review"),  # both lists: unclear
        ("", "review"),  # Other with no text: unclear
    ],
)
def test_other_text_decides_sales_support_or_revops(tmp_path, other, where):
    out = _run_form(tmp_path, _base(), [_form("R1", "alice@a-0001.example", "Other", other)])
    routed, support = _outcomes(out), _support(out)
    if where == "routed":
        assert routed == {"R1": ("route", "AE-1", "A-0001", "C-1")} and support == {}
        assert _alerts(out) == []  # Other never makes a stated-need alert; the AE still gets the request
        assert f"Other ({other})" in _messages(out)["R1"]["message"]
    elif where == "support":
        assert "R1" not in routed and list(support) == ["R1"]
        assert support["R1"]["other_text"] == other and support["R1"]["account_id"] == "A-0001"
    else:
        assert routed == {"R1": ("review", "need_unclear", "A-0001")} and support == {}
        assert f"Other ({other or 'no text given'})" in _read(out, "inbound_review.csv")[0]["detail"]


def test_a_support_request_goes_to_support_even_from_an_unknown_sender(tmp_path):
    out = _run_form(tmp_path, _base(), [_form("R1", "new@nowhere.example", "Other", "My support ticket is open")])
    assert _outcomes(out) == {} and list(_support(out)) == ["R1"] and _support(out)["R1"]["account_id"] == ""


def test_a_listed_need_with_other_text_still_routes_and_alerts(tmp_path):
    out = _run_form(tmp_path, _base(), [_form("R1", "alice@a-0001.example", "SCIM; Other", "pricing too")])
    assert _outcomes(out)["R1"][0] == "route" and [a["stated_needs"] for a in _alerts(out)] == ["SCIM (2026-12-14)"]
    assert "SCIM; Other (pricing too)" in _messages(out)["R1"]["message"]


def test_a_domain_claimed_by_one_account_routes_to_its_owner(tmp_path):
    data = _base().account("A-0002", owner="AE-2", domains=("shared.example",))
    data.account("A-0003", owner="AE-3", domains=("shared.example",))
    rows = [
        _form("U1", "new@a-0001.example", "SCIM"),  # only A-0001 claims a-0001.example
        _form("S1", "new@shared.example", "SCIM"),  # two accounts claim it: still review
        _form("P1", "someone@gmail.com", "SCIM"),
        _form("N1", "new@nowhere.example", "SCIM"),
    ]
    out = _run_form(tmp_path, data, rows)
    assert _outcomes(out) == {
        "U1": ("route", "AE-1", "A-0001", ""),  # no contact row: the domain is the match
        "S1": ("review", "ambiguous_domain", "A-0002;A-0003"),
        "P1": ("review", "personal_domain", ""),
        "N1": ("route", "AE-1", "", ""),  # no account claims it: a new company (2026-12-31), SMB round robin
    }
    routed = next(r for r in _read(out, "routed.csv") if r["request_id"] == "U1")
    assert "domain a-0001.example is claimed only by A-0001" in routed["reason"]
    assert [(a["account_id"], a["request_ids"]) for a in _alerts(out)] == [("A-0001", "U1"), ("", "N1")]
    assert "not a known contact" in _messages(out)["U1"]["message"]


def test_domain_routing_can_be_turned_off_in_config(tmp_path):
    config = _config_file(tmp_path / "cfg", lambda v2: v2.update(route_unique_domain=False))
    out = _run_form(tmp_path, _base(), [_form("U1", "new@a-0001.example", "SCIM")], config=config)
    assert _outcomes(out) == {"U1": ("review", "unique_domain_only", "A-0001")}


def test_an_account_with_no_sales_owner_gets_a_round_robin_ae_from_its_segment(tmp_path):
    data = Data().account("A-0001", owner="").account("A-0002", owner="").account("A-0003", owner="AE-3")
    data.account("A-0004", owner="AE-1", start=300, end=5)  # a gap: the assignment ended before as-of
    for aid in ("A-0001", "A-0002", "A-0003", "A-0004"):
        data.contact(f"C-{aid}", aid, f"x@{aid.lower()}.example")
    data.owner_segment("AE-1", "MM").owner_segment("AE-2", "MM").owner_segment("AE-3", "SMB")
    data.owner_segment("AE-4", "SMB").owner_segment("AE-5", "SMB")
    for o in ("AE-6", "AE-7", "AE-8", "AE-9", "AE-10", "AE-11"):
        data.owner_segment(o, "Strategic")
    rows = [_form(f"R{i}", f"x@a-000{i}.example", "SCIM") for i in (1, 2, 4)]
    out = _run_form(tmp_path, data, rows)
    # Every account is SMB (400 employees). SMB AEs in owners.csv order: AE-3, AE-4, AE-5; one turn per request.
    assert _outcomes(out) == {
        "R1": ("route", "AE-3", "A-0001", "C-A-0001"),
        "R2": ("route", "AE-4", "A-0002", "C-A-0002"),
        "R4": ("route", "AE-5", "A-0004", "C-A-0004"),
    }
    assert "round robin" in _read(out, "routed.csv")[0]["reason"]
    assert "round robin among SMB AEs" in _messages(out)["R1"]["message"]


def test_two_current_owners_still_go_to_review_and_round_robin_can_be_turned_off(tmp_path):
    data = Data().account("A-0001", owner="AE-1").assign("A-0001", "AE-2", start=10)
    data.contact("C-1", "A-0001", "alice@a-0001.example")
    assert _outcomes(_run_form(tmp_path / "a", data, [_form("R1", "alice@a-0001.example", "SCIM")]))["R1"][1] == (
        "sales_owner_conflict"
    )
    config = _config_file(tmp_path / "cfg", lambda v2: v2.update(round_robin_unowned=False))
    data = Data().account("A-0001", owner="").contact("C-1", "A-0001", "alice@a-0001.example")
    out = _run_form(tmp_path / "b", data, [_form("R1", "alice@a-0001.example", "SCIM")], config=config)
    assert _outcomes(out) == {"R1": ("review", "sales_owner_missing", "A-0001")}


def test_every_routed_request_gets_one_mock_message_and_nothing_is_sent(tmp_path):
    data = _base().contact("C-2", "A-0001", "bob@a-0001.example", used=30)  # signed up, not active in the window
    rows = [
        _form("R1", "alice@a-0001.example", "MDM", name="Alice Wong", title="Head of IT", dept="IT"),
        _form("R2", "new@gmail.com", "MDM"),
    ]
    out = _run_form(tmp_path, data, rows)
    messages = _messages(out)
    assert list(messages) == ["R1"]  # one per routed request; review requests get none
    m = messages["R1"]
    assert (m["owner_id"], m["account_id"], m["channels"], m["sent"]) == ("AE-1", "A-0001", "email; Slack", "no")
    for part in (
        "Mock, not sent",
        "AE-1",
        "you are A-0001's current Sales owner",
        "Need: MDM",  # the labeled lines (2026-12-30, later): Why you, Need, Requester, ...
        "Alice Wong",
        "Head of IT",
        "IT",
        "alice@a-0001.example",
        "400 employees",
        "2 users signed up",
        "1 active in the last 14 days",
    ):
        assert part in m["message"], part


def test_the_new_files_are_written_with_their_columns(tmp_path):
    out = _run_form(tmp_path, _base(), [_form("R1", "alice@a-0001.example", "SCIM")])
    assert sorted(p.name for p in out.iterdir()) == sorted(inbound.OUTPUT_FILES)
    assert {"support.csv", "mock_messages.csv"} <= set(inbound.OUTPUT_FILES)
    with (out / "mock_messages.csv").open() as f:
        assert next(csv.reader(f)) == inbound.MESSAGE_COLUMNS


# --- a listed need plus Other: the Other text is sorted for the alert reason (2026-12-30) -------------------


@pytest.mark.parametrize(
    ("other", "label"),
    [
        ("We also need a quote for the enterprise plan", "sales-facing"),
        ("Also our support ticket from last week", "support"),
        ("Can someone call me back?", "unclear"),
        ("", "unclear"),
        ("Pricing question about my open support ticket", "unclear"),  # both lists
    ],
)
def test_other_text_beside_a_listed_need_is_sorted_in_the_alert_reason(tmp_path, other, label):
    out = _run_form(tmp_path, _base(), [_form("R1", "alice@a-0001.example", "Audit logs; Other", other)])
    assert _outcomes(out) == {"R1": ("route", "AE-1", "A-0001", "C-1")}  # routing is unchanged: the listed need
    assert _support(out) == {}  # never Support while a listed need routes it
    (alert,) = _alerts(out)
    assert alert["stated_needs"] == "Audit logs (2026-12-14)"
    assert alert["reason"].endswith(f"; also stated, {label}: Other ({other or 'no text given'}) (R1)")


def test_an_unlisted_part_beside_a_listed_need_is_still_unclear(tmp_path):
    out = _run_form(tmp_path, _base(), [_form("R1", "alice@a-0001.example", "SCIM; Single sign-on")])
    (alert,) = _alerts(out)
    assert alert["reason"].endswith("; also stated, unclear: Single sign-on (R1)")
