"""Shared data models for lead-email-enricher."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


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
}

# Statuses that can be retried with --retry-failed.
RETRYABLE = {
    "blocked",
    "temp_fail",
    "timeout",
    "error",
    "pending",
}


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
