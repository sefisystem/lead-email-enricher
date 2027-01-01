"""Shared data models for lead-email-enricher."""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional


# Terminal statuses that are safe to skip on resume.
SKIP_ON_RESUME = {
    "valid",
    "valid_on_catchall",
    "catch_all",
    "not_found",
    "no_mx",
    "null_mx",
    "invalid_lead",
    "dry_run",
    "ip_blocked",
}

# Statuses that can be retried with --retry-failed.
RETRYABLE = {
    "blocked",
    "temp_fail",
    "timeout",
    "error",
    "pending",
}

DEFAULT_IP_BLOCK_FILE = "results/ip-blocked-domains.json"


@dataclass
class Lead:
    index: int
    lead_id: str
    source_list: str = ""
    original_lead_id: str = ""
    owner_name: str = ""
    first_name: str = ""
    last_name: str = ""
    company: str = ""
    company_email: str = ""
    website: str = ""
    domain: str = ""
    domain_source: str = ""
    domain_type: str = ""
    email_handling: str = ""
    big_provider: bool = False
    candidates: List[Dict] = field(default_factory=list)
    error: str = ""
    notes: str = ""

    @property
    def key(self) -> str:
        return self.lead_id

    @property
    def is_actionable(self) -> bool:
        return bool(self.domain and self.candidates and not self.error)


@dataclass
class LeadResult:
    lead: Lead
    status: str = "pending"
    valid_email: str = ""
    pattern: str = ""
    pattern_order: int = 0
    suggested_email: str = ""
    is_catch_all: Optional[bool] = None
    catch_all_check: str = ""
    mx_host: str = ""
    mx_source: str = ""
    smtp_code: Optional[int] = None
    smtp_message: str = ""
    attempts: List[Dict] = field(default_factory=list)
    error: str = ""
    checked_at: str = ""
    duration_seconds: float = 0.0

    # -- serialization -----------------------------------------------------
    def to_state(self) -> Dict:
        return {
            "status": self.status,
            "valid_email": self.valid_email,
            "pattern": self.pattern,
            "pattern_order": self.pattern_order,
            "suggested_email": self.suggested_email,
            "is_catch_all": self.is_catch_all,
            "catch_all_check": self.catch_all_check,
            "mx_host": self.mx_host,
            "mx_source": self.mx_source,
            "smtp_code": self.smtp_code,
            "smtp_message": self.smtp_message,
            "attempts": self.attempts,
            "error": self.error,
            "checked_at": self.checked_at,
            "duration_seconds": self.duration_seconds,
        }

    def apply_state(self, data: Dict) -> None:
        for key, value in data.items():
            if hasattr(self, key):
                setattr(self, key, value)


# ---------------------------------------------------------------------------
# Sender-IP reputation block detection and persistent block list
# ---------------------------------------------------------------------------

# Reply fragments that identify a sender-IP reputation block as opposed to a
# temporary network failure or a recipient/mailbox rejection.
IP_BLOCK_PATTERNS = (
    r"vade\s+threat\s+list",
    r"\b(?:bad|poor)\s+reputation\b",
    r"\bip\s+(?:address\s+)?reputation\b",
    r"\bsender\s+ip\b",
    r"\bblacklisted\b",
    r"\b(?:spamhaus|spamcop|barracuda|cloudmark|uceprotect|proofpoint|sorbs|spamrats)\b",
    r"\b(?:mail\s+from|sender)\b[^\n]{0,80}\brefused\b",
    r"\bblocked\s+by\b[^\n]{0,60}\b(?:vade|spam|ip|reputation|rbl|dnsbl|threat|blacklist)\b",
    r"\byour\s+ip\b[^\n]{0,80}\b(?:blocked|blacklisted|banned|refused)\b",
    r"\bno\s+ptr\s+record\b",
)
_IP_BLOCK_RE = re.compile("|".join(IP_BLOCK_PATTERNS), re.IGNORECASE)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _clip(text: str, limit: int = 300) -> str:
    text = (text or "").replace("\r", " ").replace("\n", " ").strip()
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def is_ip_block_message(text: str) -> bool:
    """Return True when an SMTP/worker message indicates a sender-IP block."""
    return bool(text and _IP_BLOCK_RE.search(text))


