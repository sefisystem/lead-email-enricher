"""Rerun previously not-found leads, probing only untried candidates.

A rerun is a separate run with its own input fingerprint, state file and output
directory.  Prior state files tell us which candidate addresses were already
probed; any candidate whose email appears in any prior ``attempts`` list is
skipped, so only newly available guesses (for example patterns added after the
original run, or nickname variants) are sent to SMTP.

Two modes are supported:

* single-source: ``build_rerun_leads`` (used by ``enrich.py --rerun-from``);
* multi-source: ``build_manifest_rerun`` (used by
  ``enrich.py --rerun-manifest``), which combines several lists while keeping
  original lead IDs in the report and prefixed IDs in the combined output.
"""

from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .leads import load_leads
from .models import Lead

REPORT_FIELDS = [
    "source_list",
    "lead_id",
    "combined_lead_id",
    "owner_name",
    "domain",
    "company_email",
    "prior_status",
    "prior_attempts",
    "new_candidates",
    "new_candidate_emails",
    "selected",
    "note",
]

COMBINED_INPUT_FIELDS = [
    "lead_id",
    "original_lead_id",
    "source_list",
    "owner_name",
    "first_name",
    "last_name",
    "company",
    "company_email",
    "website",
]


class RerunError(ValueError):
    pass


@dataclass
class RerunSource:
    label: str
    input_path: str
    state_path: str


@dataclass
class ManifestRerun:
    selected: List[Lead]
    report: List[Dict]
    combined_input_path: Path
    prior_status: str
    sources: List[Dict]
    attempted_states: List[str]


def load_prior_state(path: str) -> Dict[str, Dict]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError as exc:
        raise RerunError("prior state file not found: %s" % path) from exc
    except json.JSONDecodeError as exc:
        raise RerunError("prior state file is not valid JSON: %s (%s)" % (path, exc)) from exc
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, dict):
        raise RerunError("prior state file has no results mapping: %s" % path)
    return results


def attempted_emails(saved: Dict) -> set:
    """Lower-cased addresses already probed in a prior state entry."""
    attempts = saved.get("attempts") if isinstance(saved, dict) else None
    if not isinstance(attempts, list):
        return set()
    emails = set()
    for attempt in attempts:
        if isinstance(attempt, dict):
            email = (attempt.get("email") or "").strip().lower()
            if email:
                emails.add(email)
    return emails


def _global_attempted_emails(results_by_source: Sequence[Dict[str, Dict]]) -> Set[str]:
    emails: Set[str] = set()
    for results in results_by_source:
        for saved in results.values():
            emails.update(attempted_emails(saved))
    return emails


def _build_from_sources(
    sources: Sequence[RerunSource],
    prior_status: str,
    combined: bool,
    domain_filter: Optional[str] = None,
    limit: Optional[int] = None,
    extra_attempted_results: Sequence[Dict[str, Dict]] = (),
) -> Tuple[List[Lead], List[Dict]]:
    labels = [source.label for source in sources]
    if len(set(labels)) != len(labels):
        raise RerunError("duplicate source labels in rerun manifest: %s" % labels)
    results_by_source = [load_prior_state(source.state_path) for source in sources]
    attempted_globally = _global_attempted_emails(
        list(results_by_source) + list(extra_attempted_results)
    )

    selected: List[Lead] = []
    report: List[Dict] = []

    for source, prior in zip(sources, results_by_source):
        if combined:
            leads = load_leads(source.input_path)
            if domain_filter:
                wanted = domain_filter.strip().lower()
                leads = [lead for lead in leads if lead.domain == wanted]
        else:
            leads = load_leads(
                source.input_path,
                domain_filter=domain_filter,
                limit=limit,
            )
        for lead in leads:
            saved = prior.get(lead.key)
            if not isinstance(saved, dict) or saved.get("status") != prior_status:
                continue

            original_id = lead.key
            tried = attempted_emails(saved)
            if lead.error:
                new_candidates: List[Dict] = []
                note = "lead skipped: %s" % lead.error
            else:
                # Filter against attempts from every prior state, not just this
                # lead/list, so an address rejected on a domain in another list
                # is never re-probed here.
                new_candidates = [
                    dict(candidate)
                    for candidate in lead.candidates
                    if (candidate.get("email") or "").strip().lower()
                    not in attempted_globally
                ]
                if not new_candidates:
                    note = "all current candidates were already tried"
                else:
                    note = ""

            is_selected = bool(new_candidates)
            combined_id = (
                "%s::%s" % (source.label, original_id) if combined else original_id
            )
            report.append(
                {
                    "source_list": source.label if combined else "",
                    "lead_id": original_id,
                    "combined_lead_id": combined_id,
                    "owner_name": lead.owner_name,
                    "domain": lead.domain,
                    "company_email": lead.company_email,
                    "prior_status": saved.get("status", ""),
                    "prior_attempts": len(tried),
                    "new_candidates": len(new_candidates),
                    "new_candidate_emails": ";".join(
                        candidate.get("email", "") for candidate in new_candidates
                    ),
                    "selected": "yes" if is_selected else "no",
                    "note": note,
                }
            )
            if is_selected:
                rerun_lead = replace(
                    lead,
                    lead_id=combined_id,
                    original_lead_id=original_id,
                    source_list=source.label if combined else "",
                    candidates=new_candidates,
                    notes=(
                        "not_found rerun: probing %d untried candidate(s); "
                        "%d prior attempt(s) on this lead skipped"
                        % (len(new_candidates), len(tried))
                    ),
                )
                selected.append(rerun_lead)

    return selected, report


