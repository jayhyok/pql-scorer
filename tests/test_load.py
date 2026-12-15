import logging
from datetime import date

import pytest
from conftest import raw_config, user

from pql_scorer import generate as gen
from pql_scorer.config import parse_config
from pql_scorer.load import DataError, canonical_domain, email_domain, load

ACME = ("acme.example", "Acme", 200, "Software", "false")


# --- domain helpers --------------------------------------------------------


@pytest.mark.parametrize(
    ("email", "domain"),
    [
        ("bob@acme.example", "acme.example"),
        ("  Bob@Acme.EXAMPLE ", "acme.example"),
        ("odd@name@acme.example", "acme.example"),
        ("no-at-sign", None),
        ("@acme.example", None),
        ("bob@", None),
    ],
)
def test_email_domain(email, domain):
    assert email_domain(email) == domain


def test_canonical_domain(config):
    assert canonical_domain("AcmeIO.EXAMPLE", config) == "acme.example"
    assert canonical_domain("acme.example", config) == "acme.example"
    assert canonical_domain("GMAIL.com", config) is None


# --- rollup ----------------------------------------------------------------


def test_mixed_case_emails_roll_up_together(write_data, config):
    data = load(write_data([ACME], [user("u1", "bob@acme.example"), user("u2", "Ann@ACME.example")]), config)
    assert list(data.accounts) == ["acme.example"]
    assert data.accounts["acme.example"].user_ids == ["u1", "u2"]


def test_personal_domain_users_and_their_events_are_dropped(write_data, config):
    users = [user("u1", "bob@acme.example"), user("u2", "someone@Gmail.com"), user("u3", "x@outlook.com")]
    data = load(write_data([ACME], users), config)
    assert [u.user_id for u in data.users] == ["u1"]
    assert {e.user_id for e in data.events} == {"u1"}
    assert data.personal_users_skipped == 2


def test_alias_users_roll_up_to_the_main_account(write_data, config):
    users = [user("u1", "bob@acme.example"), user("u2", "ann@acmeio.example"), user("u3", "cy@ACMEIO.EXAMPLE")]
    data = load(write_data([ACME], users), config)
    account = data.accounts["acme.example"]
    assert list(data.accounts) == ["acme.example"]
    assert account.user_ids == ["u1", "u2", "u3"]
    assert account.domains == ["acme.example", "acmeio.example"]
    assert {u.account_domain for u in data.users} == {"acme.example"}
    assert {e.account_domain for e in data.events} == {"acme.example"}


def test_alias_only_users_still_get_the_main_account_details(write_data, config):
    data = load(write_data([ACME], [user("u1", "ann@acmeio.example")]), config)
    account = data.accounts["acme.example"]
    assert (account.company_name, account.employee_count, account.in_accounts_csv) == ("Acme", 200, True)
    assert account.domains == ["acme.example", "acmeio.example"]


def test_open_opportunity_on_alias_row_flags_the_merged_account(write_data, config, caplog):
    accounts = [ACME, ("acmeio.example", "Acme IO", 5, "Software", "true")]
    with caplog.at_level(logging.WARNING):
        data = load(write_data(accounts, [user("u1", "bob@acme.example")]), config)
    account = data.accounts["acme.example"]
    assert account.has_open_opportunity is True
    # The main domain's own row wins for name and size.
    assert (account.company_name, account.employee_count) == ("Acme", 200)
    assert account.domains == ["acme.example", "acmeio.example"]
    assert "merged 2 rows into acme.example" in caplog.text


def test_alias_row_alone_is_used_when_main_domain_has_no_row(write_data, config):
    accounts = [("ACMEio.example", "Acme IO", 5, "Software", "false")]
    data = load(write_data(accounts, [user("u1", "bob@acme.example")]), config)
    account = data.accounts["acme.example"]
    assert (account.company_name, account.employee_count, account.in_accounts_csv) == ("Acme IO", 5, True)


def test_duplicate_account_rows_merge_with_any_open_opportunity(write_data, config):
    accounts = [ACME, ("Acme.example ", "Acme Again", 300, "Software", "TRUE")]
    data = load(write_data(accounts, [user("u1", "bob@acme.example")]), config)
    account = data.accounts["acme.example"]
    assert account.has_open_opportunity is True
    assert account.company_name == "Acme"


def test_domain_without_accounts_row_is_kept_with_unknown_size(write_data, config):
    data = load(write_data([ACME], [user("u1", "pat@newco.example")]), config)
    account = data.accounts["newco.example"]
    assert account.company_name == "newco.example"
    assert account.employee_count is None
    assert account.industry is None
    assert account.has_open_opportunity is False
    assert account.in_accounts_csv is False
    assert account.domains == ["newco.example"]


def test_accounts_without_users_are_dropped(write_data, config):
    accounts = [ACME, ("quiet.example", "Quiet", 50, "Legal", "false")]
    data = load(write_data(accounts, [user("u1", "bob@acme.example")]), config)
    assert list(data.accounts) == ["acme.example"]


