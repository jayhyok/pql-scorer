"""Product signals v2 inbound matcher (Day 5): synthetic inbound requests -> mock routing or human review.

A synthetic, local prototype, not live routing. Nothing here talks to a CRM, an enrichment service or
email. Every decision below is a prototype assumption, not verified Wispr policy.

**Inputs.** A v2 data folder (loaded with the strict Day 4 loader, checked against the routing as-of
date) and a requests CSV with columns ``request_id, received_date, email, company_name, stated_need``.
``company_name`` is free text a sender typed: it is carried through, never used to match.
``stated_need`` is blank or one or more needs separated by ";" (for example "SCIM; Audit logs").

**Routing as-of.** An explicit date (``--as-of``, no default). Sales-owner intervals are inclusive on
both ends. Contract signature is never an owner change; only dated assignment rows are.
**Limitation:** the full Day 4 loader is reused with this date, so any usage, signup or mock CRM
date after it rejects the whole dataset. A historical as-of earlier than the data's own rows does
not work; this is not a snapshot tool for arbitrary past dates.

**Request file checks (nothing is written if these fail):** the header must match exactly, every row
must have every field, and a ``request_id`` that repeats must repeat with an identical payload: the
same five field strings as the CSV reader decodes them, compared exactly, whitespace included (not
whole-record byte identity; different quoting or line endings that decode the same are identical).
Identical repeats are collapsed into one request with a count and their
line numbers. A repeat with a different payload stops the run before any output.

**Per-request outcome, in order.** Each unique request gets exactly one outcome.

1. *Incomplete or malformed* (review): blank request_id, received_date or email; a received_date that
   isn't a date or is after as-of; an email outside the conservative prototype address subset (see
   ``normalize_email``; not full RFC validation). A malformed address never matches, even if a contact
   stored the same malformed text.
2. *Two or more contact rows with the normalized email* (review, ``duplicate_identity``): even if they
   share one account, or one is unassociated. No row or owner is chosen; associated accounts are
   listed as candidates.
3. *Exactly one contact row, with an account link* (a known contact): route to that account's one
   current Sales owner. **Synthetic precedence (prototype assumption, not confirmed live policy):** this
   applies even when the address is on a personal or shared domain, or a domain claimed by several
   accounts, because the match is on the whole known address, not the domain. Unknown or unassociated
   senders on those domains still go to review. No Sales assignment at all, a gap on as-of, or two or
   more distinct current owners each go to review instead (``sales_owner_missing``, ``sales_owner_gap``,
   ``sales_owner_conflict``).
   *Stated need (2026-12-28; master list ``v2.stated_need_list``, placeholders).* Each ";" part is trimmed
   and matched ignoring case. A part is *listed* when it is on the list and isn't ``stated_need_other``
   ("Other"); it is *unclear* otherwise. With at least one listed need the request routes, and any unclear
   parts are named in the account's alert reason, never dropped. With only unclear parts it goes to review
   instead (``need_unclear``), and the detail names the Sales owner. A blank need routes as before, with no
   alert. *Segment rules (2026-12-29):* which listed needs make an alert is the account's segment's
   ``stated_need_alerts``, looked up with ``settings.segment_for`` (the evaluator's lookup; a missing count
   takes the default segment, an invalid count ``invalid_count_rules``). A listed need the segment doesn't
   alert on still routes to the rep with no alert, and the routed reason says so. Employee count never
   blocks an alert.
4. *Exactly one contact row with a blank link* (review, ``unassociated_contact``): a blank link is not
   a known match. Domain candidates are listed, never routed.
5. *No contact row* (review): a personal or shared mail domain (``personal_domains`` in config.yaml) is
   ``personal_domain``; a domain claimed by two or more accounts is ``ambiguous_domain``; by exactly one,
   ``unique_domain_only``; by none, ``no_match``. A domain is at most a candidate, never proof, so even
   a unique domain is not routed. (Since 2026-12-30 a unique domain routes, and since 2026-12-31 a domain no
   account claims is a new company: see below.)

Whatever sends a request to review, a stated need given with it is added to the detail
("; stated need: SCIM"); no alert is made for it.

**Owner from another segment (2026-12-29).** When an account that requests routed to has a current Sales
owner who covers another segment (``owners.csv``), one ``owner_segment_mismatch`` row per account goes to
``inbound_review.csv`` for RevOps, naming those requests. The requests still route to that owner; nothing is
reassigned automatically. So besides one outcome per request, the review file can hold these account rows.

**Stated-need alerts (``alerts.csv``; see also "Owner alerts" below).** At most one ``stated_need`` alert per account
per run, to the Sales owner the requests routed to, with the account's segment in its own column and in the reason. It
lists every need the segment alerts on from every routed request on the account,
each once, in config order, with its latest received date and the requests that stated it on that date;
``received_date`` is the latest of those dates and ``request_ids`` names every contributing request. The
rules ignore plans: the --demo data's plans (2026-12-30) are shown on requests only. This alert is
separate from the Day 4 adoption (hot) alert in ``evaluate.py``, which is unchanged.

**Demo feedback (2026-12-30; every rule a placeholder in config.yaml, not verified Wispr policy).**

* *Form fields.* The requests file may also have ``requester_name, job_title, department`` and ``other_text``
  (the free text behind a stated need of "Other"); the old five columns are still read.
* *"Other".* A request whose only stated need is Other is sorted by its free text with two keyword lists
  (``v2.other_need_keywords``), matched ignoring case as whole words or phrases: a sales-facing word (billing
  included) and no support word routes like any request, with no alert (Other never alerts); a support word
  and no sales word goes to ``support.csv`` for Support, whoever sent it; neither or both is unclear, for
  RevOps review as before. Beside a listed need, Other's text is sorted the same way, but only for the alert
  reason ("also stated, sales-facing / support / unclear"); the listed need still routes the request.
* *Domain routing* (``v2.route_unique_domain``). An unknown sender (no contact row) whose domain is claimed by
  exactly one account, and isn't a personal or shared mail domain, routes to that account's Sales owner as a
  domain match, not a known contact. Not being a Wispr Flow user doesn't by itself send a request to review.
  Two or more accounts, a personal domain or no match still go to review. This replaced "a unique domain is
  only a candidate" (step 5 below) on 2026-12-30.
* *Round robin* (``v2.round_robin_unowned``). When the account has no current Sales owner (none at all, or a
  gap), the request goes to an AE who covers the account's segment, in ``owners.csv`` order, one turn per
  routed request in request-id order. A mock assignment for a person to confirm; nothing is written to the
  owner data. Two current owners, or an invalid count (no segment), still go to review.
* *Mock messages* (``mock_messages.csv``). One per routed request, and since 2027-01-01 one per request
  behind an owner alert, for email and Slack, **never sent**: why
  this AE, the stated need (Other with its text), the requester's name, title, department and email, and the
  account's employees, users signed up and users active in the window.

**2026-12-31 (the user's deck; placeholders in config.yaml, not verified Wispr policy).**

* *New companies* (``v2.route_new_company``). Only what was ``no_match``: a well-formed address no contact has,
  on a domain that isn't personal or shared and that no account claims. Its segment comes from the form's
  ``company_size`` (the option's low end, so "51-99" is SMB; blank: ``missing_employee_segment``), and its AE from
  that segment's round robin, sharing the run's turns. Every request from the same domain in a run goes to the
  same AE; when they give different sizes, the earliest request (by received date, then request ID) decides and
  the reason says so. Labeled "New company"; no account is created, and a person confirms. The same need rules
  apply: a listed need its segment alerts on makes one stated-need alert per domain per run, keyed by
  ``new_company_domain`` (``account_id`` blank); a support ticket goes to Support; an unclear need to RevOps
  (``need_unclear``). Personal, shared, unlinked, duplicate and malformed addresses still go to RevOps.
* *Closed lost pause* (``evaluate.closed_lost_pause``). A request from a paused account routes as usual, and a
  listed need still makes a stated-need alert; its message adds a "Closed lost recently" line with the date and
  reason. The pause itself (no high-intent or high-fit alert) is not lifted.
* *Expansion alerts.* Every expansion request from a Closed Won account that routes makes a stated-need alert to its AE,
  labeled "Expansion", with the request's own words as the reason (one alert per account per run). Its high-intent and
  high-fit alerts stay held.
* *Owner alerts* (2027-01-01). A Talk to Sales request always alerts whoever already has the account, whatever it asks
  for (Other and unlisted needs too). An open opportunity: a ``stated_need`` alert to the account's one current AE. A
  Closed Won that isn't asking to expand: a ``customer_request`` alert to its one current CSM. One alert per account and
  type per run, in the requests' own words, and one mock message per request. The assignment doesn't change: no routing,
  round robin or new opportunity, and the request stays in ``existing_conversations.csv`` or ``customer_requests.csv``.
  With no single current AE or CSM nobody is guessed: one ``alert_owner_missing`` row per account goes to
  ``inbound_review.csv`` for RevOps, beside (not instead of) each request's own outcome. Support requests, small orgs
  and RevOps reviews make no alert.
* *Small orgs* (``v2.small_orgs``). A request from an org under 100 employees in SMB goes to ``self_serve.csv``: the
  automated sales agent (proposed, not built) when it names a listed or sales-facing need, else self-serve. No rep, no
  round-robin turn, no alert, no message, whoever owns the account. The size is the account's count, or for a new
  company the high end of its ``company_size`` ("51-99" is small, "100-499" isn't); missing or invalid is not small.
  Support, an open opportunity and a Closed Won deal come first.
* *Example requests* (``MULTI_PAGE_COLUMNS``): an email, a request type, and the company, its size or
  details where given. The deck's form (work email first, then only what is missing) and its workflow are not built.
* *Department.* The matched contact's own ``department`` when it has one, otherwise the lookup's, with
  ``department_source`` in ``request_context.csv`` and the source in the message. Display only.

**Output.** ``routed.csv``, ``inbound_review.csv``, ``alerts.csv``, ``summary.csv``, ``support.csv`` and
``mock_messages.csv`` in a new folder this run creates,
outside the data folder, the requests file's folder and their subfolders. Files are created
exclusively and written one at a time (not atomically as a set); on failure the error names every
file already created and nothing is deleted.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

from pql_scorer.v2 import context as ctx
from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2.settings import SIZE_OK, V2Settings, segment_for

REQUEST_COLUMNS = ["request_id", "received_date", "email", "company_name", "stated_need"]
FORM_COLUMNS = [  # 2026-12-30: the Talk to Sales form's fields, as synthetic data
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
# 2026-12-30 (later): the live Talk to Sales form's fields, as synthetic data. job_title and department moved to the
# synthetic lookup (enrichment.csv). stated_need is the need taken from the form's answers (what we can help with,
# and the free text for anything else), already matched to v2.stated_need_list in this synthetic data; reading it
# from the free text is a next step, not built. other_text is the part of the anything-else answer that explains an
# "Other" need. Neither is a new form field (2026-12-31).
LIVE_FORM_COLUMNS = [
    "request_id",
    "received_date",
    "email",
    "company_name",
    "requester_name",
    "company_size",
    "number_of_users",
    "role",
    "help_topic",
    "anything_else",
    "stated_need",
    "other_text",
]
# 2026-12-31: example requests with an email and a request type; company_name, company_size and details are blank when
# not given. The deck's form, which asks for the work email first, is not built. stated_need and other_text are taken
# from the answers, as in LIVE_FORM_COLUMNS.
MULTI_PAGE_COLUMNS = [
    "request_id",
    "received_date",
    "email",
    "request_type",
    "company_name",
    "company_size",
    "details",
    "stated_need",
    "other_text",
]
REQUEST_HEADERS = (REQUEST_COLUMNS, FORM_COLUMNS, LIVE_FORM_COLUMNS, MULTI_PAGE_COLUMNS)  # every one still loads
ROUTED_COLUMNS = ["request_id", "lines", "duplicate_count", "email", "contact_id", "account_id", "owner_id", "reason"]
REVIEW_COLUMNS = ["request_id", "lines", "duplicate_count", "email", "reason_code", "detail", "candidate_accounts"]
ALERT_COLUMNS = [
    "alert_type",
    "account_id",
    "owner_id",
    "segment",
    "stated_needs",
    "received_date",
    "request_ids",
    "reason",
    "new_company_domain",  # 2026-12-31: a new company has no account_id; its alert is keyed by its email domain
]
ALERT_COLUMNS_BEFORE_NEW_COMPANIES = ALERT_COLUMNS[:-1]  # an alerts.csv with this older header still loads
SUMMARY_COLUMNS = ["metric", "value"]
SUPPORT_COLUMNS = ["request_id", "lines", "email", "requester_name", "account_id", "other_text", "detail"]
MESSAGE_COLUMNS = [
    "request_id",
    "owner_id",
    "account_id",
    "account_name",
    "segment",
    "requester_name",
    "job_title",
    "department",
    "email",
    "why_this_ae",
    "stated_need",
    "alert",
    "label",
    "channels",
    "sent",
    "message",
]
# 2026-12-30: requests from accounts that already have an owner for this conversation: the open opportunity's AE, or the
# CSM. No new assignment or opportunity; since 2027-01-01 that owner gets an alert and a mock message.
EXISTING_COLUMNS = [
    "request_id",
    "lines",
    "email",
    "requester_name",
    "contact_id",
    "account_id",
    "account_name",
    "owner_id",
    "stated_need",
    "expected_close_date",
    "detail",
]
CUSTOMER_COLUMNS = [
    "request_id",
    "lines",
    "email",
    "requester_name",
    "contact_id",
    "account_id",
    "account_name",
    "cs_owner_id",
    "owner_id",
    "stated_need",
    "won_date",
    "detail",
]
# 2026-12-31: small orgs (v2.small_orgs). No rep, no round-robin turn, no stated-need alert, no mock message.
SELF_SERVE = "self-serve"
SALES_AGENT = "sales agent"  # an automated agent, not a rep; a proposal, not built
SELF_SERVE_COLUMNS = [
    "request_id",
    "lines",
    "email",
    "requester_name",
    "account_id",
    "company",
    "size",
    "handled_by",
    "stated_need",
    "detail",
]
OUTPUT_FILES = {
    "routed.csv": ROUTED_COLUMNS,
    "inbound_review.csv": REVIEW_COLUMNS,
    "alerts.csv": ALERT_COLUMNS,
    "summary.csv": SUMMARY_COLUMNS,
    "support.csv": SUPPORT_COLUMNS,
    "mock_messages.csv": MESSAGE_COLUMNS,
    "existing_conversations.csv": EXISTING_COLUMNS,
    "customer_requests.csv": CUSTOMER_COLUMNS,
    "self_serve.csv": SELF_SERVE_COLUMNS,
    "request_context.csv": ctx.CONTEXT_COLUMNS,
}
EXPANSION = "Expansion"  # the mock message label for an Enterprise customer's expansion request
NEW_COMPANY = "New company"  # 2026-12-31: the label for a request from a domain no account claims
EXISTING_CONVERSATION = "Existing conversation"  # 2027-01-01: the labels of an owner alert's message
CUSTOMER_REQUEST = "Customer request"
CHANNELS = "email; Slack"  # mock only: nothing is ever sent
STATED_NEED_ALERT = "stated_need"  # to an AE
CUSTOMER_REQUEST_ALERT = "customer_request"  # 2027-01-01: to the CSM of a Closed Won account
OWNER_MISSING = "alert_owner_missing"  # a review row for RevOps: no single current AE or CSM to alert
NOBODY_ALERTED = f"no single owner to alert: RevOps review ({OWNER_MISSING})"
ALERT_NAMES = {STATED_NEED_ALERT: "stated-need alert", CUSTOMER_REQUEST_ALERT: "CSM alert"}  # on screen, in messages


class RequestDataError(ValueError):
    """The requests file can't be read safely (structure or a conflicting repeated request_id)."""


