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
   a unique domain is not routed. There is no new-account or segment routing.

Whatever sends a request to review, a stated need given with it is added to the detail
("; stated need: SCIM"); no alert is made for it.

**Owner from another segment (2026-12-29).** When an account that requests routed to has a current Sales
owner who covers another segment (``owners.csv``), one ``owner_segment_mismatch`` row per account goes to
``inbound_review.csv`` for RevOps, naming those requests. The requests still route to that owner; nothing is
reassigned automatically. So besides one outcome per request, the review file can hold these account rows.

**Stated-need alerts (``alerts.csv``).** At most one ``stated_need`` alert per account per run, to the
Sales owner the requests routed to, with the account's segment in its own column and in the reason. It
lists every need the segment alerts on from every routed request on the account,
each once, in config order, with its latest received date and the requests that stated it on that date;
``received_date`` is the latest of those dates and ``request_ids`` names every contributing request. The
data has no plan field, so the prototype treats every account as being on the Growth plan. This alert is
separate from the Day 4 adoption (hot) alert in ``evaluate.py``, which is unchanged.

**Output.** ``routed.csv``, ``inbound_review.csv``, ``alerts.csv`` and ``summary.csv`` in a new folder this run creates,
outside the data folder, the requests file's folder and their subfolders. Files are created
exclusively and written one at a time (not atomically as a set); on failure the error names every
file already created and nothing is deleted.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from pql_scorer.v2 import evaluate as ev
from pql_scorer.v2.settings import V2Settings, segment_for

REQUEST_COLUMNS = ["request_id", "received_date", "email", "company_name", "stated_need"]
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
]
SUMMARY_COLUMNS = ["metric", "value"]
OUTPUT_FILES = {
    "routed.csv": ROUTED_COLUMNS,
    "inbound_review.csv": REVIEW_COLUMNS,
    "alerts.csv": ALERT_COLUMNS,
    "summary.csv": SUMMARY_COLUMNS,
}
STATED_NEED_ALERT = "stated_need"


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

    @property
    def payload(self) -> tuple[str, ...]:
        return (self.raw_request_id, self.received_date, self.email, self.company_name, self.stated_need)


@dataclass
class InboundResult:
    as_of: date
    routed: list[dict]
    review: list[dict]
    alerts: list[dict]
    summary: list[dict]


# --- reading requests -----------------------------------------------------------------------------


def load_requests(path: Path | str) -> tuple[list[Request], int]:
    """Read and de-duplicate requests. Returns (requests, rows read). Raises RequestDataError on a bad
    header, a ragged row, or a repeated request_id whose payload differs."""
    path = Path(path)
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if header != REQUEST_COLUMNS:
                raise RequestDataError(f"{path}:1: expected columns {', '.join(REQUEST_COLUMNS)}; got {header}.")
            rows = []
            for line, row in enumerate(reader, start=2):
                if len(row) != len(REQUEST_COLUMNS):
                    raise RequestDataError(
                        f"{path}:{line}: expected {len(REQUEST_COLUMNS)} fields, got {len(row)}; nothing written."
                    )
                rows.append((line, row))
    except FileNotFoundError as exc:
        raise RequestDataError(f"{path} not found.") from exc
    except UnicodeDecodeError as exc:
        raise RequestDataError(f"{path} is not UTF-8 text.") from exc

    by_id: dict[str, Request] = {}
    blank: list[Request] = []
    for line, (rid, received, email, company, need) in rows:
        request = Request(rid.strip(), rid, received, email, company, need, (line,))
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