def build_rerun_leads(
    input_path: str,
    prior_state_path: str,
    prior_status: str = "not_found",
    limit: Optional[int] = None,
    domain_filter: Optional[str] = None,
) -> Tuple[List[Lead], List[Dict]]:
    """Return (selected leads with only untried candidates, report rows).

    Every lead whose prior status matches ``prior_status`` gets a report row,
    including leads with nothing new to probe (selected=False).  Selected
    leads keep their original ``lead_id`` and candidate order so results can
    be joined back to the original list.
    """
    source = RerunSource(
        label="",
        input_path=input_path,
        state_path=prior_state_path,
    )
    return _build_from_sources(
        [source],
        prior_status=prior_status,
        combined=False,
        domain_filter=domain_filter,
        limit=limit,
    )


def write_combined_input(path: Path, leads: Iterable[Lead]) -> int:
    rows = list(leads)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COMBINED_INPUT_FIELDS)
        writer.writeheader()
        for lead in rows:
            writer.writerow(
                {
                    "lead_id": lead.key,
                    "original_lead_id": lead.original_lead_id,
                    "source_list": lead.source_list,
                    "owner_name": lead.owner_name,
                    "first_name": lead.first_name,
                    "last_name": lead.last_name,
                    "company": lead.company,
                    "company_email": lead.company_email,
                    "website": lead.website,
                }
            )
    os.replace(temp_path, path)
    return len(rows)


def _resolve_path(base: Path, value: str) -> str:
    path = Path(value)
    if not path.is_absolute():
        path = base / path
    return str(path.resolve())


def build_manifest_rerun(
    manifest_path: str,
    prior_status: Optional[str] = None,
    domain_filter: Optional[str] = None,
) -> ManifestRerun:
    path = Path(manifest_path)
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RerunError("rerun manifest not found: %s" % manifest_path) from exc
    except json.JSONDecodeError as exc:
        raise RerunError(
            "rerun manifest is not valid JSON: %s (%s)" % (manifest_path, exc)
        ) from exc
    if not isinstance(manifest, dict):
        raise RerunError("rerun manifest must be a JSON object")
    raw_sources = manifest.get("sources")
    if not isinstance(raw_sources, list) or not raw_sources:
        raise RerunError("rerun manifest must contain a non-empty 'sources' list")

    base = path.resolve().parent
    sources: List[RerunSource] = []
    for index, item in enumerate(raw_sources, start=1):
        if not isinstance(item, dict) or not item.get("input") or not item.get("state"):
            raise RerunError(
                "rerun manifest source %d needs 'input' and 'state'" % index
            )
        input_path = _resolve_path(base, str(item["input"]))
        state_path = _resolve_path(base, str(item["state"]))
        label = str(item.get("label") or Path(input_path).stem)
        sources.append(RerunSource(label=label, input_path=input_path, state_path=state_path))

    raw_attempted = manifest.get("attempted_states") or []
    if not isinstance(raw_attempted, list):
        raise RerunError("rerun manifest 'attempted_states' must be a list of state paths")
    attempted_states: List[str] = []
    extra_attempted_results: List[Dict[str, Dict]] = []
    for value in raw_attempted:
        if not value:
            raise RerunError("rerun manifest 'attempted_states' contains an empty path")
        state_path = _resolve_path(base, str(value))
        attempted_states.append(state_path)
        extra_attempted_results.append(load_prior_state(state_path))

    selected, report = _build_from_sources(
        sources,
        prior_status=prior_status or manifest.get("status") or "not_found",
        combined=True,
        domain_filter=domain_filter,
        limit=None,
        extra_attempted_results=extra_attempted_results,
    )
    status_label = prior_status or manifest.get("status") or "not_found"

    combined_value = manifest.get("combined_input")
    if combined_value:
        combined_path = Path(_resolve_path(base, str(combined_value)))
    else:
        combined_path = base / ("%s_combined_input.csv" % path.stem)
    write_combined_input(combined_path, selected)

    return ManifestRerun(
        selected=selected,
        report=report,
        combined_input_path=combined_path,
        prior_status=status_label,
        sources=[
            {
                "label": source.label,
                "input": source.input_path,
                "state": source.state_path,
            }
            for source in sources
        ],
        attempted_states=attempted_states,
    )


def write_rerun_report(path: Path, report: Iterable[Dict]) -> int:
    rows = list(report)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=REPORT_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)