@dataclass(frozen=True)
class Request:
    request_id: str  # stripped; "" when blank
    raw_request_id: str  # as written, for the payload comparison
    received_date: str  # raw
    email: str  # raw
    company_name: str  # raw; never used to match
    stated_need: str  # raw; one or more needs separated by ";"
    lines: tuple[int, ...]  # every line this request appeared on
    requester_name: str = ""  # form fields (2026-12-30); blank in the old five-column file
    job_title: str = ""
    department: str = ""
    other_text: str = ""  # the free text behind "Other"
    company_size: str = ""  # the live form's fields (2026-12-30, later); blank in older files
    number_of_users: str = ""
    role: str = ""
    help_topic: str = ""
    anything_else: str = ""
    request_type: str = ""  # 2026-12-31; blank in the other files

    def need_text(self, s: V2Settings) -> str:
        return need_display(self, s)

    @property
    def payload(self) -> tuple[str, ...]:
        return (
            self.raw_request_id,
            self.received_date,
            self.email,
            self.company_name,
            self.stated_need,
            self.requester_name,
            self.job_title,
            self.department,
            self.other_text,
            self.company_size,
            self.number_of_users,
            self.role,
            self.help_topic,
            self.anything_else,
            self.request_type,
        )


@dataclass
class InboundResult:
    as_of: date
    routed: list[dict]
    review: list[dict]
    alerts: list[dict]
    summary: list[dict]
    support: list[dict] = field(default_factory=list)
    messages: list[dict] = field(default_factory=list)
    existing: list[dict] = field(default_factory=list)  # existing_conversations.csv
    customer: list[dict] = field(default_factory=list)  # customer_requests.csv
    context: list[dict] = field(default_factory=list)  # request_context.csv
    self_serve: list[dict] = field(default_factory=list)  # self_serve.csv


