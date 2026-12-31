"""The v2 demo as shown (2026-12-31): 100 accounts, 10 requests, adoption a bit above the threshold, and color.

Expected values are written out by hand. The tests on all 20 requests are in ``test_v2_checks.py``.
"""

from __future__ import annotations

import csv
import os
import pty
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

import pytest
from test_v2_checks import CHECK_COUNT, REPO_CONFIG, ROOT, _demo, _demo_env, _read

from pql_scorer.cli import main
from pql_scorer.v2 import color, show

ALL_20 = ROOT / "demo" / "v2_requests"
TEN = ROOT / "demo" / "v2_requests_10"
COPIED = ("D01", "D03", "D04", "D05", "D06", "D09", "D12", "D13", "D15", "D16")  # T01 to T10, in this order
AS_OF = date(2026, 12, 15)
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
def ten(tmp_path_factory):
    """The default demo: (output, run folder)."""
    return _demo(tmp_path_factory.mktemp("ten"))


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
        ("Enterprise", "AE-8"): 3,
        ("Enterprise", "AE-9"): 3,
        ("Strategic", "AE-10"): 1,
        ("Strategic", "AE-11"): 2,
    }
    assert not NEW_IDS & {o["account_id"] for o in _read(data / "mock_salesforce_opportunities.csv")}
    assert not NEW_IDS & set(_daily_users(data))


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
    """Strategic has no size minimum for the warm outbound list, so any growth would list them."""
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
    assert set(pattern) == set(contacts)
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


def test_the_ten_requests_end_as_planned(ten):
    out, run = ten
    assert "demo/v2_requests_10/requests.csv" in out and "100 accounts, 11 AEs, 4 segments" in out
    inbound = run / "inbound"
    routed = {r["request_id"]: r["owner_id"] for r in _read(inbound / "routed.csv")}
    assert routed == {"T01": "AE-8", "T03": "AE-2", "T04": "AE-6", "T06": "AE-9", "T10": "AE-1"}
    assert [r["request_id"] for r in _read(inbound / "existing_conversations.csv")] == ["T05"]
    assert [r["request_id"] for r in _read(inbound / "customer_requests.csv")] == ["T02"]
    assert [r["request_id"] for r in _read(inbound / "support.csv")] == ["T07"]
    review = {r["request_id"]: r["reason_code"] for r in _read(inbound / "inbound_review.csv")}
    assert review == {"T08": "personal_domain", "T09": "ambiguous_domain"}
    alerts = {a["account_id"] or a["new_company_domain"]: a["owner_id"] for a in _read(inbound / "alerts.csv")}
    assert alerts == {"A-0004": "AE-8", "A-0002": "AE-2", "A-0007": "AE-6", "unknownco.example": "AE-1"}


def test_the_ten_request_demo_alerts_holds_and_lists_as_planned(ten):
    out, run = ten
    adoption = {a["account_id"] for a in _read(run / "evaluate" / "alerts.csv")}
    assert adoption == {"A-0001", "A-2001", "A-2003", "A-2005", "A-2006", "A-2007"}
    review = _read(run / "evaluate" / "review_queue.csv")
    held = {r["subject"] for r in review if r["reason_code"] == "adoption_alert_held"}
    assert held == {"A-2002", "A-2004", "A-2018", "A-2019"}
    listed = [(r["owner_id"], r["account_id"]) for r in _read(run / "growth" / "growth_list.csv")]
    assert listed == [
        ("AE-1", "A-2020"),
        ("AE-2", "A-2027"),
        ("AE-3", "A-2031"),
        ("AE-5", "A-2069"),
        ("AE-6", "A-2009"),  # Rowan stays first
        ("AE-6", "A-2008"),  # Quince: its request isn't among the 10
        ("AE-6", "A-2016"),
        ("AE-6", "A-2017"),
        ("AE-6", "A-2011"),
        ("AE-6", "A-2010"),
        ("AE-7", "A-2071"),
    ]
    assert out.count(f"All {CHECK_COUNT} checks passed.") == 1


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
        _on("1", "Stated need"),
        _on(CYAN, "Why you"),
        _on(GREEN, "stated-need alert"),
        _on(AMBER, "no alert"),
        _on(GREEN, "Adoption alerts sent:"),
        _on(AMBER, "open opportunity"),
        _on(MAGENTA, "Sent to RevOps for review:"),
        _on(MAGENTA, "personal_domain"),
        _on(GREEN, "PASS") + " 18.",
        _on(GREEN, f"All {CHECK_COUNT} checks passed."),
    ):
        assert text in colored, text


def test_short_mode_shows_three_messages_as_label_and_value_lists(tmp_path):
    out, run = _demo(tmp_path, short=True)
    part = out.split("three examples")[1].split("  The full message")[0]
    blocks = part.strip().split("\n\n")[1:]
    assert [re.search(r"request (T\d\d) from", b).group(1) for b in blocks] == ["T01", "T10", "T06"]
    for block in blocks:
        labels = re.findall(r"^    (\S.*?)  ", block, flags=re.M)
        assert labels == ["To", "Why you", "Need", "Requester", "Company", "Usage", "Last closed lost"]
        # every value, and every wrapped line, starts in the same column
        assert {len(line) - len(line[22:].lstrip()) for line in block.splitlines()[1:]} == {22}
    assert "Form answers" not in part
    messages = {m["request_id"]: m["message"] for m in _read(run / "inbound" / "mock_messages.csv")}
    assert len(messages) == 5 and all("\nForm answers: " in m for m in messages.values())  # the full text is saved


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
