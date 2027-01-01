"""Pipeline orchestration, resume state, and output writing."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import threading
import time
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .config import Config
from .leads import load_leads
from .models import (
    IPBlockStore,
    RETRYABLE,
    SKIP_ON_RESUME,
    Lead,
    LeadResult,
    ip_block_evidence,
)
from .mx import MXResolver, is_proofpoint_mx
from .names import generate_candidates
from .transport import BaseTransport, build_transport

STATUS_ORDER = [
    "valid",
    "valid_on_catchall",
    "catch_all",
    "not_found",
    "temp_fail",
    "blocked",
    "ip_blocked",
    "timeout",
    "no_mx",
    "null_mx",
    "invalid_lead",
    "error",
    "dry_run",
    "pending",
]

VALID_STATUSES = {"valid"}
CATCH_ALL_STATUSES = {"catch_all", "valid_on_catchall"}


class PipelineError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Resume state
# ---------------------------------------------------------------------------
class StateStore:
    def __init__(self, path: Path, input_hash: str):
        self.path = path
        self.input_hash = input_hash
        self.data = {
            "version": 1,
            "input_hash": input_hash,
            "created_at": utc_now(),
            "updated_at": utc_now(),
            "results": {},
        }
        self._lock = threading.Lock()

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> None:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict) or not isinstance(data.get("results"), dict):
                raise ValueError("unexpected state structure")
            self.data = data
            self.data.setdefault("results", {})
        except Exception as exc:  # noqa: BLE001
            print("[state] could not read %s (%s); starting fresh" % (self.path, exc))
            self.reset()

    def reset(self) -> None:
        self.data = {
            "version": 1,
            "input_hash": self.input_hash,
            "created_at": utc_now(),
            "updated_at": utc_now(),
            "results": {},
        }

    def get(self, key: str) -> Optional[Dict]:
        with self._lock:
            value = self.data["results"].get(key)
            return dict(value) if value else None

    def set(self, key: str, value: Dict) -> None:
        with self._lock:
            self.data["results"][key] = value
            self.data["updated_at"] = utc_now()

    def save(self) -> None:
        with self._lock:
            payload = json.dumps(self.data, indent=2, ensure_ascii=False)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self.path.with_suffix(self.path.suffix + ".tmp")
            with temp_path.open("w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(temp_path, self.path)


# ---------------------------------------------------------------------------
# Domain processing
# ---------------------------------------------------------------------------
def _lead_state_should_run(result: LeadResult, retry_failed: bool) -> bool:
    if result.status == "pending":
        return True
    if result.status not in RETRYABLE:
        return False
    return retry_failed


def _new_result(lead: Lead, status: str, error: str = "", started: float = 0.0) -> LeadResult:
    return LeadResult(
        lead=lead,
        status=status,
        error=error,
        checked_at=utc_now(),
        duration_seconds=round(time.time() - started, 2) if started else 0.0,
    )


def _apply_ip_block_state(
    leads: List[Lead],
    results: Dict[str, LeadResult],
    state: "StateStore",
    ip_blocks: IPBlockStore,
    retry_failed: bool,
) -> Tuple[int, int]:
    """Migrate old IP-blocked rows and skip any lead whose domain is listed.

    Returns (migrated, skipped) counts. Existing valid/catch_all/not_found rows
    are never overwritten; only rows that would otherwise run (pending or
    retryable under --retry-failed) are marked ``ip_blocked``.
    """
    migrated = 0
    for lead in leads:
        result = results[lead.key]
        if result.status != "blocked":
            continue
        evidence = ip_block_evidence(result.error, result.attempts)
        if not evidence:
            continue
        result.status = "ip_blocked"
        state.set(lead.key, result.to_state())
        if lead.domain:
            ip_blocks.add(
                lead.domain,
                reason=result.error or evidence,
                mx_host=result.mx_host,
                evidence=evidence,
            )
        migrated += 1

    skipped = 0
    for lead in leads:
        if not lead.domain or not ip_blocks.contains(lead.domain):
            continue
        result = results[lead.key]
        if not _lead_state_should_run(result, retry_failed):
            continue
        entry = ip_blocks.get(lead.domain) or {}
        reasons = entry.get("reasons") or []
        evidence = entry.get("evidence") or []
        detail = (
            reasons[-1]
            if reasons
            else (evidence[-1] if evidence else "sender-IP reputation block")
        )
        result.status = "ip_blocked"
        result.error = "skipped: domain saved in IP block list (%s)" % detail
        result.checked_at = utc_now()
        state.set(lead.key, result.to_state())
        skipped += 1

    return migrated, skipped


def catchall_probe_addresses(leads: List[Lead]) -> List[str]:
    """Return up to three generated candidate addresses for catch-all detection.

    The worker probes these instead of a random control mailbox: if all three
    are accepted the domain is catch-all; a rejection proves it is not.  Free
    provider addresses are never guessed.  For supplied owner addresses the
    name patterns are generated only for this catch-all check; the supplied
    address itself is still tested separately.
    """
    probes: List[str] = []
    for lead in leads:
        if lead.email_handling == "provided_free_provider":
            continue
        if lead.email_handling == "provided_owner_address":
            candidates = generate_candidates(lead.first_name, lead.last_name, lead.domain)
        else:
            candidates = lead.candidates
        for candidate in candidates:
            if candidate.get("key") == "provided":
                continue
            email = (candidate.get("email") or "").strip()
            if email and email not in probes:
                probes.append(email)
            if len(probes) >= 3:
                return probes
    return probes


def process_domain(
    domain: str,
    leads: List[Lead],
    resolver: MXResolver,
    transport: BaseTransport,
    config: Config,
    ip_blocks: Optional[IPBlockStore] = None,
) -> Tuple[Dict[str, LeadResult], Optional[Dict]]:
    started = time.time()
    mx = resolver.resolve(domain)
    results: Dict[str, LeadResult] = {}

    if not mx.hosts:
        if mx.source == "null":
            status = "null_mx"
        elif mx.source == "none":
            status = "no_mx"
        else:
            status = "error"
        for lead in leads:
            result = _new_result(lead, status, mx.error, started)
            result.mx_source = mx.source
            results[lead.key] = result
        return results, None

    if config.park_proofpoint and is_proofpoint_mx(mx.hosts):
        # Proofpoint Dynamic Reputation blocks this sending IP before evaluating
        # the recipient. Park the domain without probing; it is saved in the
        # IP block list, so remove it there and use a clean IP to retry.
        store = ip_blocks or IPBlockStore(getattr(config, "ip_block_file", None) or None)
        message = (
            "parked: Proofpoint gateway %s (IP reputation block; "
            "saved to IP block list)" % mx.hosts[0]
        )
        for lead in leads:
            result = _new_result(lead, "ip_blocked", message, started)
            result.mx_host = mx.hosts[0]
            result.mx_source = mx.source
            results[lead.key] = result
        store.add(domain, reason=message, mx_host=mx.hosts[0], evidence=message)
        return results, None

    payload = {
        "domain": domain,
        "mx_hosts": mx.hosts,
        "port": config.smtp_port,
        "timeout": config.smtp_timeout,
        "helo": config.helo_hostname,
        "mail_from": config.mail_from,
        "delay_seconds": config.delay_seconds,
        "delay_jitter_seconds": config.delay_jitter_seconds,
        "max_rcpt_per_session": config.max_rcpt_per_session,
        "max_seconds": config.max_seconds_per_domain,
        "greylist_retry_seconds": config.greylist_retry_seconds,
        "probe_catchall": config.probe_catchall,
        "catchall_probes": catchall_probe_addresses(leads),
        "leads": [
            {
                "id": lead.key,
                "candidates": [
                    {
                        "order": candidate["order"],
                        "key": candidate["key"],
                        "email": candidate["email"],
                    }
                    for candidate in lead.candidates
                ],
            }
            for lead in leads
        ],
    }

    try:
        events = transport.run_domain(payload)
    except Exception as exc:  # noqa: BLE001
        for lead in leads:
            result = _new_result(lead, "error", str(exc), started)
            result.mx_host = mx.hosts[0] if mx.hosts else ""
            result.mx_source = mx.source
            results[lead.key] = result
        return results, None

    control = next((e for e in events if e.get("event") == "control"), None)
    done = next((e for e in events if e.get("event") == "done"), None)
    fatal = next((e for e in events if e.get("event") == "fatal"), None)
    lead_events = {
        e.get("id"): e for e in events if e.get("event") == "lead" and e.get("id")
    }

    catch_all = None
    catch_all_check = ""
    if control is not None:
        catch_all = control.get("accepted")
        catch_all_check = control.get("check", "")
    elif done is not None and done.get("catch_all") is not None:
        catch_all = done.get("catch_all")
        catch_all_check = "accepted" if catch_all else "rejected"

    for lead in leads:
        event = lead_events.get(lead.key)
        if event is None:
            message = "worker returned no result for this lead"
            if fatal:
                message += ": %s" % fatal.get("error", "fatal worker error")
            elif done and done.get("errors"):
                message += ": %s" % "; ".join(str(e) for e in done["errors"][-3:])
            result = _new_result(lead, "error", message, started)
            result.is_catch_all = catch_all
            result.catch_all_check = catch_all_check
            result.mx_host = mx.hosts[0]
            result.mx_source = mx.source
            results[lead.key] = result
            continue

        result = _new_result(
            lead, event.get("status", "error"), event.get("error", ""), started
        )
        result.valid_email = event.get("email", "") or ""
        result.pattern = event.get("pattern", "") or ""
        result.pattern_order = int(event.get("order") or 0)
        result.suggested_email = event.get("suggested_email", "") or ""
        result.attempts = event.get("attempts", []) or []
        result.is_catch_all = catch_all
        result.catch_all_check = catch_all_check
        result.mx_host = event.get("mx_host") or mx.hosts[0]
        result.mx_source = mx.source

        if result.attempts:
            last = result.attempts[-1]
            result.smtp_code = last.get("code")
            result.smtp_message = last.get("message", "") or ""
        results[lead.key] = result

    return results, control


# ---------------------------------------------------------------------------
# Main run
# ---------------------------------------------------------------------------
def run_pipeline(
    config: Config,
    input_path: str,
    limit: Optional[int] = None,
    domain_filter: Optional[str] = None,
    leads: Optional[List[Lead]] = None,
    summary_extra: Optional[Dict] = None,
) -> Dict:
    started_monotonic = time.time()
    started_at = utc_now()

    if leads is None:
        leads = load_leads(input_path, limit=limit, domain_filter=domain_filter)
    results: Dict[str, LeadResult] = {}

    for lead in leads:
        if lead.error:
            results[lead.key] = _new_result(lead, "invalid_lead", lead.error)
        else:
            results[lead.key] = LeadResult(lead=lead, status="pending")

    actionable = [lead for lead in leads if lead.is_actionable]
    groups: "OrderedDict[str, List[Lead]]" = OrderedDict()
    for lead in actionable:
        groups.setdefault(lead.domain, []).append(lead)

    out_dir = Path(config.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    state = StateStore(out_dir / ("%s_state.json" % Path(input_path).stem), file_hash(Path(input_path)))

    resume_mode = config.resume
    if config.dry_run:
        resume_mode = False
    elif resume_mode is None:
        resume_mode = state.exists()

    if resume_mode:
        if not state.exists():
            raise PipelineError(
                "--resume requested but no state file exists at %s" % state.path
            )
        state.load()
        if state.data.get("input_hash") != state.input_hash:
            if config.resume is True:
                raise PipelineError(
                    "state file %s belongs to a different input file. "
                    "Use --no-resume to start over." % state.path
                )
            print("[state] input changed since last run; starting fresh")
            state.reset()
        else:
            loaded = 0
            for lead in leads:
                # Invalid/skipped leads must stay invalid even if an older
                # state file still holds a result for them.
                if lead.error:
                    continue
                saved = state.get(lead.key)
                if saved:
                    results[lead.key].apply_state(saved)
                    loaded += 1
            if loaded:
                print("[state] resumed %d lead(s) from %s" % (loaded, state.path))

    ip_blocks = IPBlockStore(config.ip_block_file or None)
    if not config.dry_run:
        migrated, skipped = _apply_ip_block_state(
            leads, results, state, ip_blocks, config.retry_failed
        )
        if migrated or skipped:
            state.save()
        if migrated:
            print(
                "[ip-block] reclassified %d previously blocked lead(s) as ip_blocked"
                % migrated
            )
        if skipped:
            print(
                "[ip-block] skipped %d lead(s) in saved IP-blocked domain(s) (%s)"
                % (skipped, ip_blocks.path)
            )

    pending_groups: List[Tuple[str, List[Lead]]] = []
    for domain, domain_leads in groups.items():
        todo = [
            lead
            for lead in domain_leads
            if _lead_state_should_run(results[lead.key], config.retry_failed)
        ]
        if todo:
            pending_groups.append((domain, todo))

    if config.session_count:
        all_domains = list(groups.keys())
        pending_groups, first_pos, last_pos = select_session_slice(
            all_domains,
            pending_groups,
            config.session_index or 1,
            config.session_count,
        )
        if last_pos:
            print(
                "[session %d/%d] domains %d-%d of %d (%d domain(s) pending in this session)"
                % (
                    config.session_index or 1,
                    config.session_count,
                    first_pos,
                    last_pos,
                    len(all_domains),
                    len(pending_groups),
                )
            )
        else:
            print(
                "[session %d/%d] this session has no domains (only %d domain(s) total)"
                % (config.session_index or 1, config.session_count, len(all_domains))
            )

    resolver = MXResolver(timeout=config.mx_timeout, max_hosts=config.max_mx_hosts)
    transport_info: Dict = {}

    print(
        "[run] %d lead(s), %d domain(s), %d domain(s) to process, transport=%s"
        % (len(leads), len(groups), len(pending_groups), config.transport)
    )

    if config.dry_run:
        _run_dry_run(pending_groups, resolver, results)
    elif pending_groups:
        transport = build_transport(config)
        try:
            transport.prepare()
            transport_info = transport.check()
            _print_transport_info(transport_info)
            if not transport_info.get("ok") and not config.skip_port25_check:
                raise PipelineError(
                    "Port 25 check from the VPS failed. Outbound SMTP is blocked or "
                    "the check host is unreachable. Fix port 25 or use "
                    "--skip-port25-check to proceed anyway. Details: %s"
                    % json.dumps(transport_info.get("port25", {}), ensure_ascii=True)
                )
            if not transport_info.get("ok") and config.skip_port25_check:
                print("[warn] Port 25 check failed, continuing because --skip-port25-check was set")
        except Exception:
            transport.close()
            raise

        try:
            _run_live(
                pending_groups, resolver, transport, config, results, state, ip_blocks
            )
        finally:
            transport.close()

    ordered = [results[lead.key] for lead in leads]
    outputs = write_outputs(
        ordered,
        input_path=input_path,
        out_dir=out_dir,
        config=config,
        started_at=started_at,
        duration=time.time() - started_monotonic,
        transport_info=transport_info,
        state_path=state.path,
        extra_summary=summary_extra,
    )
    summary = print_summary(ordered, outputs, config, time.time() - started_monotonic)
    if summary_extra:
        summary.update(summary_extra)
    return summary


def _print_transport_info(info: Dict) -> None:
    if info.get("transport") == "ssh":
        print(
            "[ssh] connected to %s@%s | %s | host key sha256:%s"
            % (
                info.get("ssh_user"),
                info.get("ssh_host"),
                info.get("python_version", info.get("python")),
                str(info.get("host_key_sha256", ""))[:16],
            )
        )
    else:
        print("[local] %s" % info.get("python_version", info.get("python")))
    port25 = info.get("port25", {})
    if port25.get("ok"):
        print(
            "[port25] OK from VPS to %s:%s | %s"
            % (
                port25.get("host"),
                port25.get("port"),
                port25.get("banner", ""),
            )
        )
    else:
        print(
            "[port25] FAILED to %s:%s | %s"
            % (port25.get("host"), port25.get("port"), port25.get("error", "unknown"))
        )


def select_session_slice(
    all_domains: List[str],
    pending_groups: List[Tuple[str, List[Lead]]],
    session_index: int,
    session_count: int,
):
    """Return (filtered_pending_groups, first_position, last_position).

    Slices are computed over the full ordered domain list so the boundaries
    stay stable across resumed runs and retries. Positions are 1-based for
    display; last_position is 0 when the slice is empty.
    """
    total = len(all_domains)
    size = (total + session_count - 1) // session_count if total else 0
    start = (session_index - 1) * size
    end = min(start + size, total)
    chosen = set(all_domains[start:end])
    filtered = [group for group in pending_groups if group[0] in chosen]
    if start >= total:
        return filtered, 0, 0
    return filtered, start + 1, end


def _run_dry_run(
    pending_groups: List[Tuple[str, List[Lead]]],
    resolver: MXResolver,
    results: Dict[str, LeadResult],
) -> None:
    total = len(pending_groups)

    def resolve_group(item: Tuple[str, List[Lead]]):
        domain, leads = item
        return domain, leads, resolver.resolve(domain)

    workers = min(8, max(1, total))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(resolve_group, item): item for item in pending_groups
        }
        for index, future in enumerate(as_completed(futures), start=1):
            domain, leads, mx = future.result()
            for lead in leads:
                result = results[lead.key]
                result.mx_source = mx.source
                result.mx_host = mx.hosts[0] if mx.hosts else ""
                result.suggested_email = (
                    lead.candidates[0]["email"] if lead.candidates else ""
                )
                if mx.hosts:
                    result.status = "dry_run"
                    result.error = mx.error
                elif mx.source == "null":
                    result.status = "null_mx"
                    result.error = mx.error
                elif mx.source == "none":
                    result.status = "no_mx"
                    result.error = mx.error
                else:
                    result.status = "error"
                    result.error = mx.error
                result.checked_at = utc_now()
            statuses = Counter(results[lead.key].status for lead in leads)
            print(
                "[dry %d/%d] %-32s %d lead(s) mx=%s %s"
                % (
                    index,
                    total,
                    domain,
                    len(leads),
                    ",".join(mx.hosts) if mx.hosts else "-",
                    " ".join("%s=%d" % item for item in statuses.items()),
                )
            )


def _run_live(
    pending_groups: List[Tuple[str, List[Lead]]],
    resolver: MXResolver,
    transport: BaseTransport,
    config: Config,
    results: Dict[str, LeadResult],
    state: StateStore,
    ip_blocks: Optional[IPBlockStore] = None,
) -> None:
    total = len(pending_groups)
    completed = 0
    store = ip_blocks or IPBlockStore(config.ip_block_file or None)
    executor = ThreadPoolExecutor(max_workers=config.concurrency)
    futures = {
        executor.submit(
            process_domain, domain, leads, resolver, transport, config, store
        ): (
            domain,
            leads,
        )
        for domain, leads in pending_groups
    }
    try:
        for future in as_completed(futures):
            domain, leads = futures[future]
            try:
                domain_results, control = future.result()
            except Exception as exc:  # noqa: BLE001
                domain_results = {
                    lead.key: _new_result(lead, "error", str(exc)) for lead in leads
                }
                control = None

            new_ip_block = None
            for lead in leads:
                result = domain_results.get(lead.key)
                if result is None:
                    result = _new_result(
                        lead, "error", "internal error: domain result missing"
                    )
                # Record sender-IP reputation blocks as terminal so future
                # resumes/--retry-failed skip them.
                if result.status == "blocked":
                    evidence = ip_block_evidence(result.error, result.attempts)
                    if evidence:
                        result.status = "ip_blocked"
                        if not result.error:
                            result.error = evidence
                        if new_ip_block is None:
                            new_ip_block = (
                                result.error or evidence,
                                result.mx_host or "",
                                evidence,
                            )
                results[lead.key] = result
                state.set(lead.key, result.to_state())
            if new_ip_block is not None and domain:
                reason, mx_host, evidence = new_ip_block
                if store.add(domain, reason=reason, mx_host=mx_host, evidence=evidence):
                    print("[ip-block] saved %s to %s" % (domain, store.path))
            state.save()

            completed += 1
            statuses = Counter(
                results[lead.key].status for lead in leads if lead.key in results
            )
            catch_text = "-"
            if control is not None:
                catch_text = "yes" if control.get("accepted") else (
                    "unknown" if control.get("accepted") is None else "no"
                )
            print(
                "[%3d/%3d] %-32s %d lead(s) catchall=%-7s %s"
                % (
                    completed,
                    total,
                    domain,
                    len(leads),
                    catch_text,
                    " ".join("%s=%d" % item for item in statuses.items()),
                )
            )
    except KeyboardInterrupt:
        print("\n[run] interrupted; saving state...")
        state.save()
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    else:
        executor.shutdown(wait=True)


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------
FIELDNAMES = [
    "lead_id",
    "source_list",
    "original_lead_id",
    "owner_name",
    "first_name",
    "last_name",
    "company",
    "company_email",
    "email_handling",
    "website",
    "notes",
    "domain",
    "domain_source",
    "domain_type",
    "big_provider",
    "mx_host",
    "mx_source",
    "is_catch_all",
    "catch_all_check",
    "status",
    "valid_email",
    "pattern",
    "pattern_order",
    "suggested_email",
    "smtp_code",
    "smtp_message",
    "attempts",
    "candidates_generated",
    "error",
    "checked_at",
    "duration_seconds",
]


def _result_row(result: LeadResult) -> Dict:
    lead = result.lead
    return {
        "lead_id": lead.lead_id,
        "source_list": lead.source_list,
        "original_lead_id": lead.original_lead_id,
        "owner_name": lead.owner_name,
        "first_name": lead.first_name,
        "last_name": lead.last_name,
        "company": lead.company,
        "company_email": lead.company_email,
        "email_handling": lead.email_handling,
        "website": lead.website,
        "notes": lead.notes,
        "domain": lead.domain,
        "domain_source": lead.domain_source,
        "domain_type": lead.domain_type,
        "big_provider": lead.big_provider,
        "mx_host": result.mx_host,
        "mx_source": result.mx_source,
        "is_catch_all": "" if result.is_catch_all is None else result.is_catch_all,
        "catch_all_check": result.catch_all_check,
        "status": result.status,
        "valid_email": result.valid_email,
        "pattern": result.pattern,
        "pattern_order": result.pattern_order,
        "suggested_email": result.suggested_email,
        "smtp_code": "" if result.smtp_code is None else result.smtp_code,
        "smtp_message": result.smtp_message,
        "attempts": json.dumps(result.attempts, ensure_ascii=True, separators=(",", ":")),
        "candidates_generated": ";".join(c["email"] for c in lead.candidates),
        "error": result.error,
        "checked_at": result.checked_at,
        "duration_seconds": result.duration_seconds,
    }


def _write_csv(path: Path, results: Iterable[LeadResult]) -> int:
    rows = [_result_row(result) for result in results]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def write_outputs(
    results: List[LeadResult],
    input_path: str,
    out_dir: Path,
    config: Config,
    started_at: str,
    duration: float,
    transport_info: Dict,
    state_path: Path,
    extra_summary: Optional[Dict] = None,
) -> Dict[str, str]:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = Path(input_path).stem
    out_dir.mkdir(parents=True, exist_ok=True)

    paths = {
        "all": out_dir / ("%s_enriched_%s.csv" % (stem, timestamp)),
        "verified": out_dir / ("%s_verified_%s.csv" % (stem, timestamp)),
        "catch_all": out_dir / ("%s_catch_all_%s.csv" % (stem, timestamp)),
        "unverified": out_dir / ("%s_unverified_%s.csv" % (stem, timestamp)),
        "summary": out_dir / ("%s_summary_%s.json" % (stem, timestamp)),
    }

    verified = [r for r in results if r.status in VALID_STATUSES]
    catch_all = [r for r in results if r.status in CATCH_ALL_STATUSES]
    unverified = [
        r
        for r in results
        if r.status not in VALID_STATUSES and r.status not in CATCH_ALL_STATUSES
    ]

    counts = {status: 0 for status in STATUS_ORDER}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1

    _write_csv(paths["all"], results)
    _write_csv(paths["verified"], verified)
    _write_csv(paths["catch_all"], catch_all)
    _write_csv(paths["unverified"], unverified)

    summary = {
        "input": str(Path(input_path).resolve()),
        "generated_at": utc_now(),
        "started_at": started_at,
        "duration_seconds": round(duration, 2),
        "total_leads": len(results),
        "counts": counts,
        "valid_emails": len(verified),
        "catch_all_leads": len(catch_all),
        "catch_all_domains": sorted(
            {r.lead.domain for r in results if r.is_catch_all is True and r.lead.domain}
        ),
        "domains": sorted({r.lead.domain for r in results if r.lead.domain}),
        "config": config.public_dict(),
        "transport": transport_info,
        "state_file": str(state_path),
        "outputs": {name: str(path) for name, path in paths.items()},
    }
    if extra_summary:
        summary.update(extra_summary)
    with paths["summary"].open("w", encoding="utf-8") as handle:
        json.dump(summary, handle, indent=2, ensure_ascii=False)

    return {name: str(path) for name, path in paths.items()}


def print_summary(
    results: List[LeadResult],
    outputs: Dict[str, str],
    config: Config,
    duration: float,
) -> Dict:
    counts = Counter(result.status for result in results)
    total = len(results)
    valid = counts["valid"]
    catch_all_leads = sum(counts[status] for status in CATCH_ALL_STATUSES)
    catch_all_domains = sorted(
        {r.lead.domain for r in results if r.is_catch_all is True and r.lead.domain}
    )

    print("\n" + "=" * 64)
    print("ENRICHMENT SUMMARY")
    print("=" * 64)
    print("Total leads:        %d" % total)
    print("Valid addresses:    %d" % valid)
    print("Catch-all leads:    %d" % catch_all_leads)
    print("Catch-all domains:  %d" % len(catch_all_domains))
    print("Unverified:         %d" % (total - valid - catch_all_leads))
    print("-" * 64)
    for status in STATUS_ORDER:
        if counts[status]:
            print("  %-18s %d" % (status, counts[status]))
    print("-" * 64)
    print("Elapsed:            %.1fs" % duration)
    print("Outputs:")
    for name in ("all", "verified", "catch_all", "unverified", "summary"):
        print("  %-11s %s" % (name + ":", outputs[name]))
    print("=" * 64)

    return {
        "total": total,
        "valid": valid,
        "catch_all_leads": catch_all_leads,
        "catch_all_domains": catch_all_domains,
        "counts": dict(counts),
        "outputs": outputs,
    }
