"""Configuration loaded from environment / .env and CLI overrides."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .domains import FREE_EMAIL_PROVIDERS, domain_from_email


class ConfigError(ValueError):
    pass


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "y", "on")


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except ValueError:
        raise ConfigError("%s must be an integer, got %r" % (name, value))


def _env_float(name: str, default: float) -> float:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    try:
        return float(value)
    except ValueError:
        raise ConfigError("%s must be a number, got %r" % (name, value))


def parse_session_spec(value: str):
    """Parse a session spec like '2/5' into (index, count)."""
    text = str(value).strip()
    parts = text.split("/")
    if len(parts) != 2:
        raise ConfigError("session must look like K/N, e.g. 2/5, got %r" % value)
    try:
        index, count = int(parts[0]), int(parts[1])
    except ValueError:
        raise ConfigError("session must contain integers like 2/5, got %r" % value)
    if count < 1:
        raise ConfigError("session count must be at least 1, got %r" % value)
    if not (1 <= index <= count):
        raise ConfigError(
            "session index must be between 1 and %d, got %r" % (count, value)
        )
    return index, count


@dataclass
class Config:
    # Transport
    transport: str = "ssh"  # ssh | local
    ssh_host: str = ""
    ssh_port: int = 22
    ssh_user: str = ""
    ssh_key: str = ""
    ssh_key_passphrase: str = ""
    ssh_password: str = ""
    ssh_strict_host_key: bool = False
    ssh_timeout: float = 20.0
    remote_python: str = "python3"

    # SMTP
    smtp_port: int = 25
    smtp_timeout: float = 10.0
    helo_hostname: str = ""
    mail_from: str = ""

    # Pacing
    concurrency: int = 1
    delay_seconds: float = 6.0
    delay_jitter_seconds: float = 2.0
    max_rcpt_per_session: int = 40
    max_seconds_per_domain: int = 1800
    greylist_retry_seconds: float = 0.0

    # Behaviour
    probe_catchall: bool = False
    dry_run: bool = False
    skip_port25_check: bool = False
    port25_check_host: str = "gmail-smtp-in.l.google.com"
    port25_check_port: int = 25
    max_mx_hosts: int = 2
    mx_timeout: float = 5.0
    park_proofpoint: bool = False
    ip_block_file: str = "results/ip-blocked-domains.json"

    # Sessions: process only slice K of N of the ordered domain list per run
    session_index: Optional[int] = None
    session_count: Optional[int] = None

    # Output
    out_dir: str = "results"
    resume: Optional[bool] = None  # None = auto
    retry_failed: bool = False

    verbose: bool = False

    @classmethod
    def from_env(cls) -> "Config":
        cfg = cls()
        cfg.transport = os.environ.get("ENRICH_TRANSPORT", cfg.transport).strip() or "ssh"
        cfg.ssh_host = (
            os.environ.get("VPS_HOST")
            or os.environ.get("SSH_HOST")
            or os.environ.get("KAMATERA_IP")
            or ""
        ).strip()
        cfg.ssh_port = _env_int("VPS_PORT", _env_int("SSH_PORT", cfg.ssh_port))
        cfg.ssh_user = (os.environ.get("VPS_USER") or os.environ.get("SSH_USER") or "").strip()
        cfg.ssh_key = (
            os.environ.get("VPS_SSH_KEY")
            or os.environ.get("SSH_KEY")
            or os.environ.get("SSH_KEY_PATH")
            or ""
        ).strip()
        cfg.ssh_key_passphrase = (
            os.environ.get("VPS_SSH_KEY_PASSPHRASE")
            or os.environ.get("SSH_KEY_PASSPHRASE")
            or ""
        )
        cfg.ssh_password = (
            os.environ.get("VPS_SSH_PASSWORD") or os.environ.get("SSH_PASSWORD") or ""
        )
        cfg.ssh_strict_host_key = _env_bool(
            "VPS_STRICT_HOST_KEY", _env_bool("SSH_STRICT_HOST_KEY", False)
        )
        cfg.ssh_timeout = _env_float("VPS_SSH_TIMEOUT", cfg.ssh_timeout)
        cfg.remote_python = (
            os.environ.get("VPS_REMOTE_PYTHON")
            or os.environ.get("REMOTE_PYTHON")
            or cfg.remote_python
        ).strip()

        cfg.smtp_port = _env_int("SMTP_PORT", cfg.smtp_port)
        cfg.smtp_timeout = _env_float("SMTP_TIMEOUT", cfg.smtp_timeout)
        cfg.helo_hostname = (
            os.environ.get("SMTP_HELO_HOSTNAME")
            or os.environ.get("SMTP_HELO")
            or ""
        ).strip()
        cfg.mail_from = (
            os.environ.get("SMTP_MAIL_FROM")
            or os.environ.get("SMTP_FROM")
            or ""
        ).strip()

        cfg.concurrency = _env_int("ENRICH_CONCURRENCY", cfg.concurrency)
        cfg.delay_seconds = _env_float("ENRICH_DELAY_SECONDS", cfg.delay_seconds)
        cfg.delay_jitter_seconds = _env_float(
            "ENRICH_DELAY_JITTER_SECONDS", cfg.delay_jitter_seconds
        )
        cfg.max_rcpt_per_session = _env_int(
            "ENRICH_MAX_RCPT_PER_SESSION", cfg.max_rcpt_per_session
        )
        cfg.max_seconds_per_domain = _env_int(
            "ENRICH_MAX_SECONDS_PER_DOMAIN", cfg.max_seconds_per_domain
        )
        cfg.greylist_retry_seconds = _env_float(
            "ENRICH_GREYLIST_RETRY_SECONDS", cfg.greylist_retry_seconds
        )
        cfg.probe_catchall = _env_bool("ENRICH_PROBE_CATCHALL", cfg.probe_catchall)
        cfg.skip_port25_check = _env_bool(
            "ENRICH_SKIP_PORT25_CHECK", cfg.skip_port25_check
        )
        cfg.port25_check_host = (
            os.environ.get("ENRICH_PORT25_CHECK_HOST") or cfg.port25_check_host
        ).strip()
        cfg.port25_check_port = _env_int(
            "ENRICH_PORT25_CHECK_PORT", cfg.port25_check_port
        )
        cfg.max_mx_hosts = _env_int("ENRICH_MAX_MX_HOSTS", cfg.max_mx_hosts)
        cfg.mx_timeout = _env_float("ENRICH_MX_TIMEOUT", cfg.mx_timeout)
        cfg.park_proofpoint = _env_bool(
            "ENRICH_PARK_PROOFPOINT", cfg.park_proofpoint
        )
        cfg.ip_block_file = (
            os.environ.get("ENRICH_IP_BLOCK_FILE") or cfg.ip_block_file
        ).strip() or cfg.ip_block_file
        session_env = (os.environ.get("ENRICH_SESSION") or "").strip()
        if session_env:
            cfg.session_index, cfg.session_count = parse_session_spec(session_env)
        return cfg

    # ------------------------------------------------------------------
    def derive_defaults(self) -> None:
        """Derive HELO / MAIL FROM from each other when only one is set."""
        if self.helo_hostname and not self.mail_from:
            self.mail_from = "probe@%s" % self.helo_hostname
        elif self.mail_from and not self.helo_hostname:
            mail_domain = domain_from_email(self.mail_from)
            if mail_domain:
                self.helo_hostname = "verifier.%s" % mail_domain

    def validate(self, require_smtp: bool = True) -> None:
        self.derive_defaults()

        if self.concurrency < 1:
            raise ConfigError("concurrency must be at least 1")
        if self.delay_seconds < 0:
            raise ConfigError("delay-seconds cannot be negative")
        if self.delay_jitter_seconds < 0:
            raise ConfigError("delay-jitter-seconds cannot be negative")
        if self.session_index is not None or self.session_count is not None:
            if self.session_index is None or self.session_count is None:
                raise ConfigError("session index and count must be set together")
            if self.session_count < 1:
                raise ConfigError("session count must be at least 1")
            if not (1 <= self.session_index <= self.session_count):
                raise ConfigError(
                    "session index must be between 1 and %d" % self.session_count
                )
        if not (1 <= self.smtp_port <= 65535):
            raise ConfigError("SMTP port must be between 1 and 65535")
        if self.smtp_timeout <= 0:
            raise ConfigError("SMTP timeout must be greater than 0")
        if self.max_rcpt_per_session < 1:
            raise ConfigError("max-rcpt-per-session must be at least 1")

        if self.dry_run:
            return

        if self.transport not in ("ssh", "local"):
            raise ConfigError("transport must be 'ssh' or 'local'")

        if self.transport == "ssh":
            if not self.ssh_host:
                raise ConfigError(
                    "VPS host is required for SSH transport. Set VPS_HOST in .env "
                    "or pass --ssh-host (or use --transport local)."
                )
            if self.ssh_host.startswith("203.0.113."):
                raise ConfigError(
                    "VPS_HOST is still the example address. Open .env and replace it "
                    "with your real VPS IP."
                )
            if not self.ssh_user:
                raise ConfigError(
                    "SSH user is required. Set VPS_USER in .env or pass --ssh-user."
                )
            if self.ssh_password == "PASTE_YOUR_VPS_PASSWORD_HERE":
                raise ConfigError(
                    "VPS_SSH_PASSWORD is still the placeholder. Open .env and put your "
                    "real VPS password, or comment it out and use VPS_SSH_KEY instead."
                )
            if self.ssh_key:
                key_path = Path(os.path.expanduser(self.ssh_key))
                if not key_path.exists():
                    raise ConfigError("SSH key not found: %s" % key_path)

        if not require_smtp:
            return

        if not self.helo_hostname:
            raise ConfigError(
                "SMTP HELO hostname is required. Set SMTP_HELO_HOSTNAME (for "
                "example verifier.yourdomain.com) or pass --helo."
            )
        if not self.mail_from or "@" not in self.mail_from:
            raise ConfigError(
                "A valid SMTP MAIL FROM address is required. Set SMTP_MAIL_FROM "
                "(for example probe@yourdomain.com) or pass --mail-from."
            )
        if "yourdomain" in self.helo_hostname or "yourdomain" in self.mail_from:
            raise ConfigError(
                "SMTP_HELO_HOSTNAME / SMTP_MAIL_FROM are still examples. Open .env "
                "and use a throwaway domain you control, e.g. "
                "verifier.mydomain.com and probe@verifier.mydomain.com."
            )
        for label, value in (
            ("HELO hostname", self.helo_hostname),
            ("MAIL FROM", self.mail_from),
        ):
            if any(character in value for character in "\r\n\t "):
                raise ConfigError("%s must not contain whitespace or CR/LF" % label)
        mail_domain = domain_from_email(self.mail_from)
        if not mail_domain:
            raise ConfigError("MAIL FROM has an invalid domain: %s" % self.mail_from)
        if mail_domain in FREE_EMAIL_PROVIDERS:
            raise ConfigError(
                "MAIL FROM uses a free email provider (%s). Use an address on a "
                "throwaway domain you control, e.g. probe@verifier.yourdomain.com."
                % mail_domain
            )

    def public_dict(self) -> dict:
        """Config summary safe to write to logs / summary JSON."""
        return {
            "transport": self.transport,
            "ssh_host": self.ssh_host,
            "ssh_port": self.ssh_port,
            "ssh_user": self.ssh_user,
            "ssh_key": Path(self.ssh_key).name if self.ssh_key else "",
            "ssh_strict_host_key": self.ssh_strict_host_key,
            "smtp_port": self.smtp_port,
            "smtp_timeout": self.smtp_timeout,
            "helo_hostname": self.helo_hostname,
            "mail_from": self.mail_from,
            "concurrency": self.concurrency,
            "delay_seconds": self.delay_seconds,
            "delay_jitter_seconds": self.delay_jitter_seconds,
            "max_rcpt_per_session": self.max_rcpt_per_session,
            "max_seconds_per_domain": self.max_seconds_per_domain,
            "greylist_retry_seconds": self.greylist_retry_seconds,
            "session": (
                "%d/%d" % (self.session_index, self.session_count)
                if self.session_index and self.session_count
                else None
            ),
            "probe_catchall": self.probe_catchall,
            "max_mx_hosts": self.max_mx_hosts,
            "park_proofpoint": self.park_proofpoint,
            "ip_block_file": self.ip_block_file,
        }