def ip_block_evidence(
    error: str = "",
    attempts: Optional[Iterable[Dict]] = None,
) -> str:
    """Return the matching evidence text when a result looks IP-blocked."""
    candidates = [error or ""]
    for attempt in attempts or []:
        if isinstance(attempt, dict):
            candidates.append(attempt.get("message") or "")
    for text in candidates:
        if is_ip_block_message(text):
            return _clip(text)
    return ""


class IPBlockStore:
    """Domain-level block list persisted as JSON across runs."""

    _locks: Dict[str, threading.Lock] = {}
    _locks_guard = threading.Lock()

    def __init__(self, path: Optional[str] = None):
        path = path or os.environ.get("ENRICH_IP_BLOCK_FILE") or DEFAULT_IP_BLOCK_FILE
        self.path = Path(path)
        self._lock = self._lock_for(self.path)

    @classmethod
    def _lock_for(cls, path: Path) -> threading.Lock:
        key = str(path.resolve())
        with cls._locks_guard:
            lock = cls._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                cls._locks[key] = lock
            return lock

    def _load_locked(self) -> Dict[str, Dict]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            print(
                "[ip-block] could not read %s (%s); starting with an empty block list"
                % (self.path, exc)
            )
            return {}
        raw = data.get("domains") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            return {}
        return {
            str(k or "").strip().lower(): (v if isinstance(v, dict) else {})
            for k, v in raw.items()
            if str(k or "").strip()
        }

    def _save_locked(self, domains: Dict[str, Dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "updated_at": utc_now(),
            "domains": domains,
        }
        temp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        temp_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(temp_path, self.path)

    def __len__(self) -> int:
        with self._lock:
            return len(self._load_locked())

    def get(self, domain: str) -> Optional[Dict]:
        key = (domain or "").strip().lower()
        if not key:
            return None
        with self._lock:
            value = self._load_locked().get(key)
            return dict(value) if value else None

    def contains(self, domain: str) -> bool:
        return self.get(domain) is not None

    def domains(self) -> List[str]:
        with self._lock:
            return sorted(self._load_locked())

    def add(
        self,
        domain: str,
        reason: str = "",
        mx_host: str = "",
        evidence: str = "",
    ) -> bool:
        """Record (or refresh) a domain. Returns True when newly added."""
        key = (domain or "").strip().lower()
        if not key:
            return False
        now = utc_now()
        with self._lock:
            domains = self._load_locked()
            entry = domains.get(key)
            is_new = entry is None
            if entry is None:
                entry = {
                    "first_seen": now,
                    "block_count": 0,
                    "reasons": [],
                    "mx_hosts": [],
                    "evidence": [],
                }
                domains[key] = entry
            entry["last_seen"] = now
            entry["block_count"] = int(entry.get("block_count") or 0) + 1
            if reason:
                entry.setdefault("reasons", []).append(_clip(reason))
            if mx_host:
                entry.setdefault("mx_hosts", []).append(_clip(mx_host))
            if evidence:
                entry.setdefault("evidence", []).append(_clip(evidence))
            # Keep the entry lists compact.
            for field_name in ("reasons", "mx_hosts", "evidence"):
                values = entry.get(field_name) or []
                if len(values) > 10:
                    entry[field_name] = values[-10:]
            self._save_locked(domains)
        return is_new

    def clear(self) -> None:
        with self._lock:
            if self.path.exists():
                self.path.unlink()


def mark_domain_ip_blocked(
    domain: str,
    reason: str = "",
    mx_host: str = "",
    evidence: str = "",
    store: Optional[IPBlockStore] = None,
) -> bool:
    """Record a sender-IP reputation block for a domain."""
    return (store or IPBlockStore()).add(
        domain, reason=reason, mx_host=mx_host, evidence=evidence
    )


def is_domain_ip_blocked(domain: str, store: Optional[IPBlockStore] = None) -> bool:
    """Check whether a domain is already recorded as sender-IP blocked."""
    return (store or IPBlockStore()).contains(domain)