def route_requests(requests: list[Request], rows_read: int, data: ev.V2Data, s: V2Settings) -> InboundResult:
    as_of = s.as_of
    by_email: dict[str, list[str]] = {}
    for cid, contact in data.contacts.items():
        email = contact["email"].strip().lower()
        if email:
            by_email.setdefault(email, []).append(cid)

    routed, review = [], []
    needs_by_account: dict[str, dict] = {}
    routed_by_account: dict[str, dict] = {}  # for the owner_segment_mismatch rows, one per account
    for req in requests:
        base = {
            "request_id": req.request_id,
            "lines": ";".join(str(n) for n in req.lines),
            "duplicate_count": str(len(req.lines)),
        }
        outcome = _outcome(req, as_of, data, s, by_email)
        if outcome["kind"] == "route":
            routed.append(
                {**base, **{k: outcome[k] for k in ("email", "contact_id", "account_id", "owner_id", "reason")}}
            )
            seen_on = routed_by_account.setdefault(
                outcome["account_id"], {"owner": outcome["owner_id"], "mismatch": outcome["mismatch"], "requests": []}
            )
            seen_on["requests"].append(req)
            if outcome["listed"] or outcome["quiet"]:
                acc = needs_by_account.setdefault(
                    outcome["account_id"],
                    {
                        "owner": outcome["owner_id"],
                        "segment": outcome["segment"],
                        "needs": {},
                        "quiet": [],
                        "unclear": [],
                        "ids": set(),
                    },
                )
                if outcome["listed"]:
                    acc["ids"].add(req.request_id)
                acc["quiet"] += [(need, req.request_id) for need in outcome["quiet"]]
                for need in outcome["listed"]:
                    seen = acc["needs"].setdefault(need, {"date": outcome["received"], "ids": []})
                    if outcome["received"] > seen["date"]:
                        seen["date"], seen["ids"] = outcome["received"], []
                    if outcome["received"] == seen["date"]:
                        seen["ids"].append(req.request_id)
                acc["unclear"] += [(part, req.request_id) for part in outcome["unclear"]]
        else:
            if outcome["reason_code"] != "need_unclear" and _need_parts(req.stated_need):
                outcome["detail"] += f"; stated need: {req.stated_need.strip()}"
            review.append({**base, **{k: outcome[k] for k in ("email", "reason_code", "detail", "candidate_accounts")}})
    alerts = [_need_alert(aid, acc, s) for aid, acc in sorted(needs_by_account.items()) if acc["needs"]]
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
    ] + [{"metric": f"review:{code}", "value": str(n)} for code, n in sorted(counts.items())]
    return InboundResult(as_of, routed, review, alerts, summary)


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
    order = [n for n in s.stated_need_list if n in acc["needs"]]
    dated = [(n, acc["needs"][n]["date"].isoformat(), sorted(acc["needs"][n]["ids"])) for n in order]
    word = "need" if len(dated) == 1 else "needs"
    reason = f"stated {word} from known contacts on {account_id} ({_segment_name(acc['segment'])}): " + "; ".join(
        f"{n} ({d}; {', '.join(ids)})" for n, d, ids in dated
    )
    if acc["quiet"]:
        reason += f"; not an alert need for {_segment_name(acc['segment'])}: " + ", ".join(
            f"{need} ({rid})" for need, rid in acc["quiet"]
        )
    if acc["unclear"]:
        reason += "; also stated, unclear: " + ", ".join(f"{part} ({rid})" for part, rid in acc["unclear"])
    return {
        "alert_type": STATED_NEED_ALERT,
        "account_id": account_id,
        "owner_id": acc["owner"],
        "segment": acc["segment"],
        "stated_needs": "; ".join(f"{n} ({d})" for n, d, _ in dated),
        "received_date": max(d for _, d, _ in dated),
        "request_ids": ";".join(sorted(acc["ids"])),
        "reason": reason,
    }


def _review(email: str, code: str, detail: str, candidates: list[str] | tuple[str, ...] = ()) -> dict:
    return {
        "kind": "review",
        "email": email,
        "reason_code": code,
        "detail": detail,
        "candidate_accounts": ";".join(sorted(candidates)),
    }


def _outcome(req: Request, as_of: date, data: ev.V2Data, s: V2Settings, by_email: dict[str, list[str]]) -> dict:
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
        owner, status, detail = sales_owner_on(data.assignments, aid, as_of)
        if status != "ok":
            return _review(email, status, f"known contact {cid} on {aid}; {detail}", [aid])
        size, rules = segment_for(data.accounts[aid]["employee_count"], s)  # the same lookup as the evaluator
        listed, unclear = split_needs(req.stated_need, s)
        if unclear and not listed:  # a need was stated, but none is on the list: a person decides
            return _review(
                email,
                "need_unclear",
                f"stated need {req.stated_need.strip()!r} is not a listed need; known contact {cid} on {aid}; {detail}",
                [aid],
            )
        alerting = [n for n in listed if n in rules.stated_need_alerts]
        quiet = [n for n in listed if n not in rules.stated_need_alerts]  # listed, but not for this segment
        reason = f"known contact {cid} (exact email match) on {aid}; {detail}"
        if quiet:
            verb = "is not an alert need" if len(quiet) == 1 else "are not alert needs"
            word = "need" if len(quiet) == 1 else "needs"
            reason += f"; stated {word} {', '.join(quiet)} {verb} for {_segment_name(size.band or '')}"
        return {
            "kind": "route",
            "received": received,
            "listed": alerting,
            "quiet": quiet,
            "unclear": unclear,
            "segment": size.band or "",
            "mismatch": ev.owner_mismatch(owner, "ok", size, data.owner_segments, subject=aid),
            "email": email,
            "contact_id": cid,
            "account_id": aid,
            "owner_id": owner,
            "reason": reason,
        }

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
    return _review(email, "no_match", f"no contact has this email and no account claims {domain}")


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
    }
    return ev.write_new_folder(Path(out_dir), input_dirs, tables, lambda p: _open_new(p))


def _open_new(path: Path):
    return path.open("x", newline="")


def run(
    data_dir: Path, requests_path: Path, settings: V2Settings, as_of: date, out_dir: Path
) -> tuple[InboundResult, Path]:
    """Load everything and check it before writing anything, then write the outputs."""
    s = replace(settings, as_of=as_of)
    requests, rows_read = load_requests(requests_path)
    data = ev.load_v2_data(data_dir, s)
    result = route_requests(requests, rows_read, data, s)
    path = write_inbound_outputs(result, out_dir, [Path(data_dir), Path(requests_path).parent])
    return result, path