# --- reading requests -----------------------------------------------------------------------------


def load_requests(path: Path | str) -> tuple[list[Request], int]:
    """Read and de-duplicate requests. Returns (requests, rows read). Raises RequestDataError on a bad
    header, a ragged row, or a repeated request_id whose payload differs."""
    path = Path(path)
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if header not in REQUEST_HEADERS:
                raise RequestDataError(
                    f"{path}:1: expected columns {', '.join(LIVE_FORM_COLUMNS)} (or the older "
                    f"{', '.join(FORM_COLUMNS)}, or {', '.join(REQUEST_COLUMNS)}); got {header}."
                )
            rows = []
            for line, row in enumerate(reader, start=2):
                if len(row) != len(header):
                    raise RequestDataError(
                        f"{path}:{line}: expected {len(header)} fields, got {len(row)}; nothing written."
                    )
                rows.append((line, dict(zip(header, row, strict=True))))
    except FileNotFoundError as exc:
        raise RequestDataError(f"{path} not found.") from exc
    except UnicodeDecodeError as exc:
        raise RequestDataError(f"{path} is not UTF-8 text.") from exc

    by_id: dict[str, Request] = {}
    blank: list[Request] = []
    for line, f in rows:
        rid = f["request_id"]
        request = Request(
            rid.strip(),
            rid,
            f["received_date"],
            f["email"],
            f["company_name"],
            f["stated_need"],
            (line,),
            f.get("requester_name", ""),
            f.get("job_title", ""),
            f.get("department", ""),
            f.get("other_text", ""),
            f.get("company_size", ""),
            f.get("number_of_users", ""),
            f.get("role", ""),
            f.get("help_topic", ""),
            f.get("anything_else", f.get("details", "")),
            f.get("request_type", ""),
        )
        if not request.request_id:
            blank.append(request)  # can't be matched with anything: each goes to review on its own
            continue
        first = by_id.get(request.request_id)
        if first is None:
            by_id[request.request_id] = request
        elif first.payload != request.payload:  # same ID, different raw fields: can't tell which is right
            raise RequestDataError(
                f"{path}:{line}: request_id {request.request_id} repeats line {first.lines[0]} with a different "
                "payload; nothing written. Fix the requests file first."
            )
        else:
            by_id[request.request_id] = replace(first, lines=first.lines + (line,))
    return [by_id[k] for k in sorted(by_id)] + blank, len(rows)


def check_form_options(requests: list[Request], path: Path | str, s: V2Settings) -> None:
    """Every non-blank form answer must be one of the live form's options in ``v2.form_options``; a blank is
    allowed (older files have none). Raises RequestDataError naming the line, the field and the value."""
    for req in requests:
        for name, options in [*s.form_options.items(), ("request_type", s.request_types)]:
            value = getattr(req, name).strip()
            if value and value not in options:
                raise RequestDataError(
                    f"{path}:{req.lines[0]}: {name} {value!r} is not an option on the form "
                    f"({'v2.request_types' if name == 'request_type' else 'v2.form_options.' + name}: "
                    f"{', '.join(options)}); nothing written."
                )


# A conservative prototype subset of addresses, NOT full RFC 5322 validation. Applied after trimming and
# lowercasing. Local part: a-z 0-9 . _ % + - (so plus-addressing like alice+news@ is fine), no leading,
# trailing or doubled dot. Domain: two or more labels of a-z 0-9 -, no label starting or ending with -,
# and a final label of at least two letters. Valid but unusual addresses (quoted local parts, IP-literal
# domains, internationalized names) are deliberately sent to review rather than matched.
_LOCAL = re.compile(r"[a-z0-9_%+-]+(?:\.[a-z0-9_%+-]+)*")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")
_TLD = re.compile(r"[a-z]{2,}")


def normalize_email(raw: str) -> str | None:
    """The trimmed, lowercased address if it is in the conservative prototype subset above, else None."""
    email = raw.strip().lower()
    if email.count("@") != 1:
        return None
    local, domain = email.split("@")
    labels = domain.split(".")
    if not _LOCAL.fullmatch(local) or len(labels) < 2 or not _TLD.fullmatch(labels[-1]):
        return None
    if not all(_LABEL.fullmatch(label) for label in labels):
        return None
    return email


# --- routing ----------------------------------------------------------------------------------------


def sales_owner_on(assignments: list[dict], account_id: str, as_of: date) -> tuple[str, str, str]:
    """(owner_id, status, detail). Intervals are inclusive; an open end means still current."""
    sales = [a for a in assignments if a["account_id"] == account_id and a["role"] == "sales"]
    if not sales:
        return "", "sales_owner_missing", f"{account_id} has no Sales assignment at all"
    current = sorted({a["owner_id"] for a in sales if a["start"] <= as_of and (a["end"] is None or a["end"] >= as_of)})
    if not current:
        return "", "sales_owner_gap", f"no Sales assignment for {account_id} covers {as_of}"
    if len(current) > 1:
        return (
            "",
            "sales_owner_conflict",
            f"{account_id} has {len(current)} Sales owners on {as_of} ({', '.join(current)})",
        )
    return current[0], "ok", f"Sales owner {current[0]} on {as_of}"


