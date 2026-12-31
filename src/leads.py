"""Read leads from CSV or JSONL and prepare them for enrichment."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .domains import (
    domain_type,
    is_big_provider,
    is_free_provider,
    is_skipped_free_provider,
    resolve_lead_domain,
    split_email,
)
from .models import Lead
from .names import (
    generate_candidates,
    localpart_matches_owner,
    make_provided_candidate,
    normalize_token,
    parse_person_name,
)

# Canonical field -> accepted header aliases (normalized).
ALIASES: Dict[str, set] = {
    "owner_name": {
        "owner_name",
        "owner",
        "name",
        "full_name",
        "contact_name",
        "contact",
        "person_name",
        "lead_name",
        "prospect_name",
    },
    "first_name": {"first_name", "firstname", "given_name", "given"},
    "last_name": {"last_name", "lastname", "surname", "family_name", "family"},
    "company_email": {
        "company_email",
        "email",
        "work_email",
        "business_email",
        "email_address",
        "company_email_address",
        "contact_email",
        "owner_email",
    },
    "website": {
        "website",
        "company_website",
        "url",
        "site",
        "web",
        "web_site",
        "domain",
        "company_domain",
        "company_url",
    },
    "company": {
        "company",
        "company_name",
        "organization",
        "organisation",
        "org",
        "employer",
    },
    "lead_id": {"id", "lead_id", "row_id", "record_id", "uid"},
}

REQUIRED_ANY = ("owner_name", "first_name")


class LeadFileError(ValueError):
    pass


def normalize_header(value: str) -> str:
    value = (value or "").strip().lstrip("\ufeff")
    value = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_").lower()
    return value


def detect_columns(fieldnames: Iterable[str]) -> Dict[str, str]:
    """Map canonical field names to actual headers."""
    normalized = {normalize_header(f): f for f in fieldnames if f is not None}
    found: Dict[str, str] = {}
    for canonical, aliases in ALIASES.items():
        # Prefer an exact canonical match, then any alias.
        if canonical in normalized:
            found[canonical] = normalized[canonical]
            continue
        for alias in sorted(aliases):
            if alias in normalized:
                found[canonical] = normalized[alias]
                break
    return found


def _validate_columns(columns: Dict[str, str], source: str) -> None:
    if not any(field in columns for field in REQUIRED_ANY):
        raise LeadFileError(
            "%s has no owner-name column. Add one of: owner_name, name, "
            "full_name, first_name (plus optional last_name)." % source
        )
    if "company_email" not in columns and "website" not in columns:
        raise LeadFileError(
            "%s has no company email or website column. Add one of: "
            "company_email, email, website, company_website, url." % source
        )


def _row_value(row: Dict, columns: Dict[str, str], field: str) -> str:
    header = columns.get(field)
    if not header:
        return ""
    value = row.get(header, "")
    if value is None:
        return ""
    return str(value).strip()


def _owner_name_variants(owner_name: str, first: str, last: str) -> List[tuple]:
    """Return (first, last) pairs for every owner listed in the name field.

    Names such as "Ron Richards; Wandlyn Richards" list two owners.  The first
    pair comes from the already-parsed first/last fields so pattern generation
    and matching agree.
    """
    variants = []
    raw = (owner_name or "").strip()
    parts = [part.strip() for part in raw.split(";") if part.strip()]
    for index, part in enumerate(parts or [raw]):
        if index == 0:
            variants.append((first, last))
        else:
            variants.append(parse_person_name(part))
    return variants


def _make_lead(
    index: int,
    row: Dict,
    columns: Dict[str, str],
    fallback_id: str,
) -> Lead:
    owner_name = _row_value(row, columns, "owner_name")
    first_field = _row_value(row, columns, "first_name")
    last_field = _row_value(row, columns, "last_name")
    company_email = _row_value(row, columns, "company_email")
    website = _row_value(row, columns, "website")
    company = _row_value(row, columns, "company")
    supplied_id = _row_value(row, columns, "lead_id")

    # The full owner name is the source of truth: it keeps middle names out of
    # the surname ("Brendan Michael Fee" -> first brendan, last fee).  The
    # separate first/last columns are only a fallback for missing pieces.
    first, last = parse_person_name(owner_name) if owner_name else ("", "")
    if not first:
        first = normalize_token(first_field)
    if not last:
        last = normalize_token(last_field)
    if not owner_name:
        owner_name = ("%s %s" % (first_field, last_field)).strip()

    lead = Lead(
        index=index,
        lead_id=supplied_id or fallback_id,
        owner_name=owner_name,
        first_name=first,
        last_name=last,
        company=company,
        company_email=company_email,
        website=website,
    )

    if not first:
        lead.error = "missing_or_unparseable_owner_name"
        return lead

    provided = split_email(company_email)
    if provided is not None:
        localpart, email_domain = provided
    else:
        localpart, email_domain = "", ""

    if email_domain and is_skipped_free_provider(email_domain):
        # Yahoo / Outlook / AOL / Ymail / Mail.com accept unknown recipients,
        # so a 250 is not proof.  Skip these leads without any SMTP probe.
        lead.domain = email_domain
        lead.domain_source = "company_email"
        lead.domain_type = domain_type(email_domain)
        lead.big_provider = True
        lead.email_handling = "skipped_free_provider"
        lead.error = "skipped_accept_all_provider"
        lead.notes = (
            "skipped supplied address on accept-all provider %s; "
            "no SMTP probe" % email_domain
        )
        return lead
    if email_domain and is_free_provider(email_domain):
        # A free-provider address (gmail, shaw, telus, ...) is verified exactly
        # as supplied.  Never guess name patterns on a free provider.
        domain, source = email_domain, "company_email"
        handling = "provided_free_provider"
        candidates = [make_provided_candidate(company_email)]
        note = "free-provider address verified as supplied; no guessing"
    elif email_domain and any(
        localpart_matches_owner(localpart, owner_first, owner_last)
        for owner_first, owner_last in _owner_name_variants(owner_name, first, last)
    ):
        # The company email already looks like the owner's own address.
        domain, source = email_domain, "company_email"
        handling = "provided_owner_address"
        candidates = [make_provided_candidate(company_email)]
        note = "owner's own address verified as supplied; no guessing"
    elif email_domain:
        # Role inbox (info@, hello@, sales@, ...) or any local part that is not
        # the owner's name: drop it and try the name patterns on its domain.
        domain, source = email_domain, "company_email"
        handling = "provided_discarded"
        candidates = generate_candidates(first, last, domain)
        note = (
            "discarded supplied address %s (local part is not the owner's name); "
            "generated name-pattern guesses instead" % company_email.strip().lower()
        )
    else:
        domain, source, note = resolve_lead_domain(company_email, website)
        handling = "guessed"
        if not domain:
            lead.error = "no_usable_domain"
            return lead
        candidates = generate_candidates(first, last, domain)

    lead.domain = domain
    lead.domain_source = source
    lead.domain_type = domain_type(domain)
    lead.big_provider = is_big_provider(domain)
    lead.email_handling = handling
    lead.candidates = candidates
    if not lead.candidates:
        lead.error = "no_candidates_generated"
        return lead
    lead.notes = note
    return lead


def read_csv_leads(path: Path) -> List[Lead]:
    leads: List[Lead] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise LeadFileError("%s is empty or has no header row" % path)
        columns = detect_columns(reader.fieldnames)
        _validate_columns(columns, str(path))
        for index, row in enumerate(reader, start=1):
            leads.append(_make_lead(index, row, columns, "row_%d" % index))
    return leads


def read_jsonl_leads(path: Path) -> List[Lead]:
    rows = []
    with path.open("r", encoding="utf-8-sig") as handle:
        for line_number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise LeadFileError(
                    "%s line %d is not valid JSON: %s" % (path, line_number, exc)
                )
            if not isinstance(obj, dict):
                raise LeadFileError(
                    "%s line %d must be a JSON object" % (path, line_number)
                )
            rows.append(obj)

    if not rows:
        raise LeadFileError("%s contains no JSON objects" % path)

    columns = detect_columns(rows[0].keys())
    _validate_columns(columns, str(path))
    leads = []
    for index, row in enumerate(rows, start=1):
        leads.append(_make_lead(index, row, columns, "row_%d" % index))
    return leads


def load_leads(
    path: str,
    limit: Optional[int] = None,
    domain_filter: Optional[str] = None,
) -> List[Lead]:
    file_path = Path(path)
    if not file_path.exists():
        raise LeadFileError("input file not found: %s" % path)

    suffix = file_path.suffix.lower()
    if suffix in (".jsonl", ".ndjson"):
        leads = read_jsonl_leads(file_path)
    else:
        leads = read_csv_leads(file_path)

    if domain_filter:
        wanted = domain_filter.strip().lower()
        leads = [lead for lead in leads if lead.domain == wanted]

    # Make IDs unique so state/resume keys never collide.
    seen_ids: Dict[str, int] = {}
    for lead in leads:
        base = lead.lead_id
        if base in seen_ids:
            seen_ids[base] += 1
            lead.lead_id = "%s#%d" % (base, seen_ids[base])
        else:
            seen_ids[base] = 1

    if limit is not None and limit > 0:
        leads = leads[:limit]

    if not leads:
        raise LeadFileError("no leads matched the input/filter")

    return leads