def test_personal_domain_row_in_accounts_csv_is_skipped(write_data, config, caplog):
    accounts = [ACME, ("gmail.com", "Gmail", 1, "Other", "false")]
    with caplog.at_level(logging.WARNING):
        data = load(write_data(accounts, [user("u1", "bob@acme.example")]), config)
    assert list(data.accounts) == ["acme.example"]
    assert "gmail.com, it is a personal domain" in caplog.text


def test_user_with_unusable_email_is_skipped(write_data, config, caplog):
    with caplog.at_level(logging.WARNING):
        data = load(write_data([ACME], [user("u1", "bob@acme.example"), user("u2", "not-an-email")]), config)
    assert [u.user_id for u in data.users] == ["u1"]
    assert "u2" in caplog.text


def test_events_for_unknown_users_are_skipped_with_warning(write_data, config, caplog):
    events = [("u1", "2026-12-01", 500, 1, 0, 0, 0), ("ghost", "2026-12-01", 500, 1, 0, 0, 0)]
    with caplog.at_level(logging.WARNING):
        data = load(write_data([ACME], [user("u1", "bob@acme.example")], events), config)
    assert [e.user_id for e in data.events] == ["u1"]
    assert "ghost" in caplog.text


def test_values_are_parsed(write_data, config):
    events = [("u1", "2026-11-30", 1234, 3, 2, 1, 4)]
    data = load(write_data([ACME], [user("u1", "bob@acme.example", plan=" Pro ")], events), config)
    (u,) = data.users
    (e,) = data.events
    assert (u.plan, u.signup_date, u.last_active_date) == ("pro", date(2026, 1, 1), date(2026, 12, 1))
    assert (e.date, e.words_dictated, e.apps_used) == (date(2026, 11, 30), 1234, 3)
    assert (e.snippets_used, e.dictionary_words_added, e.command_mode_used) == (2, 1, 4)


def test_without_aliases_alias_domain_is_its_own_account(write_data):
    config = parse_config(raw_config(domain_aliases={}))
    data = load(write_data([ACME], [user("u1", "bob@acme.example"), user("u2", "ann@acmeio.example")]), config)
    assert sorted(data.accounts) == ["acme.example", "acmeio.example"]


# --- bad input files -------------------------------------------------------


def test_missing_file(tmp_path, config):
    with pytest.raises(DataError, match="Input file not found"):
        load(tmp_path, config)


def test_missing_column(write_data, config):
    folder = write_data([ACME], [user("u1", "bob@acme.example")])
    (folder / "events.csv").write_text("user_id,date,words_dictated,apps_used\nu1,2026-12-01,10,1\n")
    with pytest.raises(DataError, match="events.csv: missing column.*snippets_used"):
        load(folder, config)


@pytest.mark.parametrize(
    ("users", "accounts", "events", "message"),
    [
        ([("u1", "bob@acme.example", "2026-13-01", "free", "2026-12-01")], [ACME], None, "line 2: signup_date"),
        ([user("u1", "bob@acme.example", plan="enterprise")], [ACME], None, "plan must be free or pro"),
        ([user("u1", "bob@acme.example"), user("u1", "ann@acme.example")], [ACME], None, "line 3: user_id u1 appears"),
        (
            [user("u1", "bob@acme.example")],
            [("acme.example", "Acme", "lots", "Software", "false")],
            None,
            "employee_count",
        ),
        ([user("u1", "bob@acme.example")], [("acme.example", "Acme", 200, "Software", "maybe")], None, "true or false"),
        ([user("u1", "bob@acme.example")], [ACME], [("u1", "2026-12-01", -5, 1, 0, 0, 0)], "can't be negative"),
        ([user("u1", "bob@acme.example")], [ACME], [("u1", "2026-12-01", 10, 1, "x", 0, 0)], "snippets_used"),
    ],
)
def test_bad_values_raise_clear_errors(write_data, config, users, accounts, events, message):
    with pytest.raises(DataError, match=message):
        load(write_data(accounts, users, events), config)


# --- end to end on generated data --------------------------------------------


def test_generated_data_rolls_up_as_planted(tmp_path):
    gen.generate(tmp_path, seed=42)
    config = parse_config(
        raw_config(
            personal_domains=list(gen.PERSONAL_DOMAINS),
            domain_aliases={gen.TWO_DOMAINS_ALIAS: gen.TWO_DOMAINS_CANONICAL},
        )
    )
    data = load(tmp_path, config)
    truth = {}
    for line in (tmp_path / "_truth.csv").read_text().splitlines()[1:]:
        domain, _, pattern = line.split(",")
        truth[domain] = pattern

    # The two-domain company shows up once, with both domains.
    assert gen.TWO_DOMAINS_ALIAS not in data.accounts
    assert data.accounts[gen.TWO_DOMAINS_CANONICAL].domains == [gen.TWO_DOMAINS_CANONICAL, gen.TWO_DOMAINS_ALIAS]

    # No personal-email users remain.
    assert data.personal_users_skipped == gen.PERSONAL_USER_COUNT
    assert not any(d in gen.PERSONAL_DOMAINS for a in data.accounts.values() for d in a.domains)

    # Companies missing from accounts.csv are kept with unknown size.
    unmatched = {d for d, p in truth.items() if p == "not_in_accounts"}
    assert unmatched <= set(data.accounts)
    assert all(data.accounts[d].employee_count is None for d in unmatched)

    # Every company user belongs to exactly one account.
    assigned = [uid for a in data.accounts.values() for uid in a.user_ids]
    assert len(assigned) == len(set(assigned)) == len(data.users)

    # Open-opportunity flags survive the rollup.
    flagged = {d for d, a in data.accounts.items() if a.has_open_opportunity}
    assert flagged == {d for d, p in truth.items() if p == "open_opportunity"}