def route_requests(
    requests: list[Request], rows_read: int, data: ev.V2Data, s: V2Settings, lookup: dict | None = None
) -> InboundResult:
    """``lookup``: the synthetic enrichment rows by request_id, or None when no file was given (display only)."""
    as_of = s.as_of
    by_email: dict[str, list[str]] = {}
    for cid, contact in data.contacts.items():
        email = contact["email"].strip().lower()
        if email:
            by_email.setdefault(email, []).append(cid)

    routed, review, support, messages, existing, customer, context = [], [], [], [], [], [], []
    self_serve: list[dict] = []
    needs_by_account: dict[str, dict] = {}
    routed_by_account: dict[str, dict] = {}  # for the owner_segment_mismatch rows, one per account
    owned_by_account: dict[str, list[tuple[Request, dict]]] = {}  # requests whose account already has an owner
    metrics = {m["account_id"]: m for m in ev.evaluate_v2(data, s).metrics}  # account context for messages
    turns: dict[str, int] = {}  # round robin: routed turns taken so far in each segment, this run
    # New companies (2026-12-31): the earliest routable request from each new domain sets the segment and AE.
    firsts = _new_company_firsts(requests, data, s, by_email)
    new_aes: dict[str, str] = {}  # new domain -> the AE its first routed request got, this run
    for req in requests:
        base = {
            "request_id": req.request_id,
            "lines": ";".join(str(n) for n in req.lines),
            "duplicate_count": str(len(req.lines)),
        }
        outcome = _outcome(req, as_of, data, s, by_email, turns, firsts, new_aes)
        row = ctx.build(
            req,
            normalize_email(req.email),
            _outcome_text(outcome),
            outcome.get("matched", ""),
            data,
            s,
            lookup,
            outcome.get("contact_id", ""),
        )
        context.append(row)
        if outcome["kind"] in ("existing_conversation", "customer_request"):
            target = existing if outcome["kind"] == "existing_conversation" else customer
            columns = EXISTING_COLUMNS if target is existing else CUSTOMER_COLUMNS
            values = {
                **outcome,
                "request_id": req.request_id,
                "lines": base["lines"],
                "requester_name": req.requester_name.strip(),
                "account_name": data.accounts[outcome["account_id"]]["account_name"],
                "stated_need": need_display(req, s),
            }
            target.append({k: values[k] for k in columns})
            owned_by_account.setdefault(outcome["account_id"], []).append((req, outcome))
            if outcome["alert_to"]:
                to = {**outcome, "owner_id": outcome["alert_to"]}  # the CSM's row also names the AE, who isn't told
                messages.append(_message(req, to, data, metrics, s, row))
            continue
        if outcome["kind"] == "self_serve":
            aid = outcome["account_id"]
            values = {
                **outcome,
                "request_id": req.request_id,
                "lines": base["lines"],
                "requester_name": req.requester_name.strip(),
                "company": data.accounts[aid]["account_name"] if aid else req.company_name.strip(),
                "stated_need": need_display(req, s),
            }
            self_serve.append({k: values[k] for k in SELF_SERVE_COLUMNS})
            continue
        if outcome["kind"] == "support":
            support.append(
                {
                    "request_id": req.request_id,
                    "lines": base["lines"],
                    "email": outcome["email"],
                    "requester_name": req.requester_name.strip(),
                    "account_id": outcome["account_id"],
                    "other_text": req.other_text.strip(),
                    "detail": outcome["detail"],
                }
            )
            continue
        if outcome["kind"] == "route":
            messages.append(_message(req, outcome, data, metrics, s, row))
            routed.append(
                {**base, **{k: outcome[k] for k in ("email", "contact_id", "account_id", "owner_id", "reason")}}
            )
            new_domain = outcome.get("new_company", "")
            if not new_domain:  # a new company has no account, and its AE covers its segment
                seen_on = routed_by_account.setdefault(
                    outcome["account_id"],
                    {"owner": outcome["owner_id"], "mismatch": outcome["mismatch"], "requests": []},
                )
                seen_on["requests"].append(req)
            expansion = outcome.get("expansion", "")
            if outcome["listed"] or outcome["quiet"] or expansion:
                acc = needs_by_account.setdefault(
                    outcome["account_id"] or f"new:{new_domain}",  # 2026-12-31: a new company is keyed by domain
                    {
                        "owner": outcome["owner_id"],
                        "segment": outcome["segment"],
                        "needs": {},
                        "quiet": [],
                        "unclear": [],
                        "ids": set(),
                        "domain_ids": set(),  # requests matched by domain, not a known contact (2026-12-30)
                        "new_company": new_domain,
                        "expansion": [],  # (the request's text, received date, request ID), a Closed Won account's only
                    },
                )
                if expansion:
                    acc["expansion"].append((expansion, outcome["received"], req.request_id))
                if outcome["listed"] or expansion:
                    acc["ids"].add(req.request_id)
                    if not outcome["contact_id"] and not new_domain:
                        acc["domain_ids"].add(req.request_id)
                acc["quiet"] += [(need, req.request_id) for need in outcome["quiet"]]
                for need in outcome["listed"]:
                    seen = acc["needs"].setdefault(need, {"date": outcome["received"], "ids": []})
                    if outcome["received"] > seen["date"]:
                        seen["date"], seen["ids"] = outcome["received"], []
                    if outcome["received"] == seen["date"]:
                        seen["ids"].append(req.request_id)
                # Beside a listed need, Other's text is sorted with the same keyword rules (2026-12-30), for the
                # alert reason only: "sales-facing", "support" or "unclear". Unlisted parts stay "unclear".
                text = req.other_text.strip() or "no text given"
                other_label = {"sales": "sales-facing", "support": "support"}.get(
                    classify_other(req.other_text, s), "unclear"
                )
                acc["unclear"] += [
                    (other_label, f"{part} ({text})", req.request_id)
                    if part.casefold() == s.stated_need_other.casefold()
                    else ("unclear", part, req.request_id)
                    for part in outcome["unclear"]
                ]
        else:
            if outcome["reason_code"] != "need_unclear" and _need_parts(req.stated_need):
                outcome["detail"] += f"; stated need: {need_display(req, s)}"
            review.append({**base, **{k: outcome[k] for k in ("email", "reason_code", "detail", "candidate_accounts")}})
    keyed = [
        (key, _need_alert(key, acc, s)) for key, acc in needs_by_account.items() if acc["needs"] or acc["expansion"]
    ]
    for aid, asked in sorted(owned_by_account.items()):
        if asked[0][1]["alert_to"]:  # the same for every request here: it comes from the account
            keyed.append((aid, _owner_alert(aid, asked, s)))
        else:
            review.append(_owner_missing(aid, asked))
    alerts = [a for _, a in sorted(keyed, key=lambda k: (k[0], k[1]["alert_type"]))]
    for aid, seen_on in sorted(routed_by_account.items()):
        if seen_on["mismatch"]:  # for RevOps; the requests above still routed to the current owner
            reqs = sorted(seen_on["requests"], key=lambda r: r.request_id)
            ids = [r.request_id for r in reqs]
            review.append(
                {
                    "request_id": ";".join(ids),
                    "lines": ";".join(str(n) for n in sorted(n for r in reqs for n in r.lines)),
                    "duplicate_count": "",
                    "email": "",
                    "reason_code": "owner_segment_mismatch",
                    "detail": f"{seen_on['mismatch']}; requests {', '.join(ids)} still routed to {seen_on['owner']}; "
                    "never reassigned automatically: RevOps decides",
                    "candidate_accounts": aid,
                }
            )

    routed.sort(key=lambda r: r["request_id"])
    review.sort(key=lambda r: (r["request_id"], int(r["lines"].split(";")[0])))
    counts: dict[str, int] = {}
    for r in review:
        counts[r["reason_code"]] = counts.get(r["reason_code"], 0) + 1
    summary = [
        {"metric": "as_of", "value": as_of.isoformat()},
        {"metric": "rows_read", "value": str(rows_read)},
        {"metric": "unique_requests", "value": str(len(requests))},
        {"metric": "duplicate_rows_collapsed", "value": str(rows_read - len(requests))},
        {"metric": "routed", "value": str(len(routed))},
        {"metric": "review", "value": str(len(review))},
        {"metric": "alerts", "value": str(len(alerts))},
        {"metric": "support", "value": str(len(support))},
        {"metric": "existing_conversations", "value": str(len(existing))},
        {"metric": "customer_requests", "value": str(len(customer))},
        {"metric": "self_serve", "value": str(sum(1 for r in self_serve if r["handled_by"] == SELF_SERVE))},
        {"metric": "sales_agent", "value": str(sum(1 for r in self_serve if r["handled_by"] == SALES_AGENT))},
        {"metric": "new_companies", "value": str(sum(1 for r in routed if not r["account_id"]))},
    ] + [{"metric": f"review:{code}", "value": str(n)} for code, n in sorted(counts.items())]
    support.sort(key=lambda r: r["request_id"])
    messages.sort(key=lambda r: r["request_id"])
    existing.sort(key=lambda r: r["request_id"])
    customer.sort(key=lambda r: r["request_id"])
    context.sort(key=lambda r: r["request_id"])
    self_serve.sort(key=lambda r: r["request_id"])
    return InboundResult(
        as_of, routed, review, alerts, summary, support, messages, existing, customer, context, self_serve
    )


def _outcome_text(outcome: dict) -> str:
    """What happened to a request, in a few words, for request_context.csv and the demo tables."""
    kind = outcome["kind"]
    if kind == "route":
        how = " by round robin" if outcome["round_robin"] else ""
        how += " (domain match)" if not outcome["contact_id"] and outcome["account_id"] else ""
        label = f"{outcome['label']}: " if outcome["label"] else ""
        return f"{label}routed to {outcome['owner_id']}{how}"
    if kind == "support":
        return "Support"
    if kind == "self_serve":
        return f"small org: {outcome['handled_by']}, no rep"
    if kind == "existing_conversation":
        return f"existing conversation: {outcome['owner_id'] or 'no single current AE'}"
    if kind == "customer_request":
        return f"CSM: {outcome['cs_owner_id'] or 'none assigned'}"
    return f"RevOps review: {outcome['reason_code']}"


def request_dates(requests: list[Request], data: ev.V2Data, s: V2Settings) -> dict[str, list[date]]:
    """account_id -> the dates of its Talk to Sales requests (2026-12-31, for the ``admin_clicks`` signal), matched by
    this matcher: a known contact, or a domain only one account claims. What was asked doesn't matter here, so the
    need is left out; a request the matcher can't match to one account counts for nobody. It routes nothing."""
    by_email: dict[str, list[str]] = {}
    for cid, contact in data.contacts.items():
        if email := contact["email"].strip().lower():
            by_email.setdefault(email, []).append(cid)
    out: dict[str, list[date]] = {}
    for req in requests:
        aid = _outcome(replace(req, stated_need="", other_text=""), s.as_of, data, s, by_email, {}).get("matched", "")
        if aid:
            out.setdefault(aid, []).append(date.fromisoformat(req.received_date.strip()))
    return out


def is_expansion(req: Request, s: V2Settings) -> str:
    """For an Enterprise customer only: what makes the request an expansion request, or "" when nothing does.
    The help topic is one of ``v2.expansion_help_topics``, or the stated need, Other text or "anything else" has
    a ``v2.expansion_keywords`` word or phrase (whole words, ignoring case). Expansion plus another need is
    still expansion; a billing question alone is not (billing is not on the list)."""
    if req.help_topic.strip() in s.expansion_help_topics:
        return f"help topic {req.help_topic.strip()!r}"
    for name in ("stated_need", "other_text", "anything_else"):
        text = " ".join(getattr(req, name).split()).casefold()
        for word in s.expansion_keywords:
            if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text):
                return f"{name.replace('_', ' ')} says {word!r}"
    return ""


