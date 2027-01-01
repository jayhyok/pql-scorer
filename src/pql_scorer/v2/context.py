"""Context for each inbound request (2026-12-30): what the requester put on the form, a synthetic lookup,
the plans of the users signed up on the email's domain, and the account's last Closed Lost opportunity.

Display only: nothing here changes routing, alerts, Support, review or the signals. (The account
status that does change routing, from the mock opportunities, lives in ``evaluate.account_status``.) It
writes ``request_context.csv`` and feeds the AE mock messages. Synthetic data only: the "enrichment" file is
a hand-made CSV, never a live lookup, and every link in it must be on a reserved ``.example`` domain.
"""

from __future__ import annotations

import csv
from pathlib import Path
from urllib.parse import urlparse

from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2.settings import V2Settings

ENRICHMENT_COLUMNS = ["request_id", "job_title", "department", "industry", "country", "linkedin_url", "company_website"]
LOOKUP_FIELDS = ENRICHMENT_COLUMNS[1:]
NAMED_COLUMNS = [*ENRICHMENT_COLUMNS, "full_name"]  # 2026-12-31: the newer request files have no name
NOT_FOUND = "not found"
NOT_LOOKED_UP = "not looked up"
NOT_AVAILABLE = "not available"
CONTEXT_COLUMNS = [
    "request_id",
    "outcome",
    "account_id",
    "account_name",
    "account_status",
    "requester_name",
    "email",
    "request_type",
    "role",
    "company_size",
    "employee_count",
    "company_size_check",
    "number_of_users",
    "help_topic",
    "anything_else",
    "stated_need",
    "lookup",
    *LOOKUP_FIELDS,
    "department_source",  # 2026-12-31: "contact record", "lookup", "request" (an older file) or blank
    "plans_on_domain",
    "last_closed_lost",
]


class EnrichmentError(ValueError):
    """The enrichment file is missing or malformed; nothing is written."""


def load_enrichment(path: Path | str, request_ids: set[str]) -> dict[str, dict]:
    """request_id -> the looked-up fields. Strict: exact columns, one row per request that exists, and every
    link an https URL on a ``.example`` host (synthetic data only). A request with no row is "not found"."""
    path = Path(path)
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if header not in (ENRICHMENT_COLUMNS, NAMED_COLUMNS):
                raise EnrichmentError(f"{path}:1: expected columns {', '.join(ENRICHMENT_COLUMNS)}; got {header}.")
            out: dict[str, dict] = {}
            for line, row in enumerate(reader, start=2):
                if len(row) != len(header):
                    raise EnrichmentError(f"{path}:{line}: expected {len(header)} fields, got {len(row)}.")
                r = {k: v.strip() for k, v in zip(header, row, strict=True)}
                rid = r["request_id"]
                if rid not in request_ids:
                    raise EnrichmentError(f"{path}:{line}: request_id {rid!r} is not in the requests file.")
                if rid in out:
                    raise EnrichmentError(f"{path}:{line}: a second row for {rid}.")
                for key in ("linkedin_url", "company_website"):
                    url = urlparse(r[key]) if r[key] else None
                    if url and (url.scheme != "https" or not (url.hostname or "").endswith(".example")):
                        raise EnrichmentError(
                            f"{path}:{line}: {key} {r[key]!r} must be an https link on a .example host "
                            "(synthetic data only)."
                        )
                out[rid] = {k: r[k] for k in header[1:]}
            return out
    except FileNotFoundError as exc:
        raise EnrichmentError(f"{path} not found.") from exc
    except UnicodeDecodeError as exc:
        raise EnrichmentError(f"{path} is not UTF-8 text.") from exc


def size_option(employees: int, options: tuple[str, ...]) -> str:
    """The form's company_size option an employee count falls in ("100-499", "10000+"), or ""."""
    for option in options:
        low, _, high = option.rstrip("+").partition("-")
        if option.endswith("+") and employees >= int(low):
            return option
        if high and int(low) <= employees <= int(high):
            return option
    return ""


