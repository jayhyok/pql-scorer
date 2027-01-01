"""The v2 demo as shown (2026-12-31): 100 accounts, 11 requests, adoption a bit above the threshold, and color.

Expected values are written out by hand. The tests on all 20 requests are in ``test_v2_checks.py``.
"""

from __future__ import annotations

import csv
import fcntl
import os
import pty
import re
import struct
import subprocess
import sys
import termios
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml
from test_v2_checks import CHECK_COUNT, REPO_CONFIG, ROOT, _demo, _demo_env, _pauses, _read

from pql_scorer.cli import main
from pql_scorer.v2 import color, show

ALL_20 = ROOT / "demo" / "v2_requests"
TEN = ROOT / "demo" / "v2_requests_10"
ELEVEN = ROOT / "demo" / "v2_requests_11"  # the default since 2026-12-31
COPIED = ("D01", "D03", "D04", "D05", "D06", "D09", "D12", "D13", "D15", "D16")  # T01 to T10, in this order
AS_OF = date(2026, 12, 15)  # config.yaml's as_of, for the data generated here
TODAY = "2026-12-31"  # the demo's own date: demo_v2.sh runs on a config copy
NEW_IDS = {f"A-{n}" for n in range(2020, 2086)}
CODE = re.compile(r"\033\[[0-9;]*m")
BLUE, GREEN, AMBER, MAGENTA, RED, CYAN = "1;38;5;75", "38;5;34", "38;5;172", "38;5;206", "1;38;5;203", "38;5;37"