def request_text(req: Request, s: V2Settings) -> str:
    """A request in its own words, for its alert (2026-12-31): the stated needs, with Other's text in place of "Other",
    the anything-else answer, and the help topic when it is an expansion one. With none of those, what was picked on the
    form: the request type or the help topic."""
    parts = [p for p in _need_parts(req.stated_need) if p.casefold() != s.stated_need_other.casefold()]
    parts += [req.other_text, req.anything_else]
    parts += [req.help_topic] if req.help_topic.strip() in s.expansion_help_topics else []
    parts = [" ".join(p.split()) for p in parts]
    text = "; ".join(dict.fromkeys(p for p in parts if p))
    return text or req.request_type.strip() or req.help_topic.strip() or "no need given"


def cs_owner_on(assignments: list[dict], account_id: str, as_of: date) -> str:
    """The account's current cs owner (the CSM), "" for none, or several joined by ";"."""
    return ";".join(
        sorted(
            {
                a["owner_id"]
                for a in assignments
                if a["account_id"] == account_id
                and a["role"] == "cs"
                and a["start"] <= as_of
                and (a["end"] is None or a["end"] >= as_of)
            }
        )
    )


def classify_other(text: str, s: V2Settings) -> str:
    """ "sales", "support" or "unclear" for the free text behind a stated need of Other: whole words or phrases
    from ``v2.other_need_keywords``, ignoring case. One list only decides; neither or both is unclear."""
    folded = " ".join(text.split()).casefold()

    def hit(words: tuple[str, ...]) -> bool:
        return any(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", folded) for w in words)

    sales, support = hit(s.other_sales_keywords), hit(s.other_support_keywords)
    if sales and not support:
        return "sales"
    if support and not sales:
        return "support"
    return "unclear"


def need_display(req: Request, s: V2Settings) -> str:
    """The stated need as the requester gave it, with Other shown with its free text: "Other (text)"."""
    text = req.other_text.strip() or "no text given"
    parts = [
        f"{p} ({text})" if p.casefold() == s.stated_need_other.casefold() else p for p in _need_parts(req.stated_need)
    ]
    return "; ".join(parts)


def _thousands(value: str) -> str:
    return f"{int(value):,}" if str(value).isdigit() else str(value)


def _message(
    req: Request, outcome: dict, data: ev.V2Data, metrics: dict[str, dict], s: V2Settings, context: dict
) -> dict:
    """One mock message (email and Slack) for a routed request, or for one whose account already has an owner, as
    labeled lines. Never sent: a local file only."""
    aid, owner = outcome["account_id"], outcome["owner_id"]
    new = outcome.get("new_company", "")  # 2026-12-31: no CRM account; nothing below is from account data
    company_name = req.company_name.strip() or new
    account = data.accounts[aid] if aid else {"account_name": company_name, "employee_count": ""}
    name = req.requester_name.strip() or "name not given"
    title = context["job_title"] or "title not given"
    source = context["department_source"]
    dept = f"{context['department']} (from the {source})" if context["department"] else "department not given"
    signed_up = sum(1 for c in data.contacts.values() if c["account_id"] == aid) if aid else 0
    m = metrics.get(aid, {})
    employees = account["employee_count"].strip()
    size = f"{int(employees):,} employees" if employees.isdigit() else "employee count unknown"
    who = "known contact" if outcome["contact_id"] else "not a known contact: no Wispr Flow sign-up in the data"
    alert_type = outcome.get("alert_type", "")  # an owner alert (2027-01-01)
    if not alert_type and (outcome["listed"] or outcome.get("expansion")):
        alert_type = STATED_NEED_ALERT
    alert = "yes" if alert_type else "no"
    need = need_display(req, s) or ("not given" if "alert_type" in outcome else "")
    active = _thousands(m.get("active_contacts_window", "?"))
    lookup = context["lookup"]

    def answer(value: str) -> str:
        return value or "not answered"

    found = lookup in ("found", "from the request")
    linkedin = f"; LinkedIn {context['linkedin_url']}" if context["linkedin_url"] else ""
    if lookup == "found":
        company = (
            f"{account['account_name']}; {context['industry'] or 'industry not found'}; "
            f"{context['country'] or 'country not found'}; website {context['company_website'] or 'not found'}"
        )
    else:
        company = f"{account['account_name']}; lookup {lookup}"
    if new:
        company += f"; new company: no CRM account for {new} (none created; a person confirms)"
    size_check = context["company_size_check"]
    form_size = answer(context["company_size"]) + (f" ({size_check})" if context["company_size"] else "")
    label = f"{outcome['label']}: " if outcome["label"] else ""
    if not (found or source == "contact record"):
        dept = "department " + lookup
    usage = f"Usage: {size}, {signed_up:,} users signed up, {active} active in the last {s.active_window_days} days"
    if new:
        usage = (
            f"Usage: a new company, none in the data: 0 users signed up, 0 active in the last "
            f"{s.active_window_days} days; company size {answer(context['company_size'])} on the form"
        )
    if req.request_type.strip():  # the newer request files (2026-12-31)
        later = [f"company {req.company_name.strip()}"] if req.company_name.strip() else []
        later += [f"company size {form_size}"] if context["company_size"] else []
        later += [f"details {context['anything_else']}"] if context["anything_else"] else []
        form = "; ".join([f"request type {req.request_type.strip()}", *later])
    else:
        form = (
            f"role {answer(context['role'])}; company size {form_size}; number of users "
            f"{answer(context['number_of_users'])}; help topic {answer(context['help_topic'])}; anything else "
            f"{answer(context['anything_else'])}"
        )
    lines = [
        f"[Mock, not sent: {CHANNELS} to {owner}] {label}Talk to Sales request {req.request_id} from "
        f"{account['account_name']} ({aid or 'no CRM account'}, {_segment_name(outcome['segment'])})",
        f"Why you: {outcome['why']}",
        f"Need: {need}{f' ({ALERT_NAMES[alert_type]})' if alert_type else ''}",
        f"Requester: {name}, {title if found else 'title ' + lookup}, {dept}, {outcome['email']} ({who}){linkedin}",
        f"Form answers: {form}",
        f"Company: {company}",
        usage,
        f"Plans on this domain: {context['plans_on_domain']}",
        f"Last closed lost: {context['last_closed_lost']}",
    ]
    pause = outcome.get("pause")
    if pause:  # 2026-12-31: the closed lost pause; this request still comes to the AE
        lines.append(
            f"Closed lost recently: {pause['close'].isoformat()}, {pause['loss_reason']} "
            f"({(s.as_of - pause['close']).days} days ago, within the {_pause_window(pause)}: no high-intent or "
            f"high-fit alert until {pause['until'].isoformat()}; this request still comes to you)"
        )
    return {
        "request_id": req.request_id,
        "owner_id": owner,
        "account_id": aid,
        "account_name": account["account_name"],
        "segment": outcome["segment"],
        "requester_name": name,
        "job_title": title,
        "department": context["department"] or "department not given",
        "email": outcome["email"],
        "why_this_ae": outcome["why"],
        "stated_need": need,
        "alert": alert,
        "label": outcome["label"],
        "channels": CHANNELS,
        "sent": "no",
        "message": "\n".join(lines),
    }


def _need_parts(raw: str) -> list[str]:
    """The needs in one request cell: split on ";", trimmed, empty parts dropped."""
    return [part.strip() for part in raw.split(";") if part.strip()]


def split_needs(raw: str, s: V2Settings) -> tuple[list[str], list[str]]:
    """(listed, unclear) needs in one request cell. A part is listed when it matches a configured need,
    ignoring case and edge spaces, other than ``stated_need_other``; ``Other`` and anything not on the
    list are unclear (kept as written). Listed needs come back in their configured spelling."""
    canonical = {need.casefold(): need for need in s.stated_need_list}
    listed, unclear = [], []
    for part in _need_parts(raw):
        need = canonical.get(part.casefold())
        if need is None or need == s.stated_need_other:
            unclear.append(part)
        elif need not in listed:
            listed.append(need)
    return listed, unclear


def _segment_name(segment: str) -> str:
    return segment or "no segment: invalid employee count"


def _need_alert(account_id: str, acc: dict, s: V2Settings) -> dict:
    """One stated_need alert for an account: every need its segment alerts on once, in config order, with
    its latest date and the requests that stated it on that date. Listed needs the segment doesn't alert on,
    and unclear parts, are named too, never dropped."""
    if acc["expansion"]:
        return _expansion_alert(account_id, acc)
    order = [n for n in s.stated_need_list if n in acc["needs"]]
    dated = [(n, acc["needs"][n]["date"].isoformat(), sorted(acc["needs"][n]["ids"])) for n in order]
    word = "need" if len(dated) == 1 else "needs"
    domain_ids = sorted(acc["domain_ids"])
    new = acc["new_company"]
    who = "known contacts"
    if domain_ids:
        who = "a domain match" if acc["ids"] == acc["domain_ids"] else "known contacts and a domain match"
    on = account_id
    if new:  # 2026-12-31: keyed by the email domain; there is no account
        who, on, account_id = "a new company", f"{new}, no CRM account", ""
    reason = f"stated {word} from {who} on {on} ({_segment_name(acc['segment'])}): " + "; ".join(
        f"{n} ({d}; {', '.join(ids)})" for n, d, ids in dated
    )
    if domain_ids:
        reason += f"; domain match, not a known contact: {', '.join(domain_ids)}"
    if acc["quiet"]:
        reason += f"; not an alert need for {_segment_name(acc['segment'])}: " + ", ".join(
            f"{need} ({rid})" for need, rid in acc["quiet"]
        )
    for label in ("sales-facing", "support", "unclear"):  # each other part, sorted (Other by its text)
        parts = [f"{part} ({rid})" for kind, part, rid in acc["unclear"] if kind == label]
        if parts:
            reason += f"; also stated, {label}: " + ", ".join(parts)
    return {
        "alert_type": STATED_NEED_ALERT,
        "account_id": account_id,
        "owner_id": acc["owner"],
        "segment": acc["segment"],
        "stated_needs": "; ".join(f"{n} ({d})" for n, d, _ in dated),
        "received_date": max(d for _, d, _ in dated),
        "request_ids": ";".join(sorted(acc["ids"])),
        "reason": reason,
        "new_company_domain": new,
    }


def _expansion_alert(account_id: str, acc: dict) -> dict:
    """The one stated_need alert a Closed Won account can have (2026-12-31): its expansion requests, labeled, each in
    its own words."""
    asked = sorted(acc["expansion"], key=lambda e: e[2])
    word = "request" if len(asked) == 1 else "requests"
    reason = f"expansion {word} from a Closed Won account, {account_id} ({_segment_name(acc['segment'])}): "
    reason += "; ".join(f"{text} ({day.isoformat()}; {rid})" for text, day, rid in asked)
    if acc["domain_ids"]:
        reason += f"; domain match, not a known contact: {', '.join(sorted(acc['domain_ids']))}"
    return {
        "alert_type": STATED_NEED_ALERT,
        "account_id": account_id,
        "owner_id": acc["owner"],
        "segment": acc["segment"],
        "stated_needs": "Expansion: " + "; ".join(f"{text} ({day.isoformat()})" for text, day, _ in asked),
        "received_date": max(day for _, day, _ in asked).isoformat(),
        "request_ids": ";".join(rid for _, _, rid in asked),
        "reason": reason,
        "new_company_domain": "",
    }


def _owner_alert(account_id: str, asked: list[tuple[Request, dict]], s: V2Settings) -> dict:
    """The one alert (2027-01-01) to whoever already has the account, for every request on it in this run, each in its
    own words: the AE of an open opportunity (stated_need), or the CSM of a Closed Won account (customer_request)."""
    asked = sorted(asked, key=lambda a: a[0].request_id)
    first = asked[0][1]
    said = [(request_text(req, s), o["received"].isoformat(), req.request_id) for req, o in asked]
    word = "request" if len(said) == 1 else "requests"
    reason = f"{word} on {account_id} ({_segment_name(first['segment'])}), {first['status_text']}: "
    reason += "; ".join(f"{text} ({day}; {rid})" for text, day, rid in said)
    if domain_ids := [req.request_id for req, o in asked if not o["contact_id"]]:
        reason += f"; domain match, not a known contact: {', '.join(domain_ids)}"
    return {
        "alert_type": first["alert_type"],
        "account_id": account_id,
        "owner_id": first["alert_to"],
        "segment": first["segment"],
        "stated_needs": "; ".join(f"{text} ({day})" for text, day, _ in said),
        "received_date": max(day for _, day, _ in said),
        "request_ids": ";".join(rid for _, _, rid in said),
        "reason": reason,
        "new_company_domain": "",
    }


def _owner_missing(account_id: str, asked: list[tuple[Request, dict]]) -> dict:
    """RevOps' row (2027-01-01) when nobody can be alerted: no current AE or CSM, or more than one. One per account;
    each request keeps its own outcome, so this is not a second one."""
    reqs = sorted((req for req, _ in asked), key=lambda q: q.request_id)
    first = asked[0][1]
    ids = [q.request_id for q in reqs]
    return {
        "request_id": ";".join(ids),
        "lines": ";".join(str(n) for n in sorted(n for q in reqs for n in q.lines)),
        "duplicate_count": "",
        "email": "",
        "reason_code": OWNER_MISSING,
        "detail": f"{account_id}, {first['status_text']}: {first['nobody']}, so nobody was alerted about "
        f"{', '.join(ids)}; never guessed: RevOps decides who gets it",
        "candidate_accounts": account_id,
    }


def _review(email: str, code: str, detail: str, candidates: list[str] | tuple[str, ...] = ()) -> dict:
    return {
        "kind": "review",
        "email": email,
        "reason_code": code,
        "detail": detail,
        "candidate_accounts": ";".join(sorted(candidates)),
    }


def _need_kind(req: Request, s: V2Settings) -> tuple[list[str], list[str], str]:
    """(listed, unclear, other_kind): other_kind sorts a need of Other alone by its text ("" otherwise)."""
    listed, unclear = split_needs(req.stated_need, s)
    other_kind = ""
    if unclear and not listed and all(p.casefold() == s.stated_need_other.casefold() for p in unclear):
        other_kind = classify_other(req.other_text, s)
    return listed, unclear, other_kind


def _new_company_domain(req: Request, data: ev.V2Data, s: V2Settings, by_email: dict[str, list[str]]) -> str:
    """The email domain when this request is from a new company that routes to an AE (2026-12-31), else "": a
    complete request on or before as-of, a well-formed address no contact has, on a domain that isn't personal or
    shared and that no account claims (``no_match`` until then), with a need that routes (not Support, not an
    unclear Other or unlisted need)."""
    if not s.route_new_company or not (req.request_id and req.received_date.strip() and req.email.strip()):
        return ""
    try:
        if date.fromisoformat(req.received_date.strip()) > s.as_of:
            return ""
    except ValueError:
        return ""
    email = normalize_email(req.email)
    if email is None or by_email.get(email):
        return ""
    domain = email.rpartition("@")[2]
    if domain in s.personal_domains or data.domains.get(domain):
        return ""
    if is_small(size_high_end(req.company_size), s):
        return ""  # 2026-12-31: a small org goes to no AE
    listed, unclear, other_kind = _need_kind(req, s)
    if other_kind == "support" or (unclear and not listed and other_kind != "sales"):
        return ""
    return domain


def _new_company_firsts(
    requests: list[Request], data: ev.V2Data, s: V2Settings, by_email: dict[str, list[str]]
) -> dict[str, Request]:
    """New domain -> its earliest routable request (by received date, then request ID): its company_size sets the
    segment, and so the AE, for every request from that domain in this run."""
    firsts: dict[str, Request] = {}
    for req in requests:
        domain = _new_company_domain(req, data, s, by_email)
        if domain:
            key = (date.fromisoformat(req.received_date.strip()), req.request_id)
            first = firsts.get(domain)
            if first is None or key < (date.fromisoformat(first.received_date.strip()), first.request_id):
                firsts[domain] = req
    return firsts


def size_low_end(option: str) -> str:
    """The low end of a company_size option, as an employee count: "51-99" -> "51", "10000+" -> "10000", "" -> ""."""
    return option.strip().rstrip("+").partition("-")[0]


def size_high_end(option: str) -> str:
    """The high end of a company_size option: "51-99" -> "99"; "10000+" (no high end) -> "10000"; "" -> ""."""
    low, _, high = option.strip().rstrip("+").partition("-")
    return high or low


def is_small(employees: str, s: V2Settings) -> bool:
    """``v2.small_orgs`` (2026-12-31, a placeholder): a valid count, in that segment, under the limit. A missing or an
    invalid count is not small: nobody is turned away on a guess."""
    if not s.small_org_segment:
        return False
    size, _ = segment_for(employees, s)
    return size.status == SIZE_OK and size.band == s.small_org_segment and size.employees < s.small_org_under


def _small_org(req: Request, email: str, cid: str, aid: str, size: str, match: str, s: V2Settings) -> dict:
    """A small org's request: a listed or a sales-facing need goes to the automated sales agent, anything else to
    self-serve. (Support requests went to Support before this.)"""
    listed, _, other_kind = _need_kind(req, s)
    agent = bool(listed) or other_kind == "sales"
    why = "it names a sales need" if agent else "no sales need named"
    return {
        "kind": "self_serve",
        "email": email,
        "contact_id": cid,
        "account_id": aid,
        "size": size,
        "handled_by": SALES_AGENT if agent else SELF_SERVE,
        "detail": f"{match}; {size} employees, under {s.small_org_under} in {s.small_org_segment}: no rep, to protect "
        f"AE time; {SALES_AGENT + ' (automated, proposed)' if agent else SELF_SERVE}, because {why}",
    }


def _route_new_company(
    req: Request,
    received: date,
    email: str,
    domain: str,
    first: Request,
    data: ev.V2Data,
    s: V2Settings,
    listed: list[str],
    unclear: list[str],
    other_kind: str,
    turns: dict[str, int],
    new_aes: dict[str, str],
) -> dict:
    """A new company (2026-12-31, placeholders): no CRM account, so the segment comes from the earliest request's
    company_size on the form (blank: the default segment), and the AE from that segment's round robin; a later
    request from the same domain gets the same AE. Nothing is written to the account data."""
    size, rules = segment_for(size_low_end(first.company_size), s)
    band = size.band or ""
    form_size = first.company_size.strip() or "not answered"
    basis = f"company size {form_size} on {first.request_id}" if first.company_size.strip() else "no company size"
    pool = [o for o, seg in data.owner_segments.items() if seg == band and data.owners.get(o) == "sales"]
    if not pool:
        return _review(email, "no_match", f"new company on {domain}, {band or 'no segment'}: no AE covers it")
    reused = domain in new_aes
    if reused:
        owner = new_aes[domain]
        how = f"{owner}, the AE this run's earlier request from {domain} got"
    else:
        turn = turns.get(band, 0)
        turns[band] = turn + 1
        owner = new_aes[domain] = pool[turn % len(pool)]
        how = f"{owner} by round robin among {band} AEs (mock assignment; a person confirms)"
    reason = (
        f"new company, no CRM account: no contact has this email and no account claims {domain}; segment {band} from "
        f"{basis}{'' if first.company_size.strip() else ' (the default segment)'}; {how}; no account created"
    )
    if req.company_size.strip() != first.company_size.strip():
        reason += (
            f"; company size {req.company_size.strip() or 'not answered'} here differs from "
            f"{first.request_id}'s {form_size}: the segment and AE come from the earliest request, {first.request_id}"
        )
    picked = "you have this run's earlier request from it" if reused else f"picked by round robin among {band} AEs"
    why = f"a new company ({domain}, no CRM account, {band}); {picked} (mock; a person confirms)"
    alerting = [n for n in listed if n in rules.stated_need_alerts]
    quiet = [n for n in listed if n not in rules.stated_need_alerts]
    if quiet:
        verb = "is not an alert need" if len(quiet) == 1 else "are not alert needs"
        word = "need" if len(quiet) == 1 else "needs"
        reason += f"; stated {word} {', '.join(quiet)} {verb} for {band}"
    if other_kind == "sales":
        reason += f"; stated need {need_display(req, s)} is sales-facing: routed with no alert (Other never alerts)"
    return {
        "kind": "route",
        "received": received,
        "listed": alerting,
        "quiet": quiet,
        "unclear": [] if other_kind == "sales" else unclear,
        "segment": band,
        "mismatch": "",
        "email": email,
        "contact_id": "",
        "account_id": "",
        "owner_id": owner,
        "reason": reason,
        "why": why,
        "label": NEW_COMPANY,
        "round_robin": True,
        "new_company": domain,
    }


def _outcome(
    req: Request,
    as_of: date,
    data: ev.V2Data,
    s: V2Settings,
    by_email: dict[str, list[str]],
    turns: dict[str, int],
    firsts: dict[str, Request] | None = None,
    new_aes: dict[str, str] | None = None,
) -> dict:
    raw_email = req.email.strip()
    missing = [
        name
        for name, value in (("request_id", req.request_id), ("received_date", req.received_date), ("email", req.email))
        if not value.strip()
    ]
    if missing:
        return _review(raw_email, "incomplete_request", f"blank {', '.join(missing)}")
    try:
        received = date.fromisoformat(req.received_date.strip())
    except ValueError:
        return _review(raw_email, "malformed_request", f"received_date {req.received_date.strip()!r} is not a date")
    if received > as_of:
        return _review(raw_email, "received_after_as_of", f"received {received}, after routing as-of {as_of}")
    email = normalize_email(req.email)
    if email is None:
        return _review(raw_email, "malformed_email", f"{raw_email!r} is not one well-formed email address")

    domain = email.rpartition("@")[2]
    personal = domain in s.personal_domains
    claimed = [] if personal else data.domains.get(domain, [])
    contacts = sorted(by_email.get(email, []))

    listed, unclear, other_kind = _need_kind(req, s)
    if other_kind == "support":  # Support, not Sales: whoever sent it
        linked = [data.contacts[c]["account_id"] for c in contacts if data.contacts[c]["account_id"]]
        return {
            "kind": "support",
            "email": email,
            "account_id": linked[0] if len(contacts) == 1 and linked else "",
            "matched": linked[0] if len(contacts) == 1 and linked else "",
            "detail": f"stated need {need_display(req, s)} is a support matter: for Support, not Sales",
        }

    if len(contacts) >= 2:
        accounts = sorted({data.contacts[c]["account_id"] for c in contacts if data.contacts[c]["account_id"]})
        unlinked = sum(1 for c in contacts if not data.contacts[c]["account_id"])
        note = f"; {unlinked} unassociated" if unlinked else ""
        return _review(
            email,
            "duplicate_identity",
            f"{len(contacts)} contact rows share this email ({', '.join(contacts)}{note}); no contact or owner chosen",
            accounts,
        )
    if len(contacts) == 1:
        cid = contacts[0]
        aid = data.contacts[cid]["account_id"]
        if not aid:
            where = "a personal or shared mail domain" if personal else _domain_note(domain, claimed)
            return _review(
                email,
                "unassociated_contact",
                f"contact {cid} has no account link, so it is not a known match; {where}",
                claimed,
            )
        return _route_to(
            req,
            received,
            email,
            cid,
            aid,
            f"known contact {cid} (exact email match) on {aid}",
            data,
            s,
            listed,
            unclear,
            other_kind,
            turns,
        )

    if (
        not personal and len(claimed) == 1 and s.route_unique_domain
    ):  # 2026-12-30: a domain claimed by exactly one account routes there, as a domain match
        aid = claimed[0]
        match = (
            f"no contact has this email; domain {domain} is claimed only by {aid} (a domain match, not a known contact)"
        )
        return _route_to(req, received, email, "", aid, match, data, s, listed, unclear, other_kind, turns)

    if personal:
        return _review(
            email, "personal_domain", f"no contact has this email; {domain} is a personal or shared mail domain"
        )
    if len(claimed) >= 2:
        return _review(
            email, "ambiguous_domain", f"no contact has this email; {_domain_note(domain, claimed)}", claimed
        )
    if len(claimed) == 1:
        return _review(
            email, "unique_domain_only", f"no contact has this email; {_domain_note(domain, claimed)}", claimed
        )
    if s.route_new_company and is_small(size_high_end(req.company_size), s):  # 2026-12-31: before any AE or review
        match = f"new company, no CRM account: no account claims {domain}"
        return _small_org(req, email, "", "", req.company_size.strip(), match, s)
    if s.route_new_company and unclear and not listed and other_kind != "sales":  # a new company, need unclear
        return _review(
            email,
            "need_unclear",
            f"stated need {need_display(req, s)!r} is not a listed need; a new company: no contact has this email "
            f"and no account claims {domain}",
        )
    if firsts and domain in firsts:  # 2026-12-31: a new company, with a need that routes
        return _route_new_company(
            req, received, email, domain, firsts[domain], data, s, listed, unclear, other_kind, turns, new_aes
        )
    return _review(email, "no_match", f"no contact has this email and no account claims {domain}")


def _route_to(
    req: Request,
    received: date,
    email: str,
    cid: str,
    aid: str,
    match: str,
    data: ev.V2Data,
    s: V2Settings,
    listed: list[str],
    unclear: list[str],
    other_kind: str,
    turns: dict[str, int],
) -> dict:
    """A request matched to one account (a known contact, or a domain match). First the account's status from
    the mock opportunities (2026-12-30): an Open opportunity is an existing conversation, and an Enterprise
    customer's request is for its CSM unless it is an expansion request; either way that owner is alerted. Otherwise
    route to the account's Sales owner, or a round-robin AE when it has none; review when the owner or the
    need is unclear."""
    result = _route_or_review(req, received, email, cid, aid, match, data, s, listed, unclear, other_kind, turns)
    result["matched"] = aid
    return result


def _route_or_review(req, received, email, cid, aid, match, data, s, listed, unclear, other_kind, turns) -> dict:
    who = f"known contact {cid} on {aid}" if cid else f"domain match on {aid}"
    owner, status, detail = sales_owner_on(data.assignments, aid, s.as_of)
    account_status, opportunity = ev.account_status(data, aid)
    current_ae = owner if status == "ok" else ""
    segment = segment_for(data.accounts[aid]["employee_count"], s)[0].band or ""
    if account_status == ev.OPEN_OPPORTUNITY:
        close = opportunity["close"]
        when = "overdue" if close < s.as_of else "expected"
        status_text = f"open opportunity, {when} close {close}"
        return {
            "kind": "existing_conversation",
            "received": received,
            "segment": segment,
            "alert_type": STATED_NEED_ALERT,
            "alert_to": current_ae,
            "nobody": detail,
            "status_text": status_text,
            "why": f"you have the open opportunity on {aid} ({when} close {close})",
            "label": EXISTING_CONVERSATION,
            "email": email,
            "contact_id": cid,
            "account_id": aid,
            "owner_id": current_ae,
            "expected_close_date": close.isoformat(),
            "detail": f"{match}; {status_text}: an existing sales conversation; {detail}; no new assignment or "
            f"opportunity; {f'{current_ae} gets an alert' if current_ae else NOBODY_ALERTED}",
        }
    expansion = ""
    if account_status == ev.ENTERPRISE_CUSTOMER:
        expansion = is_expansion(req, s)
        won = opportunity["close"].isoformat()
        if not expansion:
            cs = cs_owner_on(data.assignments, aid, s.as_of)
            csm = "" if ";" in cs else cs  # two current CSMs: nobody is picked
            status_text = f"Closed Won {won}, not an expansion request"
            return {
                "kind": "customer_request",
                "received": received,
                "segment": segment,
                "alert_type": CUSTOMER_REQUEST_ALERT,
                "alert_to": csm,
                "nobody": f"{len(cs.split(';'))} current CSMs on {s.as_of} ({cs.replace(';', ', ')})"
                if cs
                else f"no current CSM on {s.as_of}",
                "status_text": status_text,
                "why": f"you are {aid}'s CSM ({status_text})",
                "label": CUSTOMER_REQUEST,
                "email": email,
                "contact_id": cid,
                "account_id": aid,
                "cs_owner_id": cs,
                "owner_id": current_ae,
                "won_date": won,
                "detail": f"{match}; Enterprise customer (Closed Won {won}), not an expansion request: for its "
                f"CSM ({cs or 'none assigned'}); {detail}; no new assignment or opportunity; "
                f"{f'{csm} gets an alert' if csm else NOBODY_ALERTED}",
            }
    employees = data.accounts[aid]["employee_count"]
    if not expansion and is_small(employees, s):  # 2026-12-31: whoever owns the account
        return _small_org(req, email, cid, aid, employees.strip(), match, s)
    size, rules = segment_for(employees, s)  # the same lookup as the evaluator
    pool = []
    if status in ("sales_owner_missing", "sales_owner_gap") and s.round_robin_unowned and size.band:
        pool = [o for o, seg in data.owner_segments.items() if seg == size.band and data.owners.get(o) == "sales"]
    if status != "ok" and not pool:
        return _review(email, status, f"{who}; {detail}", [aid])
    if not expansion and unclear and not listed and other_kind != "sales":  # a need was stated, none clear
        return _review(
            email,
            "need_unclear",
            f"stated need {need_display(req, s)!r} is not a listed need; {who}; {detail}",
            [aid],
        )
    if status == "ok":
        why = (
            f"you are {aid}'s current Sales owner"
            if cid
            else f"the sender's domain belongs only to {aid}, and you are its current Sales owner"
        )
        owner_note = detail
    else:
        turn = turns.get(size.band, 0)
        turns[size.band] = turn + 1
        owner = pool[turn % len(pool)]
        owner_note = f"{detail}; {owner} by round robin among {size.band} AEs (mock assignment; a person confirms)"
        why = (
            f"{aid} has no Sales owner, so you were picked by round robin among {size.band} AEs "
            "(mock; a person confirms)"
        )
    reason = f"{match}; {owner_note}"
    pause = ev.closed_lost_pause(data, aid, s)  # 2026-12-31: routes as usual; the pause still holds the rest
    if pause:
        reason += (
            f"; closed lost recently ({pause['close']}, {pause['loss_reason']}, within the {_pause_window(pause)}): "
            "routed as usual; the high-intent and high-fit alerts stay paused until "
            f"{pause['until']}"
        )
    if expansion:  # an Enterprise customer asking for more: the AE, with an alert labeled as expansion
        reason += (
            f"; Enterprise customer (Closed Won {opportunity['close']}): expansion request ({expansion}), "
            "routed with a stated-need alert"
        )
        why = f"expansion request from an Enterprise customer; {why}"
        alerting, quiet, unclear = [], [], []
    else:
        alerting = [n for n in listed if n in rules.stated_need_alerts]
        quiet = [n for n in listed if n not in rules.stated_need_alerts]  # listed, but not for this segment
    if quiet:
        verb = "is not an alert need" if len(quiet) == 1 else "are not alert needs"
        word = "need" if len(quiet) == 1 else "needs"
        reason += f"; stated {word} {', '.join(quiet)} {verb} for {_segment_name(size.band or '')}"
    if other_kind == "sales" and not expansion:
        reason += f"; stated need {need_display(req, s)} is sales-facing: routed with no alert (Other never alerts)"
    return {
        "kind": "route",
        "received": received,
        "listed": alerting,
        "quiet": quiet,
        "unclear": [] if other_kind == "sales" else unclear,
        "segment": size.band or "",
        "mismatch": ev.owner_mismatch(owner, "ok", size, data.owner_segments, subject=aid) if status == "ok" else "",
        "email": email,
        "contact_id": cid,
        "account_id": aid,
        "owner_id": owner,
        "reason": reason,
        "why": why,
        "label": EXPANSION if expansion else "",
        "expansion": request_text(req, s) if expansion else "",
        "round_robin": status != "ok",
        "pause": pause,
    }


def _pause_window(pause: dict) -> str:
    return f"account owner's {pause['window']}-day pause" if pause["own_window"] else f"{pause['window']}-day pause"


def _domain_note(domain: str, claimed: list[str]) -> str:
    if not claimed:
        return f"no account claims {domain}"
    return f"{domain} is claimed by {', '.join(claimed)} (a candidate, not proof)"


# --- output ---------------------------------------------------------------------------------------------


def write_inbound_outputs(result: InboundResult, out_dir: Path | str, input_dirs: list[Path]) -> Path:
    tables = {
        "routed.csv": (ROUTED_COLUMNS, result.routed),
        "inbound_review.csv": (REVIEW_COLUMNS, result.review),
        "alerts.csv": (ALERT_COLUMNS, result.alerts),
        "summary.csv": (SUMMARY_COLUMNS, result.summary),
        "support.csv": (SUPPORT_COLUMNS, result.support),
        "mock_messages.csv": (MESSAGE_COLUMNS, result.messages),
        "existing_conversations.csv": (EXISTING_COLUMNS, result.existing),
        "customer_requests.csv": (CUSTOMER_COLUMNS, result.customer),
        "self_serve.csv": (SELF_SERVE_COLUMNS, result.self_serve),
        "request_context.csv": (ctx.CONTEXT_COLUMNS, result.context),
    }
    return ev.write_new_folder(Path(out_dir), input_dirs, tables, lambda p: _open_new(p))


def _open_new(path: Path):
    return path.open("x", newline="")


def run(
    data_dir: Path,
    requests_path: Path,
    settings: V2Settings,
    as_of: date,
    out_dir: Path,
    enrichment_path: Path | None = None,
) -> tuple[InboundResult, Path]:
    """Load everything and check it before writing anything, then write the outputs. ``enrichment_path``: the
    synthetic lookup (display only); without it every request shows "not looked up"."""
    s = replace(settings, as_of=as_of)
    requests, rows_read = load_requests(requests_path)
    check_form_options(requests, requests_path, s)
    lookup = None
    if enrichment_path is not None:
        lookup = ctx.load_enrichment(enrichment_path, {r.request_id for r in requests})
        requests = [  # these files have no name: it comes from the lookup
            replace(r, requester_name=r.requester_name or lookup.get(r.request_id, {}).get("full_name", ""))
            for r in requests
        ]
    data = ev.load_v2_data(data_dir, s)
    result = route_requests(requests, rows_read, data, s, lookup)
    dirs = [Path(data_dir), Path(requests_path).parent] + ([Path(enrichment_path).parent] if enrichment_path else [])
    path = write_inbound_outputs(result, out_dir, dirs)
    return result, path