def plans_on_domain(email: str | None, data: ev.V2Data, s: V2Settings) -> str:
    """The plans of every signed-up user whose email has this domain, whatever their account, in the config's
    plan order: "Pro - 14 users, Free - 98 users". A malformed or personal address: "not available"; no
    plans file: "not available"; nobody signed up on the domain: "none"."""
    if email is None or data.plans is None:
        return NOT_AVAILABLE
    domain = email.rpartition("@")[2]
    if domain in s.personal_domains:
        return NOT_AVAILABLE
    counts: dict[str, int] = {}
    for cid, c in data.contacts.items():
        if c["email"].strip().lower().rpartition("@")[2] == domain:
            counts[data.plans[cid]] = counts.get(data.plans[cid], 0) + 1
    if not counts:
        return "none"
    return ", ".join(
        f"{plan} - {counts[plan]:,} user{'s' if counts[plan] != 1 else ''}" for plan in s.plan_names if plan in counts
    )


def last_closed_lost_text(data: ev.V2Data, account_id: str) -> str:
    """ "2026-08-14, Budget", "none", or "not available" with no single matched account."""
    if not account_id:
        return NOT_AVAILABLE
    lost = ev.last_closed_lost(data, account_id)
    return f"{lost['close'].isoformat()}, {lost['loss_reason']}" if lost else "none"


def build(
    req,
    email: str | None,
    outcome_text: str,
    account_id: str,
    data: ev.V2Data,
    s: V2Settings,
    lookup,
    contact_id: str = "",
) -> dict:
    """One request_context.csv row. ``lookup``: the enrichment rows, or None when no file was given. Department
    (2026-12-31): the matched contact's own department when it has one, otherwise the lookup's (or an older
    request file's), with ``department_source`` saying which."""
    account = data.accounts.get(account_id, {}) if account_id else {}
    employees = account.get("employee_count", "").strip() if account else ""
    form_size = req.company_size.strip()
    if not account_id:
        check, employees_text = NOT_AVAILABLE, NOT_AVAILABLE
    elif not (employees.isascii() and employees.isdigit()) or int(employees) < 1:
        check, employees_text = "no valid employee count", employees or "missing"
    else:
        employees_text = f"{int(employees):,}"
        ours = size_option(int(employees), s.form_options.get("company_size", ()))
        check = (
            "not answered"
            if not form_size
            else ("matches" if ours == form_size else f"differs: {employees_text} employees in our data")
        )
    found = lookup.get(req.request_id) if lookup is not None else None
    fields = dict.fromkeys(LOOKUP_FIELDS, "")
    if found and any(found.values()):
        state = "found"
        fields.update({k: found[k] for k in LOOKUP_FIELDS})
    elif req.job_title.strip() or req.department.strip():  # the older request file carried these two
        state = "from the request"
        fields.update(job_title=req.job_title.strip(), department=req.department.strip())
    else:
        state = NOT_LOOKED_UP if lookup is None else NOT_FOUND
    source = {"found": "lookup", "from the request": "request"}.get(state, "") if fields["department"] else ""
    own = data.contacts[contact_id]["department"] if contact_id in data.contacts else ""
    if own:
        fields["department"], source = own, "contact record"
    status = ev.account_status(data, account_id)[0] if account_id else ""

    return {
        "request_id": req.request_id,
        "outcome": outcome_text,
        "account_id": account_id,
        "account_name": account.get("account_name", ""),
        "account_status": {"": NOT_AVAILABLE, ev.SELLABLE: "can be sold to"}.get(status, ev.STATUS_LABEL.get(status)),
        "requester_name": req.requester_name.strip(),
        "email": email or req.email.strip(),
        "request_type": req.request_type.strip(),
        "role": req.role.strip(),
        "company_size": form_size,
        "employee_count": employees_text,
        "company_size_check": check,
        "number_of_users": req.number_of_users.strip(),
        "help_topic": req.help_topic.strip(),
        "anything_else": req.anything_else.strip(),
        "stated_need": req.need_text(s),
        "lookup": state,
        **fields,
        "department_source": source,
        "plans_on_domain": plans_on_domain(email, data, s),
        "last_closed_lost": last_closed_lost_text(data, account_id),
    }