def _on(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m"


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    folder = tmp_path_factory.mktemp("demo100") / "data"
    assert main(["generate-v2-data", "--demo", "--out", str(folder), "--config", str(REPO_CONFIG)]) == 0
    return folder


@pytest.fixture(scope="module")
def default(tmp_path_factory):
    """The default demo: (output, run folder)."""
    return _demo(tmp_path_factory.mktemp("default"))


def _segment(count: str) -> str:
    if not count:
        return "SMB"  # the missing-count default
    n = int(count)
    if n < 1:
        return "invalid"
    return "SMB" if n < 500 else "MM" if n < 2500 else "Enterprise" if n < 10000 else "Strategic"


def _daily_users(folder: Path) -> Counter:
    """Contacts per account with 10+ distinct dates in the 14 days to as-of, from the CSVs."""
    account = {c["contact_id"]: c["account_id"] for c in _read(folder / "contacts.csv")}
    days = defaultdict(set)
    for u in _read(folder / "usage.csv"):
        if AS_OF - timedelta(days=13) <= date.fromisoformat(u["date"]) <= AS_OF:
            days[u["contact_id"]].add(u["date"])
    return Counter(account[cid] for cid, dates in days.items() if len(dates) >= 10 and account[cid])


# --- 100 accounts --------------------------------------------------------------------------------------------


def test_the_demo_has_100_accounts_in_the_planned_split(data):
    accounts = _read(data / "accounts.csv")
    split = Counter(_segment(a["employee_count"]) for a in accounts)
    assert split == {"SMB": 61, "MM": 21, "Enterprise": 10, "Strategic": 8}  # no invalid count
    new = accounts[34:]
    assert [a["account_id"] for a in new] == sorted(NEW_IDS)
    assert Counter(_segment(a["employee_count"]) for a in new) == {"SMB": 49, "MM": 8, "Enterprise": 6, "Strategic": 3}
    assert len({a["employee_count"] for a in new}) == 66  # all different
    counts = [int(a["employee_count"]) for a in new if _segment(a["employee_count"]) == "SMB"]
    assert min(counts) >= 100 and max(counts) <= 499
    assert sum(n < 250 for n in counts) > 35  # mostly under 250
    names = [a["account_name"] for a in accounts]
    domains = [d["domain"] for d in _read(data / "account_domains.csv") if d["account_id"] in NEW_IDS]
    assert len(set(names)) == 100 and len(set(domains)) == 66 and all(d.endswith(".example") for d in domains)


def test_the_new_accounts_have_the_planned_aes_and_no_opportunity(data):
    size = {a["account_id"]: _segment(a["employee_count"]) for a in _read(data / "accounts.csv")}
    owners = Counter(
        (size[a["account_id"]], a["owner_id"])
        for a in _read(data / "owner_assignments.csv")
        if a["account_id"] in NEW_IDS
    )
    assert owners == {
        ("SMB", "AE-1"): 13,
        ("SMB", "AE-2"): 11,
        ("SMB", "AE-3"): 10,
        ("SMB", "AE-4"): 15,
        ("MM", "AE-5"): 4,
        ("MM", "AE-7"): 4,
        ("Enterprise", "AE-8"): 2,
        ("Enterprise", "AE-9"): 2,
        ("Enterprise", "AE-10"): 2,
        ("Strategic", "AE-11"): 3,
    }
    assert not NEW_IDS & {o["account_id"] for o in _read(data / "mock_salesforce_opportunities.csv")}
    assert NEW_IDS & set(_daily_users(data)) == {"A-2056"}  # Cresswater's heavy user, who moved (2026-12-31)


def test_every_smb_ae_has_15_accounts_and_only_violet_has_no_owner(data):
    size = {a["account_id"]: _segment(a["employee_count"]) for a in _read(data / "accounts.csv")}
    covers = {o["owner_id"]: o["segment"] for o in _read(data / "owners.csv")}
    current = [
        (a["account_id"], a["owner_id"])
        for a in _read(data / "owner_assignments.csv")
        if a["role"] == "sales" and not a["end_date"]
    ]
    assert all(covers[owner] == size[aid] for aid, owner in current)  # no AE has an account from another segment
    smb = Counter(owner for aid, owner in current if size[aid] == "SMB")
    assert smb == {"AE-1": 15, "AE-2": 15, "AE-3": 15, "AE-4": 15}
    assert set(size) - {aid for aid, _ in current} == {"A-2013"}  # Violet
    owner = dict(current)
    assert [owner[a] for a in ("A-0003", "A-0004", "A-0007", "A-2002", "A-2003", "A-2004")] == [
        "AE-5",  # Dunlin
        "AE-8",  # Elm
        "AE-6",  # Hazel
        "AE-5",  # Kestrel
        "AE-7",  # Larch
        "AE-9",  # Maple: the old AE-7 (Enterprise) is gone
    ]


def test_the_added_strategic_accounts_do_not_grow(data):
    """Written when growth put an account on the warm outbound list; it no longer does, but the data is unchanged."""
    history = defaultdict(list)
    for s in _read(data / "account_snapshots.csv"):
        history[s["account_id"]].append(int(s["active_people"]))
    new = [a["account_id"] for a in _read(data / "accounts.csv") if a["account_id"] in NEW_IDS]
    strategic = [a["account_id"] for a in _read(data / "accounts.csv") if _segment(a["employee_count"]) == "Strategic"]
    added = set(new) & set(strategic)
    assert len(added) == 3 and all(history[a][-1] <= history[a][0] for a in added)


def test_the_new_accounts_usage_is_varied_and_starts_after_signup(data):
    contacts = {c["contact_id"]: c for c in _read(data / "contacts.csv") if c["account_id"] in NEW_IDS}
    pattern = defaultdict(list)
    for u in _read(data / "usage.csv"):
        if u["contact_id"] in contacts:
            assert contacts[u["contact_id"]]["signup_date"] <= u["date"]
            pattern[u["contact_id"]].append((u["date"], u["words_dictated"]))
    late = {"marco.silva@ellesquay.example", "kai.moreno@fennimore.example", "rosa.lind@greywether.example"}
    today = {cid for cid, c in contacts.items() if c["email"] in late}  # signed up today, and not dictated yet
    assert set(pattern) == set(contacts) - today
    assert len({tuple(p) for p in pattern.values()}) == len(pattern)  # no two people alike


def test_no_existing_id_row_or_plan_moves(data):
    """The accounts, IDs and plans from before the 66 accounts and the extra daily users (counted at e4e0834)."""
    contacts = _read(data / "contacts.csv")
    assert [c["contact_id"] for c in contacts] == [f"C-{n:04d}" for n in range(1, len(contacts) + 1)]
    old, added = contacts[:3956], contacts[3956:]
    assert old[-1]["account_id"] == "A-2019" and not NEW_IDS & {c["account_id"] for c in old}
    assert added[0]["account_id"] == "A-2020"
    assert old[3819]["email"] == "mia.chen@spruce.example"  # C-3820, as named in the demo's review text
    assert _read(data / "owner_assignments.csv")[36]["owner_id"] == "CSM-1"  # Maple's, the last row before
    plan = {p["contact_id"]: p["plan"] for p in _read(data / "contact_plans.csv")}
    first = {c["email"].rpartition("@")[2]: plan[c["contact_id"]] for c in reversed(old)}
    assert (first["acme.example"], first["kestrel.example"]) == ("Growth Full", "Growth Limited")
    assert (first["hazel.example"], first["quince.example"]) == ("Pro", "Pro")


# --- adoption, a bit above the threshold ---------------------------------------------------------------------


def test_the_adoption_examples_sit_a_bit_above_their_thresholds(data):
    enough = {aid: n for aid, n in _daily_users(data).items() if n >= 50}  # 50 is the lowest threshold there is
    assert enough == {
        "A-0001": 82,  # Acme, needs 80
        "A-2001": 64,  # Juniper, 60
        "A-2002": 107,  # Kestrel, 100 (held)
        "A-2003": 151,  # Larch, 140
        "A-2004": 523,  # Maple, 500 (held)
        "A-2005": 838,  # Nettle, 800
        "A-2006": 1046,  # Oak, 1,000
        "A-2007": 1112,  # Pine, 1,000
        "A-2018": 63,  # Aspen, 60 (held)
        "A-2019": 55,  # Bayberry, 52 (held)
    }


def test_the_extra_daily_users_leave_the_90_day_gains_alone(data):
    history = defaultdict(list)
    for s in _read(data / "account_snapshots.csv"):
        history[s["account_id"]].append(int(s["active_people"]))
    gains = {a: history[a][-1] - history[a][0] for a in ("A-0001", *(f"A-200{n}" for n in range(1, 8)))}
    assert list(gains.values()) == [30, 10, 12, 15, 20, 25, 40, 30]
    assert [history[a][-1] - history[a][0] for a in ("A-2018", "A-2019")] == [9, 7]


# --- the 10 requests -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["requests.csv", "enrichment.csv"])
def test_the_ten_requests_are_copies_of_the_twenty(name):
    source = {r["request_id"]: r for r in _read(ALL_20 / name)}
    renumbered = [{**source[old], "request_id": f"T{i:02d}"} for i, old in enumerate(COPIED, start=1) if old in source]
    assert _read(TEN / name) == renumbered


def test_the_eleven_requests_are_the_ten_but_northwind_and_two_more():
    """T01 to T07 as in the ten, 16 days later; T08 is another personal address; Northwind's is gone (2026-12-31)."""
    ten, eleven = _read(TEN / "requests.csv"), _read(ELEVEN / "requests.csv")
    same = ("email", "stated_need", "other_text")
    for old, new in zip([*ten[:7], ten[9]], [*eleven[:7], eleven[8]], strict=True):
        assert [old[k] for k in same] == [new[k] for k in same]
        assert date.fromisoformat(new["received_date"]) - date.fromisoformat(old["received_date"]) == timedelta(16)
    assert [r["request_id"] for r in eleven] == [f"T{n:02}" for n in range(1, 12)]
    t08 = eleven[7]
    assert (t08["email"], t08["company_name"], t08["stated_need"]) == ("abcde12345@gmail.com", "", "SCIM")
    assert [r["company_name"] for r in eleven[8:]] == ["UnknownCo", "Harborline Freight", "Tinfoil Studio"]
    assert max(r["received_date"] for r in eleven) == TODAY
    looked_up = [r["request_id"] for r in _read(ELEVEN / "enrichment.csv")]
    assert looked_up == ["T01", "T02", "T03", "T04", "T05", "T06", "T07"]  # T08 to T11 have no lookup
    text = "".join((ELEVEN / name).read_text() for name in ("requests.csv", "enrichment.csv"))
    assert "orthwind" not in text and "Morgan" not in text and "Lee" not in text


def test_the_eleven_requests_end_as_planned(default):
    out, run = default
    assert "demo/v2_requests_11/requests.csv" in out and "100 accounts, 11 AEs, 4 segments" in out
    inbound = run / "inbound"
    routed = {r["request_id"]: r["owner_id"] for r in _read(inbound / "routed.csv")}
    assert routed == {"T01": "AE-8", "T04": "AE-6", "T06": "AE-9", "T10": "AE-5"}
    small = {r["request_id"]: (r["company"], r["handled_by"]) for r in _read(inbound / "self_serve.csv")}
    assert small == {
        "T03": ("Birch", "sales agent"),
        "T09": ("UnknownCo", "sales agent"),
        "T11": ("Tinfoil Studio", "self-serve"),
    }
    assert [r["request_id"] for r in _read(inbound / "existing_conversations.csv")] == ["T05"]
    assert [r["request_id"] for r in _read(inbound / "customer_requests.csv")] == ["T02"]
    assert [r["request_id"] for r in _read(inbound / "support.csv")] == ["T07"]
    review = {r["request_id"]: r["reason_code"] for r in _read(inbound / "inbound_review.csv")}
    assert review == {"T08": "personal_domain"}
    alerts = {
        a["account_id"] or a["new_company_domain"]: (a["alert_type"], a["owner_id"])
        for a in _read(inbound / "alerts.csv")
    }
    assert alerts == {
        "A-0004": ("stated_need", "AE-8"),
        "A-0007": ("stated_need", "AE-6"),
        "A-2004": ("stated_need", "AE-9"),
        "harborline.example": ("stated_need", "AE-5"),
        "A-2002": ("stated_need", "AE-5"),  # 2027-01-01: Kestrel's AE, who has the open opportunity
        "A-0003": ("customer_request", "CSM-1"),  # 2027-01-01: Dunlin's CSM
    }
    sent_to = {m["request_id"]: m["owner_id"] for m in _read(inbound / "mock_messages.csv")}
    assert sent_to == routed | {"T05": "AE-5", "T02": "CSM-1"}
    assert "5 alert(s) to an AE, 1 to a CSM, 6 mock message(s)" in (run / "commands.log").read_text()
    (maple,) = [a for a in _read(inbound / "alerts.csv") if a["account_id"] == "A-2004"]  # a Closed Won account
    assert maple["reason"] == (
        "expansion request from a Closed Won account, A-2004 (Enterprise): Pricing for 300 more seats on an annual "
        "contract (2026-12-29; T06)"
    )


def test_the_demo_alerts_and_holds_as_planned(default):
    out, run = default
    rows = [(a["alert"], a["account_id"], a["owner_id"]) for a in _read(run / "evaluate" / "alerts.csv")]
    owners = {"A-0001": "AE-1", "A-2001": "AE-2", "A-2003": "AE-7", "A-2005": "AE-9", "A-2006": "AE-11"}
    owners |= {"A-2007": "AE-11", "A-2043": "AE-3", "A-2070": "AE-5", "A-2078": "AE-9"}
    assert rows == [("meaningful_signal", aid, owner) for aid, owner in owners.items()]
    signals = [(r["account_id"], r["signal"], r["alert"]) for r in _read(run / "evaluate" / "signals.csv")]
    assert signals == [
        ("A-0001", "workspaces", "sent"),  # Acme: 2
        ("A-2001", "admin_clicks", "sent"),  # Juniper
        ("A-2002", "workspaces", "held"),  # Kestrel
        ("A-2003", "workspaces", "sent"),  # Larch: 3
        ("A-2004", "workspaces", "held"),  # Maple
        ("A-2005", "admin_clicks", "sent"),  # Nettle
        ("A-2006", "workspaces", "sent"),  # Oak: 4
        ("A-2007", "admin_clicks", "sent"),  # Pine: both, in one alert
        ("A-2007", "workspaces", "sent"),
        ("A-2018", "adoption_spread", "held"),  # Aspen
        ("A-2019", "adoption_spread", "held"),  # Bayberry
        ("A-2043", "adoption_spread", "sent"),  # Cobbleton: one example of each of the three (2026-12-31)
        ("A-2070", "champion_move", "sent"),  # Castlereigh
        ("A-2078", "usage_dip", "sent"),  # Brantmoor
    ]
    held = {r["account_id"]: r["held_because"] for r in _read(run / "evaluate" / "signals.csv") if r["held_because"]}
    assert held == {
        "A-2002": "open opportunity",
        "A-2004": "Enterprise customer",
        "A-2018": "closed lost recently: 2026-12-17, Budget",
        "A-2019": "closed lost recently: 2026-11-01, Timing",
    }
    assert out.count(f"All {CHECK_COUNT} checks passed.") == 1


def test_two_high_fit_signups_alert_today_and_two_stay_quiet(default):
    out, run = default
    columns = ("owner_id", "segment", "account_id", "triggers", "signup_date")
    assert [tuple(r[c] for c in columns) for r in _read(run / "high_fit" / "high_fit_alerts.csv")] == [
        ("AE-2", "SMB", "A-2027", "new_workspace", TODAY),  # Fennimore
        ("AE-8", "Enterprise", "A-2079", "high_fit_contact", TODAY),  # Ellesquay
    ]
    assert {r["account_id"]: r["reason"] for r in _read(run / "high_fit" / "not_alerted.csv")} == {
        "A-1001": "small_org",  # a Head of Operations, but 18 employees
        "A-2082": "upper_market_contacts_only",  # Greywether
    }
    flat = " ".join(out.split("== 4.")[1].split("== 5.")[0].split())
    assert "Ellesquay Airlines (A-2079, Enterprise" in flat and "Chief Information Officer" in flat
    assert "There is no list to work through." in flat


def test_the_demo_never_says_warm_outbound_or_list(default):
    out, _ = default
    for word in ("warm outbound", "growth list", "batch list", "weekly", "left off"):
        assert word not in out.casefold(), word


def test_the_full_alert_is_pines_with_a_step_for_both_signals(default, tmp_path, capsys):
    out, run = default
    part = out.split("as its AE would read it")[1].split("Held, not sent")[0]
    flat = " ".join(part.split())
    assert "Account Pine Systems (A-2007, Strategic)" in flat and "Brantmoor" not in part
    assert re.findall(r"^    Signal +(\S+)$", part, flags=re.M) == ["admin_clicks", "workspaces"]
    assert f"clicked SCIM on {TODAY}; no Talk to Sales request since" in flat  # the click is today
    step = flat.split("Next step suggested: ")[1]
    assert "the feature they clicked" in step and "the other workspace" in step and "one Enterprise walkthrough" in step
    assert "Brantmoor Grocers" in out.split("Alerts for AEs")[1].split("as its AE would read it")[0]  # the table
    # Brantmoor's own step is unchanged: ask first if the drop was planned
    show.main(["signal-example", "--evaluate", str(run / "evaluate"), "--account", "Brantmoor Grocers"])
    dip = " ".join(capsys.readouterr().out.split())
    assert "ask the admin first if the drop was planned" in dip and "usage reporting by person" in dip


def test_a_live_version_would_alert_on_the_day(default):
    part = " ".join(default[0].split("Alerts for AEs")[1].split("as its AE would read it")[0].split())
    assert "A live version would alert on the day of the signal. This run shows signals from the last 14 days." in part


def test_the_held_accounts_are_spreading_and_nobody_signed_up_today(data):
    """Aspen and Bayberry: no clicks, and 3+ people outside the first workspace in the last 14 days. They come after
    every existing contact and workspace, so no ID moves."""
    contacts, spaces = _read(data / "contacts.csv"), _read(data / "workspaces.csv")
    account = {c["contact_id"]: c["account_id"] for c in contacts}
    assert not {"A-2018", "A-2019"} & {account[c["contact_id"]] for c in _read(data / "click_events.csv")}
    signup = {c["contact_id"]: date.fromisoformat(c["signup_date"]) for c in contacts}
    late = [w for w in spaces if w["account_id"] in ("A-2018", "A-2019") and w["workspace_name"] != "Main"]
    for aid in ("A-2018", "A-2019"):
        mine = [signup[w["contact_id"]] for w in late if w["account_id"] == aid]
        assert len(mine) >= 3 and all(AS_OF - timedelta(days=13) <= day < AS_OF for day in mine)
    assert [w["contact_id"] for w in late] == [c["contact_id"] for c in contacts[-len(late) :]]
    numbers = sorted({w["workspace_id"] for w in spaces})
    assert {w["workspace_id"] for w in late} == set(numbers[-len({w["workspace_id"] for w in late}) :])


def test_no_held_alert_is_for_clicks(default):
    held = default[0].split("Held, not sent")[1].split("Bayberry's account owner")[0]
    assert "admin_clicks" not in held and held.count("adoption_spread") == 2


def test_the_demo_runs_on_its_own_date(default):
    """A config copy in the run folder; config.yaml keeps 2026-12-15 for the base tests and CI."""
    out, run = default
    repo, copy = (yaml.safe_load(p.read_text()) for p in (REPO_CONFIG, run / "config.yaml"))
    assert str(repo["v2"]["as_of"]) == "2026-12-15" and str(copy["v2"]["as_of"]) == TODAY
    repo["v2"]["as_of"] = copy["v2"]["as_of"]
    assert repo == copy  # nothing else changed
    reseg = yaml.safe_load((run / "reseg" / "config.yaml").read_text())
    assert str(reseg["v2"]["as_of"]) == TODAY
    assert {a["as_of"] for name in (".", "reseg") for a in _read(run / name / "evaluate" / "alerts.csv")} == {TODAY}
    assert max(u["date"] for u in _read(run / "data" / "usage.csv")) == TODAY
    assert f"synthetic data as of {TODAY}" in out and f"This run plays one day, {TODAY}, as today" in out


def test_no_date_on_screen_is_after_today(default):
    dates = set(re.findall(r"\b20\d\d-\d\d-\d\d\b", default[0]))
    assert max(dates) == TODAY  # Kestrel's expected close (2027-01-29) is in its message and saved file, not on screen


def test_other_is_shown_with_its_text_in_both_tables(default):
    out, _ = default
    asked = out.split("Where every request went:")[1].split("11 requests:")[0]
    given = out.split("What came with each request:")[1].split("Looked up (synthetic")[0]
    for rid, text in (
        ("T06", "Pricing for 300 more seats on an annual contract"),
        ("T07", "Following up on support ticket 4821 I submitted three weeks ago; dictation stops in our IDE"),
        ("T11", "Want to see how it works for our team"),
    ):
        for part in (asked, given):
            row = re.search(rf"^  {rid} .*?(?=^  T\d\d |\Z)", part, flags=re.M | re.S).group()
            left = [word for word in text.split() if word not in row]
            assert not left, (rid, left, row)
    assert "nothing else" not in given and max(len(line) for line in out.splitlines()) <= 120


def test_hazels_click_came_before_its_request_so_it_gets_only_the_stated_need_alert(default):
    _, run = default
    contact = {c["contact_id"]: c["account_id"] for c in _read(run / "data" / "contacts.csv")}
    clicks = [c["date"] for c in _read(run / "data" / "click_events.csv") if contact[c["contact_id"]] == "A-0007"]
    asked = [r["received_date"] for r in _read(ELEVEN / "requests.csv") if r["email"].endswith("@hazel.example")]
    assert len(clicks) == len(asked) == 1 and clicks[0] < asked[0]
    assert "A-0007" not in {r["account_id"] for r in _read(run / "evaluate" / "signals.csv")}
    assert "A-0007" in {a["account_id"] for a in _read(run / "inbound" / "alerts.csv")}


def test_the_near_misses_make_no_signal(default):
    """A click by a member (Farrowmere), 14 days ago (Calderwick) or on another feature (Pallisport), and a second
    workspace with 2 active people (Elstead)."""
    _, run = default
    contact = {c["contact_id"]: c["account_id"] for c in _read(run / "data" / "contacts.csv")}
    clicked = {contact[c["contact_id"]] for c in _read(run / "data" / "click_events.csv")}
    spaces = {w["workspace_id"] for w in _read(run / "data" / "workspaces.csv") if w["account_id"] == "A-2058"}
    near = {"A-2074", "A-2077", "A-2081"}
    assert near <= clicked and len(spaces) == 2
    assert not (near | {"A-2058"}) & {r["account_id"] for r in _read(run / "evaluate" / "signals.csv")}


def test_a_missing_requests_folder_stops_before_anything_is_written(tmp_path):
    env = _demo_env(tmp_path, DEMO_REQUESTS=str(tmp_path / "nowhere"))
    done = subprocess.run(["bash", str(ROOT / "demo_v2.sh")], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "requests.csv is missing" in done.stderr
    assert not (tmp_path / "runs").exists()


# --- short mode and color ------------------------------------------------------------------------------------


def _saved_text(run: Path) -> str:
    return "".join(p.read_text() for p in run.rglob("*") if p.is_file())


def test_short_mode_with_color_is_the_plain_text_plus_codes(tmp_path):
    """DEMO_COLOR=1 with the output piped: colored headings and PASS lines, the same text, plain saved files."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    plain, _ = _demo(tmp_path / "a", short=True)  # a pipe, not a terminal: no color
    colored, run = _demo(tmp_path / "b", short=True, DEMO_COLOR="1", NO_COLOR="1")  # forced, even with NO_COLOR
    assert "\033" not in plain

    def same(text: str) -> list[str]:  # the run folder differs, and so does where its line wraps
        return [line for line in text.splitlines() if "demo-v2-" not in line]

    assert same(CODE.sub("", colored)) == same(plain)
    assert max(len(CODE.sub("", line)) for line in colored.splitlines()) <= 120
    assert max(len(line) for line in plain.splitlines()) <= 120
    assert "\033" not in _saved_text(run) and "PASS 1." in (run / "checks.txt").read_text()
    for text in (
        _on(BLUE, "== 5. Quality checks on the outputs"),
        _on("1", "Asked about"),
        _on(CYAN, "Why you"),
        _on(GREEN, "stated-need alert"),
        _on(GREEN, "CSM alert"),
        _on(AMBER, "no alert"),
        _on(GREEN, "Alerts for AEs (mock: written to a local file, not sent):"),
        _on(AMBER, "open opportunity"),
        _on(MAGENTA, "Sent to RevOps for review:"),
        _on(MAGENTA, "personal_domain"),
        _on(GREEN, "PASS") + " 18.",
        _on(GREEN, f"All {CHECK_COUNT} checks passed."),
    ):
        assert text in colored, text


def test_short_mode_shows_two_messages_as_label_and_value_lists(tmp_path):
    out, run = _demo(tmp_path, short=True)
    part = out.split("two examples")[1].split("  The full message")[0]
    blocks = part.strip().split("\n\n")[1:]
    assert [re.search(r"request (T\d\d) from", b).group(1) for b in blocks] == ["T01", "T10"]
    for block in blocks:
        labels = re.findall(r"^    (\S.*?)  ", block, flags=re.M)
        assert labels == ["To", "Why you", "Need", "Requester", "Company", "Usage", "Last closed lost"]
        # every value, and every wrapped line, starts in the same column
        assert {len(line) - len(line[22:].lstrip()) for line in block.splitlines()[1:]} == {22}
    assert "Form answers" not in part
    messages = {m["request_id"]: m["message"] for m in _read(run / "inbound" / "mock_messages.csv")}
    assert len(messages) == 6 and all("\nForm answers: " in m for m in messages.values())  # the full text is saved


def _in_a_terminal(env: dict[str, str]) -> str:
    """Run the demo with its output on a pseudo-terminal, as in a real one."""
    main_end, terminal = pty.openpty()
    child = subprocess.Popen(["bash", str(ROOT / "demo_v2.sh")], env=env, stdout=terminal, stderr=terminal)
    os.close(terminal)
    chunks = []
    try:
        while chunk := os.read(main_end, 65536):
            chunks.append(chunk)
    except OSError:  # Linux reports the closed terminal as an error
        pass
    os.close(main_end)
    out = b"".join(chunks).decode().replace("\r\n", "\n")
    assert child.wait(timeout=60) == 0, out
    return out


def _contrast_on_black(code: int) -> float:
    """WCAG contrast of a 256-color cube code (16 to 231) against black."""
    steps = (0, 95, 135, 175, 215, 255)
    n = code - 16
    red, green, blue = (((steps[i] / 255 + 0.055) / 1.055) ** 2.4 if i else 0 for i in (n // 36, n // 6 % 6, n % 6))
    return (0.2126 * red + 0.7152 * green + 0.0722 * blue + 0.05) / 0.05


def test_every_color_is_readable_on_a_dark_terminal():
    used = set(re.findall(r"38;5;(\d+)", (ROOT / "demo_v2.sh").read_text() + " ".join(color.CODES.values())))
    assert len(used) == 6  # blue, green, amber, magenta, red and cyan: the script and color.py agree
    assert {c for c in used if _contrast_on_black(int(c)) < 7} == set()


def test_a_real_terminal_gets_color_and_no_color_turns_it_off(tmp_path):
    for name, more in (("on", {}), ("off", {"NO_COLOR": "1"}), ("forced_off", {"DEMO_COLOR": "0"})):
        (tmp_path / name).mkdir()
        out = _in_a_terminal(_demo_env(tmp_path / name, short=True, TERM="xterm-256color", **more))
        assert "== 5. Quality checks" in out and f"All {CHECK_COUNT} checks passed." in out
        if name == "on":
            assert _on(BLUE, "== 5. Quality checks on the outputs") in out and _on(GREEN, "PASS") + " 1." in out
            assert _on(GREEN, "stated-need alert") in out
        else:
            assert "\033" not in out, name


def test_a_failed_check_is_red_and_saved_plain(tmp_path):
    fake = tmp_path / "python"
    fake.write_text(
        '#!/bin/sh\nif [ "$2" = pql_scorer.v2.checks ]; then\n'
        '  echo "FAIL 1. made to fail"; echo "  - why"; echo "1 check(s) failed: 1."; exit 1\nfi\n'
        f'exec "{sys.executable}" "$@"\n'
    )
    fake.chmod(0o755)
    env = _demo_env(tmp_path, short=True, DEMO_COLOR="1", PY=str(fake))
    done = subprocess.run(["bash", str(ROOT / "demo_v2.sh")], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1
    assert _on(RED, "FAIL") + " 1. made to fail" in done.stdout and _on(RED, "1 check(s) failed: 1.") in done.stdout
    (run,) = (tmp_path / "runs").iterdir()
    assert (run / "checks.txt").read_text().startswith("FAIL 1. made to fail\n  - why\n")


def test_a_bad_color_value_stops_before_anything_is_written(tmp_path):
    env = _demo_env(tmp_path, DEMO_COLOR="yes")
    done = subprocess.run(["bash", str(ROOT / "demo_v2.sh")], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 2 and "DEMO_COLOR must be 1 or 0" in done.stderr
    assert not (tmp_path / "runs").exists()


def test_tables_have_the_same_layout_with_and_without_color(tmp_path, monkeypatch, capsys):
    path = tmp_path / "t.csv"
    with path.open("w", newline="") as f:
        csv.writer(f).writerows([["a", "why"], ["x", "a long reason that has to wrap more than once"], ["y", ""]])
    printed = {}
    for value in ("0", "1"):
        monkeypatch.setenv("DEMO_COLOR", value)
        show.main(["--max-width", "30", "table", str(path), "--labels", "A,Why", "--color", "Why=revops"])
        printed[value] = capsys.readouterr().out
    assert "\033" not in printed["0"] and _on("1", "Why") in printed["1"]
    assert color.ANSI.sub("", printed["1"]) == printed["0"]


# --- The presentation (2026-12-31, later): paced in a terminal, unattended anywhere else ----------------------


def _present(tmp_path: Path, answer: bytes, columns: int = 120, **more: str) -> tuple[str, int]:
    """Run the demo with a terminal on input and output, giving ``answer`` at each prompt: (output, prompts)."""
    env = _demo_env(tmp_path, **more)
    if "DEMO_PAUSE" not in more:
        del env["DEMO_PAUSE"]
    if "CI" not in more:
        env.pop("CI", None)
    main_end, terminal = pty.openpty()
    fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("HHHH", 40, columns, 0, 0))
    child = subprocess.Popen(
        ["bash", str(ROOT / "demo_v2.sh")], env=env, stdin=terminal, stdout=terminal, stderr=terminal
    )
    os.close(terminal)
    out, prompts = b"", 0
    try:
        while chunk := os.read(main_end, 65536):
            out += chunk
            if re.search(rb"\[Enter: [^\]]*\] $", out):
                prompts += 1
                os.write(main_end, answer)
    except OSError:  # Linux reports the closed terminal as an error
        pass
    os.close(main_end)
    text = out.decode().replace("\r\n", "\n")
    assert child.wait(timeout=60) == 0, text
    return text, prompts


def test_a_terminal_waits_for_enter_and_each_part_fits_a_screen(tmp_path):
    out, prompts = _present(tmp_path, b"\n", DEMO_COLOR="0")
    assert re.findall(r"\[Enter: (.*)\]", out) == [
        "step 1",
        "step 2",
        "small orgs",
        "what came with each request",
        "what was looked up",
        "worked messages",
        "next message, Harborline Freight",
        "requests that went elsewhere",
        "step 3",
        "the alerts",
        "one alert in full, Pine Systems",
        "the held alerts",
        "step 4",
        "today's alerts",
        "a sign-up that stays quiet",
        "step 5",
    ]
    assert prompts == 16 and _pauses(tmp_path) == []  # Enter, not a timer
    parts = re.split(r"\[Enter: .*\]", out)
    assert max(part.count("\n") for part in parts[:-1]) <= 36
    assert max(len(line) for line in out.splitlines()) <= 120
    assert f"All {CHECK_COUNT} checks passed." in out and "the tables read best at" not in out


def test_ctrl_d_shows_the_rest_without_stopping(tmp_path):
    out, prompts = _present(tmp_path, b"\x04", DEMO_COLOR="0")
    assert prompts == 1 and f"All {CHECK_COUNT} checks passed." in out


@pytest.mark.parametrize("more", [{"CI": "true"}, {"DEMO_PAUSE": "0"}], ids=["ci", "timed"])
def test_ci_or_a_timed_pause_never_waits_even_in_a_terminal(tmp_path, more):
    out, prompts = _present(tmp_path, b"\n", **more)
    assert prompts == 0 and "[Enter:" not in out and f"All {CHECK_COUNT} checks passed." in out


def test_a_narrow_terminal_is_told_so(tmp_path):
    out, _ = _present(tmp_path, b"\x04", columns=80, DEMO_COLOR="0")
    assert "This terminal is 80 columns wide; the tables read best at 120 or more" in " ".join(out.split())


def test_piped_output_never_waits_and_fits_120_columns(default):
    out, _ = default
    assert "[Enter:" not in out and max(len(line) for line in out.splitlines()) <= 120


def test_every_request_has_one_line_in_the_outcome_summary(default):
    out, _ = default
    part = out.split("Where every request went:")[1].split("Small orgs:")[0]
    assert re.findall(r"^  (T\d\d) ", part, flags=re.M) == [f"T{n:02}" for n in range(1, 12)]
    goes_to = {
        "T01": "AE-8",
        "T02": "CSM-1 (CSM)",
        "T03": "Sales agent",
        "T04": "AE-6",
        "T05": "AE-5",
        "T06": "AE-9",
        "T07": "Support",
        "T08": "RevOps review",
        "T09": "Sales agent",
        "T10": "AE-5",
        "T11": "Self-serve",
    }
    for rid, where in goes_to.items():
        (line,) = re.findall(rf"^  {rid} .*$", part, flags=re.M)
        assert f"  {where}  " in line, line
        alert = "stated-need alert" if rid in ("T01", "T04", "T05", "T06", "T10") else "no alert"
        assert line.endswith("CSM alert" if rid == "T02" else alert), line
    assert (
        "11 requests: 5 to an AE; 1 to the CSM; 3 from small orgs, to no rep; "
        "1 to Support; 1 to RevOps. 6 of them made an alert: 5 to an AE, 1 to a CSM." in " ".join(part.split())
    )


def test_the_requests_that_went_elsewhere_show_their_type_and_alert(default):
    part = default[0].split("Sent to the CSM")[1].split("== 3.")[0]
    assert part.startswith(" (a customer's request that isn't an expansion; the CSM gets an alert):\n")
    assert part.count("Request type") == 3  # the CSM's, Support's and RevOps' tables
    # T05 (an open opportunity) went to its AE, with an alert, so it isn't here (2027-01-01, the user's rule)
    assert re.findall(r"^  (T\d\d) ", part, flags=re.M) == ["T02", "T07", "T08"]
    assert "Kestrel" not in part and "AE-5" not in part
    for row in (
        r"T02 +Dunlin Holdings +Security feature request +CSM-1 \(CSM\) .* CSM alert",
        r"T07 +Support +Tom Baker .*",
        r"T08 +Security feature request +abcde12345@gmail.com +personal_domain .*",
    ):
        assert re.search(rf"^  {row}$", part, flags=re.M), (row, part)


def test_the_worked_messages_show_every_line_of_the_saved_ones(default):
    out, run = default
    part = out.split("Mock messages (email + Slack, not sent)")[1].split("The full message for every")[0]
    shown = " ".join(part.split())
    saved = {m["request_id"]: m["message"].split("\n") for m in _read(run / "inbound" / "mock_messages.csv")}
    assert shown.index("request T01") < shown.index("request T10")
    assert "request T06" not in shown  # Maple isn't featured
    for rid in ("T01", "T10"):
        for line in saved[rid][1:]:
            label, _, value = line.partition(": ")
            assert f"{label} {' '.join(value.split())}" in shown, line


def test_a_closed_won_hold_does_not_read_as_a_segment(default):
    """The screen says "Closed Won deal"; the saved files keep their label (2026-12-31)."""
    out, run = default
    flat = " ".join(out.split())
    held = out.split("Held, not sent")[1].split("== 4.")[0]
    assert re.search(r"^  Enterprise  Maple Finance +AE-9 +workspaces +Closed Won deal$", held, flags=re.M)
    assert "any account with one in its history, in any segment. A paid self-serve plan alone doesn't hold" in flat
    assert re.search(r"CSM-1 \(CSM\) +account with a Closed Won deal +CSM alert\n +\(2025-06-19\); not an", out)
    # left: only the line that explains the saved files' label
    assert flat.count("Enterprise customer") == 1
    assert 'any account with a Closed Won deal an "Enterprise customer", whatever its segment' in flat
    signals = {r["account_id"]: r["held_because"] for r in _read(run / "evaluate" / "signals.csv")}
    assert signals["A-2004"] == "Enterprise customer"
    assert "an Enterprise customer" in (run / "checks.txt").read_text()


def test_the_demo_uses_the_decks_words(default):
    """2026-12-31, the user's deck: CSM, and a hyphen in high-intent and high-fit, on screen and in the saved files."""
    out, run = default
    saved = "".join(p.read_text() for p in run.rglob("*") if p.is_file() and p.parent.name != "data")
    for text in (out, saved):
        flat = " ".join(text.split()).casefold()
        for word in ("customer engagement", "high" + " intent", "high" + " fit"):
            assert word not in flat, word
    assert "CSM-1 (CSM)" in out and "High-intent signals" in out and "High-fit signals" in out


def test_the_demo_claims_no_form_and_no_opportunity(default):
    out, run = default
    flat = " ".join(out.split())
    assert "Examples of accounts that came in through Talk to Sales" in flat
    assert "The form and its workflow are in the deck, not built here." in flat
    assert "first page" not in flat and "later page" not in flat and "proposed form" not in flat.casefold()
    assert "These signals are alerts only: no opportunity is created unless the rep accepts" in flat
    assert "Creating opportunities is in the deck, not built here" in flat
    assert not [p.name for p in run.rglob("*opportunit*") if p.parent.name != "data"]


def test_the_demo_explains_bayberrys_longer_pause_and_the_title_list(default):
    """Bayberry was lost 60 days ago, past the 30-day default: the screen must say why it is still held."""
    flat = " ".join(default[0].split())
    line = "Bayberry's account owner set a 90-day pause and a manager approved it (mock data)."
    assert f"{line} Without approval, the segment's 30 days applies." in flat
    assert flat.index("Held, not sent") < flat.index(line) < flat.index("4. High-fit signals")
    titles = "chief, VP, vice president, SVP, EVP, CEO, CFO, CIO, CISO, COO, CRO, CTO, head, director, IT, procurement"
    assert f"High-fit contact: a title with {titles} or security (a placeholder)." in flat