# --- rows that don't match the header ----------------------------------------

GOOD_ROWS = {
    "accounts.csv": (
        "domain,company_name,employee_count,industry,has_open_opportunity",
        "acme.example,Acme,200,Software,false",
    ),
    "users.csv": ("user_id,email,signup_date,plan,last_active_date", "u1,bob@acme.example,2026-01-01,free,2026-12-01"),
    "events.csv": (
        "user_id,date,words_dictated,apps_used,snippets_used,dictionary_words_added,command_mode_used",
        "u1,2026-12-01,1000,2,0,0,0",
    ),
}


def write_raw(folder, overrides=None):
    """Write all three files from GOOD_ROWS; ``overrides`` maps a file name to its full raw text."""
    for name, (header, row) in GOOD_ROWS.items():
        text = (overrides or {}).get(name, f"{header}\n{row}\n")
        (folder / name).write_text(text)
    return folder


@pytest.mark.parametrize("name", list(GOOD_ROWS))
@pytest.mark.parametrize("change", ["short", "long", "long_more"])
def test_rows_with_too_few_or_too_many_fields_name_the_file_and_line(tmp_path, config, name, change):
    header, row = GOOD_ROWS[name]
    fields = row.split(",")
    expected = len(fields)
    bad = {
        "short": ",".join(fields[:4]),
        "long": ",".join(fields + ["extra"]),
        "long_more": ",".join(fields + ["x"] * 3),
    }[change]
    got = f"got {len(bad.split(','))}"
    # The good row stays first, so the error must point at line 3, not 2.
    write_raw(tmp_path, {name: f"{header}\n{row}\n{bad}\n"})
    with pytest.raises(DataError, match=rf"^{name} line 3: expected {expected} fields to match the header, {got}\.$"):
        load(tmp_path, config)


def test_line_numbers_count_blank_lines_and_quoted_line_breaks(tmp_path, config):
    header, row = GOOD_ROWS["accounts.csv"]
    text = f'{header}\n\nacme.example,"Acme\nTranscription",200,Software,false\n\nbad.example,Bad\n'
    write_raw(tmp_path, {"accounts.csv": text})
    # Line 1 header, 2 blank, 3-4 the quoted row, 5 blank, 6 the short row.
    with pytest.raises(DataError, match=r"^accounts\.csv line 6: expected 5 fields to match the header, got 2\.$"):
        load(tmp_path, config)


def test_value_errors_report_the_real_line_after_blank_lines(tmp_path, config):
    header, row = GOOD_ROWS["users.csv"]
    write_raw(tmp_path, {"users.csv": f"{header}\n\n\n{row.replace('free', 'enterprise')}\n"})
    with pytest.raises(DataError, match=r"users\.csv line 4: plan must be free or pro"):
        load(tmp_path, config)


def test_valid_rows_with_quotes_blank_lines_and_extra_columns_still_load(tmp_path, config):
    accounts = (
        "domain,company_name,employee_count,industry,has_open_opportunity,notes\n"
        '\nacme.example,"Acme, Inc.",200,Software,false,"multi\nline note"\n\n'
    )
    users = (
        "user_id,email,signup_date,plan,last_active_date\n"
        "u1,bob@acme.example,2026-01-01,free,2026-12-01\n"
        "\n"
        "u2,ann@acme.example,2026-01-01,pro,2026-12-01\n"
    )
    events = (
        "user_id,date,words_dictated,apps_used,snippets_used,dictionary_words_added,command_mode_used\n"
        "u1,2026-12-01,1000,2,0,0,0\n"
        "u2,2026-12-01,500,1,1,0,0\n\n"
    )
    data = load(write_raw(tmp_path, {"accounts.csv": accounts, "users.csv": users, "events.csv": events}), config)
    account = data.accounts["acme.example"]
    assert account.company_name == "Acme, Inc."
    assert account.user_ids == ["u1", "u2"]
    assert [e.words_dictated for e in data.events] == [1000, 500]


def test_header_only_files_load_as_empty(tmp_path, config):
    overrides = {name: header + "\n" for name, (header, _) in GOOD_ROWS.items()}
    data = load(write_raw(tmp_path, overrides), config)
    assert (data.accounts, data.users, data.events) == ({}, [], [])
