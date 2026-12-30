"""MX resolution with caching, null-MX handling, and A-record fallback."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Dict, List

import dns.exception
import dns.resolver


@dataclass
class MXResult:
    domain: str
    hosts: List[str] = field(default_factory=list)
    source: str = ""  # mx | a_record | null | none | error
    error: str = ""


# Hostnames used by Proofpoint's hosted mail gateways (enterprise and Essentials).
PROOFPOINT_MX_SUFFIXES = ("pphosted.com", "ppe-hosted.com")


def is_proofpoint_mx(hosts: List[str]) -> bool:
    """Return True when any MX host belongs to a Proofpoint gateway."""
    for host in hosts or []:
        name = (host or "").strip().lower().rstrip(".")
        if not name:
            continue
        for suffix in PROOFPOINT_MX_SUFFIXES:
            if name == suffix or name.endswith("." + suffix):
                return True
    return False


class MXResolver:
    def __init__(self, timeout: float = 5.0, max_hosts: int = 2):
        self.timeout = timeout
        self.max_hosts = max(1, max_hosts)
        self._cache: Dict[str, MXResult] = {}
        self._lock = threading.Lock()

    def resolve(self, domain: str) -> MXResult:
        domain = (domain or "").strip().lower()
        if not domain:
            return MXResult(domain=domain, source="none", error="empty domain")

        with self._lock:
            cached = self._cache.get(domain)
        if cached is not None:
            return cached

        result = self._resolve_uncached(domain)

        with self._lock:
            self._cache[domain] = result
        return result

    # ------------------------------------------------------------------
    def _resolve_uncached(self, domain: str) -> MXResult:
        try:
            answers = dns.resolver.resolve(
                domain, "MX", lifetime=self.timeout, search=False
            )
            records = []
            for rdata in answers:
                exchange = str(rdata.exchange).rstrip(".").lower()
                records.append((int(rdata.preference), exchange))
            records.sort(key=lambda item: item[0])

            if not records:
                return self._a_record(domain, "no MX records")

            # RFC 7505 null MX: a single "." exchange means "no mail".
            if all(exchange in ("", ".") for _, exchange in records):
                return MXResult(
                    domain=domain,
                    hosts=[],
                    source="null",
                    error="domain publishes a null MX (does not accept mail)",
                )

            hosts: List[str] = []
            for _, exchange in records:
                if exchange in ("", "."):
                    continue
                if exchange not in hosts:
                    hosts.append(exchange)
                if len(hosts) >= self.max_hosts:
                    break

            if not hosts:
                return MXResult(
                    domain=domain,
                    hosts=[],
                    source="null",
                    error="domain publishes only a null MX",
                )
            return MXResult(domain=domain, hosts=hosts, source="mx")

        except dns.resolver.NXDOMAIN:
            return MXResult(
                domain=domain, hosts=[], source="none", error="domain does not exist (NXDOMAIN)"
            )
        except dns.resolver.NoAnswer:
            return self._a_record(domain, "no MX answer")
        except dns.resolver.NoNameservers as exc:
            return MXResult(
                domain=domain,
                hosts=[],
                source="error",
                error="DNS nameserver failure: %s" % exc,
            )
        except dns.exception.Timeout:
            return MXResult(
                domain=domain, hosts=[], source="error", error="DNS lookup timed out"
            )
        except Exception as exc:  # noqa: BLE001 - surface a useful reason
            return MXResult(
                domain=domain,
                hosts=[],
                source="error",
                error="DNS lookup failed: %s" % exc,
            )

    def _a_record(self, domain: str, reason: str) -> MXResult:
        """RFC 5321 implicit MX: fall back to the domain's A/AAAA record."""
        for record_type in ("A", "AAAA"):
            try:
                answers = dns.resolver.resolve(
                    domain, record_type, lifetime=self.timeout, search=False
                )
                if len(answers) > 0:
                    return MXResult(
                        domain=domain,
                        hosts=[domain],
                        source="a_record",
                        error="%s; using %s record as implicit MX" % (reason, record_type),
                    )
            except Exception:
                continue
        return MXResult(
            domain=domain,
            hosts=[],
            source="none",
            error="%s and no A/AAAA record" % reason,
        )
