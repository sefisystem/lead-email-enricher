#!/usr/bin/env python3
"""
Remote SMTP probe worker for lead-email-enricher.

This file is deliberately standalone: it is uploaded to the VPS and run with
the VPS system Python. It imports only the standard library.

Wire protocol
-------------
stdin  : exactly one JSON object (the payload)
stdout : newline-delimited JSON events (NDJSON)
stderr : human-readable diagnostics

Safety
------
The worker NEVER sends the SMTP DATA command. It only performs:
    EHLO / HELO
    MAIL FROM
    RCPT TO
    RSET
    QUIT

No message body is ever transmitted, so no email is delivered.

Payload
-------
{
  "domain": "example.com",
  "mx_hosts": ["mx1.example.com", "mx2.example.com"],
  "port": 25,
  "timeout": 10,
  "helo": "verifier.example.com",
  "mail_from": "probe@example.com",
  "delay_seconds": 6,
  "delay_jitter_seconds": 2,
  "max_rcpt_per_session": 40,
  "max_seconds": 1800,
  "greylist_retry_seconds": 0,
  "probe_catchall": false,
  "catchall_probes": ["john@example.com", "johndoe@example.com", "jdoe@example.com"],
  "leads": [
    {"id": "lead-1",
     "candidates": [
       {"order": 1, "key": "first", "email": "john@example.com"},
       ...
     ]}
  ]
}

Events
------
{"event":"start", ...}
{"event":"connect", "mx_host": "...", "code": 220, "banner": "..."}
{"event":"connect_failed", "mx_host": "...", "error": "..."}
{"event":"control", "mode": "first_three_candidates",
 "probe": "john@example.com", "probes": [...], "code": 250,
 "class": "accepted", "message": "...", "accepted": true,
 "check": "accepted"}
{"event":"lead", "id": "...", "status": "valid", "email": "...",
 "pattern": "first", "order": 1, "attempts": [...]}
{"event":"done", "catch_all": true, "rcpt_count": 8, "elapsed": 12.4,
 "errors": [...]}
{"event":"fatal", "error": "...", "traceback": "..."}
"""

from __future__ import annotations

import argparse
import json
import random
import re
import socket
import sys
import time
import traceback

CRLF = "\r\n"
REPLY_RE = re.compile(r"^(\d{3})([ -])(.*)$")
MAX_MESSAGE_LEN = 300


# ---------------------------------------------------------------------------
# Reply classification
# ---------------------------------------------------------------------------
POLICY_WORDS = (
    "spam",
    "blocklist",
    "blacklist",
    "blocked",
    "block list",
    "policy",
    "denied",
    "reputation",
    "rbl",
    "dnsbl",
    "spamhaus",
    "not permitted",
    "access denied",
    "poor reputation",
    "service refused",
)

UNKNOWN_USER_WORDS = (
    "user unknown",
    "unknown user",
    "no such user",
    "does not exist",
    "doesn't exist",
    "not found",
    "no mailbox",
    "mailbox unavailable",
    "invalid recipient",
    "recipient rejected",
    "unknown recipient",
    "no such recipient",
    "address rejected",
    "not exist",
    "invalid mailbox",
    "mailbox not found",
    "unknown address",
    "recipient address rejected",
)


# Phrases that unambiguously mean "this recipient does not exist" even when
# the server also uses a 5.7.x enhanced code (some servers reply
# "554 5.7.1 sorry, no such address!" for unknown recipients).
DEFINITE_UNKNOWN_WORDS = (
    "no such user",
    "unknown user",
    "user unknown",
    "no such address",
    "does not exist",
    "doesn't exist",
    "no mailbox",
    "no such recipient",
    "unknown recipient",
    "recipient not found",
    "mailbox not found",
    "invalid recipient",
    "invalid mailbox",
)


def classify_reply(code: int, text: str) -> str:
    """Classify an SMTP reply.

    Returns one of: accepted, rejected, blocked, temp, unknown.
    """
    if code is None:
        return "unknown"
    t = (text or "").lower()

    if 200 <= code < 300:
        return "accepted"
    if code in (421, 450, 451, 452):
        return "temp"
    if 500 <= code < 600:
        # Exchange Online's directory-based edge blocking (DBEB) reports
        # unknown recipients as "550 5.4.1 Recipient address rejected: Access
        # denied". That is a recipient rejection, not a policy block of our
        # sender, so check it before the generic policy words.
        if "5.4.1" in t and "recipient address rejected" in t:
            return "rejected"
        # Explicit "no such user/address" wording wins over a 5.7.x code or a
        # generic policy word, because it is an unambiguous mailbox rejection.
        if any(word in t for word in DEFINITE_UNKNOWN_WORDS):
            return "rejected"
        if "5.7." in t or any(word in t for word in POLICY_WORDS):
            return "blocked"
        if "5.1.1" in t or any(word in t for word in UNKNOWN_USER_WORDS):
            return "rejected"
        # A generic 5xx on RCPT is a definitive rejection for our purposes.
        return "rejected"
    return "unknown"


def _short(text: str) -> str:
    text = (text or "").replace("\r", " ").replace("\n", " ").strip()
    if len(text) > MAX_MESSAGE_LEN:
        return text[: MAX_MESSAGE_LEN - 3] + "..."
    return text


# ---------------------------------------------------------------------------
# SMTP connection
# ---------------------------------------------------------------------------
class SMTPError(Exception):
    pass


class SMTPConnectionError(SMTPError):
    pass


class SMTPProtocolError(SMTPError):
    pass


class DomainBlocked(SMTPError):
    def __init__(self, code, message):
        self.code = code
        self.message = message
        super().__init__("domain blocked: %s %s" % (code, message))


class DomainTempFail(SMTPError):
    def __init__(self, code, message):
        self.code = code
        self.message = message
        super().__init__("domain temporary failure: %s %s" % (code, message))


class SMTPConnection:
    """A minimal SMTP connection that only negotiates up to RCPT TO."""

    def __init__(self, host, port, timeout, helo, mail_from):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.helo = helo or "localhost"
        self.mail_from_address = mail_from
        self.sock = None
        self.file = None
        self.banner = ""

    # -- lifecycle ---------------------------------------------------------
    def connect(self):
        self.close()
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self.sock.settimeout(self.timeout)
        self.file = self.sock.makefile("rb")

        code, message, lines = self.read_reply()
        self.banner = message
        if code != 220:
            raise SMTPConnectionError("unexpected greeting %s: %s" % (code, message))
        return code, message

    def close(self):
        try:
            if self.file is not None:
                self.file.close()
        except Exception:
            pass
        try:
            if self.sock is not None:
                self.sock.close()
        except Exception:
            pass
        self.file = None
        self.sock = None

    # -- I/O ---------------------------------------------------------------
    def read_reply(self):
        if self.file is None:
            raise SMTPConnectionError("not connected")
        lines = []
        for _ in range(200):
            raw = self.file.readline()
            if not raw:
                raise SMTPConnectionError("connection closed while reading reply")
            text = raw.decode("utf-8", "replace").rstrip("\r\n")
            lines.append(text)
            match = REPLY_RE.match(text)
            if not match:
                # Tolerate non-standard banner text; keep reading for a code.
                continue
            if match.group(2) == " ":
                return int(match.group(1)), "\n".join(lines), lines
        raise SMTPProtocolError("reply exceeded 200 lines")

    def send(self, line):
        if self.sock is None:
            raise SMTPConnectionError("not connected")
        self.sock.sendall((line + CRLF).encode("utf-8", "replace"))

    def command(self, line):
        self.send(line)
        return self.read_reply()

    # -- commands ----------------------------------------------------------
    def ehlo(self):
        code, message, _ = self.command("EHLO %s" % self.helo)
        if 200 <= code < 300:
            return code, message
        # Some servers only speak HELO, or reject EHLO for other reasons.
        code, message, _ = self.command("HELO %s" % self.helo)
        return code, message

    def mail_from(self):
        return self.command("MAIL FROM:<%s>" % self.mail_from_address)

    def rcpt_to(self, address):
        return self.command("RCPT TO:<%s>" % address)

    def rset(self):
        return self.command("RSET")

    def quit(self):
        try:
            self.send("QUIT")
            # Best effort; the server may close immediately.
            self.read_reply()
        except Exception:
            pass
        finally:
            self.close()


# ---------------------------------------------------------------------------
# Domain prober
# ---------------------------------------------------------------------------
class DomainProber:
    def __init__(self, payload, emit):
        self.payload = payload
        self.emit = emit
        self.domain = payload["domain"]
        self.mx_hosts = list(payload.get("mx_hosts") or [])
        self.port = int(payload.get("port", 25))
        self.timeout = float(payload.get("timeout", 10))
        self.helo = payload.get("helo") or "localhost"
        self.mail_from = payload.get("mail_from") or ""
        self.delay_seconds = float(payload.get("delay_seconds", 6.0))
        self.delay_jitter_seconds = float(payload.get("delay_jitter_seconds", 0.0))
        self.max_rcpt = int(payload.get("max_rcpt_per_session", 40))
        self.max_seconds = float(payload.get("max_seconds", 900))
        self.greylist_retry_seconds = float(payload.get("greylist_retry_seconds", 0))
        self.probe_catchall = bool(payload.get("probe_catchall", False))
        self.catchall_probes = []
        if "catchall_probes" in payload:
            raw_probes = payload.get("catchall_probes") or []
        else:
            # Backward-compatible fallback for older payloads: use the first
            # generated (non-provided) candidate addresses across the leads.
            raw_probes = []
            for lead in payload.get("leads") or []:
                for candidate in lead.get("candidates") or []:
                    if candidate.get("key") == "provided":
                        continue
                    raw_probes.append(candidate.get("email", ""))
        for email in raw_probes:
            email = (email or "").strip()
            if email and email not in self.catchall_probes:
                self.catchall_probes.append(email)
            if len(self.catchall_probes) >= 3:
                break

        self.conn = None
        self.mx_index = 0
        self.current_host = None
        self.rcpt_count = 0
        self.errors = []
        self.probe_cache = {}
        self.start_time = time.time()
        self.last_handshake_at = None
        self.domain_dead = False
        self.catch_all = None
        self.catch_all_check = "inconclusive"
        self.control_event = None
        self.connect_error = "could not connect to any MX host"

    # -- helpers -----------------------------------------------------------
    def elapsed(self):
        return time.time() - self.start_time

    def budget_left(self):
        return self.elapsed() < self.max_seconds

    def pace_handshake(self):
        """Wait so handshakes are spaced by delay_seconds plus random jitter.

        Called before every SMTP handshake attempt (connection and each RCPT
        probe), never after, so the first attempt of a domain starts at once.
        Each gap draws a fresh random jitter in [0, delay_jitter_seconds] so
        the probing rhythm is not perfectly regular.
        """
        if self.delay_seconds <= 0 and self.delay_jitter_seconds <= 0:
            self.last_handshake_at = time.time()
            return
        if self.last_handshake_at is not None:
            gap = self.delay_seconds
            if self.delay_jitter_seconds > 0:
                gap += random.uniform(0.0, self.delay_jitter_seconds)
            remaining = self.last_handshake_at + gap - time.time()
            if remaining > 0:
                time.sleep(remaining)
        self.last_handshake_at = time.time()

    # -- connection --------------------------------------------------------
    def connect(self):
        """Connect to the first working MX, EHLO, and open a transaction."""
        errors = []
        attempts = 0
        while self.mx_index < len(self.mx_hosts):
            if attempts:
                # Every extra MX host is another handshake; keep it paced.
                self.pace_handshake()
            attempts += 1
            host = self.mx_hosts[self.mx_index]
            conn = SMTPConnection(
                host=host,
                port=self.port,
                timeout=self.timeout,
                helo=self.helo,
                mail_from=self.mail_from,
            )
            try:
                code, banner = conn.connect()
                ehlo_code, ehlo_msg = conn.ehlo()
                if not (200 <= ehlo_code < 300):
                    raise SMTPConnectionError(
                        "EHLO/HELO failed: %s %s" % (ehlo_code, ehlo_msg)
                    )
                mail_code, mail_msg, _ = conn.mail_from()
                if not (200 <= mail_code < 300):
                    conn.close()
                    if 500 <= mail_code < 600:
                        raise DomainBlocked(mail_code, mail_msg)
                    raise DomainTempFail(mail_code, mail_msg)
                self.conn = conn
                self.current_host = host
                self.rcpt_count = 0
                self.emit(
                    {
                        "event": "connect",
                        "mx_host": host,
                        "code": code,
                        "banner": _short(banner),
                        "ehlo_code": ehlo_code,
                        "mail_from_code": mail_code,
                    }
                )
                return True
            except (DomainBlocked, DomainTempFail):
                conn.close()
                raise
            except Exception as exc:
                conn.close()
                errors.append("%s: %s" % (host, exc))
                self.emit(
                    {"event": "connect_failed", "mx_host": host, "error": _short(str(exc))}
                )
                self.mx_index += 1

        self.errors.extend(errors)
        if errors:
            # Keep the MX reasons (e.g. a 521/554 greeting block) visible in
            # the per-lead error column instead of a generic message.
            self.connect_error = "MX connection failed: " + "; ".join(errors[-3:])
        return False

    def ensure_connection(self):
        if self.conn is not None:
            return True
        if self.mx_index >= len(self.mx_hosts):
            return False
        return self.connect()

    def reconnect(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None
        return self.connect()

    def reset_transaction(self):
        """RSET and re-open the MAIL FROM transaction after a batch of RCPTs."""
        if self.conn is None:
            return False
        try:
            code, message, _ = self.conn.rset()
            if not (200 <= code < 300):
                raise SMTPConnectionError("RSET failed: %s %s" % (code, message))
            code, message, _ = self.conn.mail_from()
            if not (200 <= code < 300):
                raise SMTPConnectionError("MAIL FROM failed: %s %s" % (code, message))
            return True
        except Exception as exc:
            self.errors.append("reset: %s" % exc)
            self.conn.close()
            self.conn = None
            return False

    def close(self):
        if self.conn is not None:
            self.conn.quit()
            self.conn = None

    # -- probes ------------------------------------------------------------
    def probe(self, email, use_cache=True):
        """Probe one address. Returns a dict with code/class/message."""
        if use_cache and email in self.probe_cache:
            return self.probe_cache[email]

        result = {
            "code": None,
            "message": "connection failed",
            "class": "connection_error",
        }
        for attempt in (1, 2):
            self.pace_handshake()
            if not self.ensure_connection():
                result = {
                    "code": None,
                    "message": _short(self.connect_error),
                    "class": "connection_error",
                }
                break
            try:
                if self.rcpt_count >= self.max_rcpt:
                    self.reconnect()
                    if self.conn is None:
                        raise SMTPConnectionError("reconnect failed at RCPT limit")
                code, message, _ = self.conn.rcpt_to(email)
                self.rcpt_count += 1
                cls = classify_reply(code, message)
                result = {"code": code, "message": _short(message), "class": cls}
                if code == 421:
                    # Server is closing the channel; reconnect next time.
                    self.conn.close()
                    self.conn = None
                break
            except Exception as exc:
                self.errors.append("probe %s: %s" % (email, exc))
                if self.conn is not None:
                    self.conn.close()
                    self.conn = None
                if attempt == 2:
                    result = {
                        "code": None,
                        "message": _short(str(exc)),
                        "class": "connection_error",
                    }
                else:
                    time.sleep(0.5)

        self.probe_cache[email] = result
        return result

    # -- flow --------------------------------------------------------------
    def run_catch_all_check(self):
        """Infer catch-all status from the first three generated candidate guesses.

        Instead of probing a random control mailbox, probe up to three real
        candidate addresses in order:

        * all three accepted (2xx)  -> the domain is catch-all;
        * any one rejected (5xx)   -> not catch-all (stop early);
        * no rejection and not all three accepted (4xx / blocked / connection
          failure) -> inconclusive, keep the leads retryable;
        * fewer than three generated candidates (e.g. supplied-address-only
          leads or free-provider addresses) -> not applicable; test the
          supplied address directly.
        """
        probes = []
        if len(self.catchall_probes) < 3:
            self.catch_all = None
            self.catch_all_check = "not_applicable"
            event = {
                "event": "control",
                "mode": "first_three_candidates",
                "probe": "",
                "probes": [],
                "code": None,
                "class": "not_applicable",
                "message": "fewer than 3 guessed candidate addresses",
                "accepted": None,
                "check": self.catch_all_check,
            }
            self.control_event = event
            self.emit(event)
            return

        last = None
        for email in self.catchall_probes:
            result = self.probe(email)
            item = {
                "email": email,
                "code": result["code"],
                "class": result["class"],
                "message": result["message"],
            }
            if result["class"] == "temp" and self.greylist_retry_seconds > 0:
                time.sleep(self.greylist_retry_seconds)
                result = self.probe(email, use_cache=False)
                item["retried"] = True
                item["retry_code"] = result["code"]
                item["retry_class"] = result["class"]
                item["retry_message"] = result["message"]
                item["code"] = result["code"]
                item["class"] = result["class"]
                item["message"] = result["message"]
            probes.append(item)
            last = item
            cls = result["class"]
            if cls == "accepted":
                continue
            if cls == "rejected":
                self.catch_all = False
                self.catch_all_check = "rejected"
            else:
                self.catch_all = None
                self.catch_all_check = "inconclusive"
            break
        else:
            self.catch_all = True
            self.catch_all_check = "accepted"

        last = last or {"code": None, "class": "unknown", "message": ""}
        event = {
            "event": "control",
            "mode": "first_three_candidates",
            "probe": self.catchall_probes[0],
            "probes": probes,
            "code": last.get("code"),
            "class": last.get("class"),
            "message": last.get("message", ""),
            "accepted": self.catch_all,
            "check": self.catch_all_check,
        }
        self.control_event = event
        self.emit(event)
        # Start the candidate probes with a clean transaction.
        if self.conn is not None and not self.domain_dead:
            self.reset_transaction()

    def run_lead(self, lead):
        lead_id = lead.get("id")
        candidates = list(lead.get("candidates") or [])
        suggested = candidates[0]["email"] if candidates else ""

        if self.catch_all and not self.probe_catchall:
            self.emit(
                {
                    "event": "lead",
                    "id": lead_id,
                    "status": "catch_all",
                    "email": "",
                    "pattern": "",
                    "order": 0,
                    "suggested_email": suggested,
                    "attempts": [],
                }
            )
            return

        attempts = []
        status = "not_found"
        valid_email = ""
        valid_pattern = ""
        valid_order = 0
        saw_temp = False
        saw_blocked = False
        saw_rejected = False
        connection_failed = False

        for cand in candidates:
            if not self.budget_left():
                status = "timeout"
                self.errors.append("domain time budget exceeded")
                break

            email = cand.get("email", "")
            result = self.probe(email)
            attempt = {
                "order": cand.get("order", 0),
                "pattern": cand.get("key", ""),
                "email": email,
                "code": result["code"],
                "class": result["class"],
                "message": result["message"],
            }

            # Optional single retry for greylisting.
            if (
                result["class"] == "temp"
                and self.greylist_retry_seconds > 0
                and not attempt.get("retried")
            ):
                time.sleep(self.greylist_retry_seconds)
                retry = self.probe(email, use_cache=False)
                attempt["retried"] = True
                attempt["retry_code"] = retry["code"]
                attempt["retry_class"] = retry["class"]
                attempt["retry_message"] = retry["message"]
                result = retry

            attempts.append(attempt)

            if result["class"] == "accepted":
                status = "valid_on_catchall" if self.catch_all else "valid"
                valid_email = email
                valid_pattern = cand.get("key", "")
                valid_order = cand.get("order", 0)
                break
            if result["class"] == "temp":
                saw_temp = True
            elif result["class"] == "blocked":
                saw_blocked = True
            elif result["class"] == "rejected":
                saw_rejected = True
            elif result["class"] == "connection_error":
                connection_failed = True
                status = "blocked"
                break

        if not valid_email and status not in ("timeout", "blocked"):
            # Never fold an inconclusive (temp/blocked) attempt into not_found.
            # Only leads where every probed candidate was rejected are proven
            # not_found; any throttle/policy block stays retryable.
            if connection_failed:
                status = "blocked"
            elif saw_blocked:
                status = "blocked"
            elif saw_temp:
                status = "temp_fail"
            else:
                status = "not_found"

        if connection_failed:
            self.domain_dead = True

        self.emit(
            {
                "event": "lead",
                "id": lead_id,
                "status": status,
                "email": valid_email,
                "pattern": valid_pattern,
                "order": valid_order,
                "suggested_email": suggested,
                "attempts": attempts,
                "mx_host": self.current_host,
            }
        )

        if self.conn is not None and not self.domain_dead:
            self.reset_transaction()

    def run(self):
        leads = list(self.payload.get("leads") or [])
        self.emit(
            {
                "event": "start",
                "domain": self.domain,
                "mx_hosts": self.mx_hosts,
                "leads": len(leads),
                "python": sys.version.split()[0],
            }
        )

        if not self.mx_hosts:
            for lead in leads:
                self.emit(
                    {
                        "event": "lead",
                        "id": lead.get("id"),
                        "status": "error",
                        "email": "",
                        "pattern": "",
                        "order": 0,
                        "suggested_email": "",
                        "attempts": [],
                        "error": "no MX hosts",
                    }
                )
            self.emit(
                {
                    "event": "done",
                    "catch_all": None,
                    "rcpt_count": 0,
                    "elapsed": self.elapsed(),
                    "errors": ["no MX hosts"],
                }
            )
            return 0

        try:
            self.pace_handshake()
            connected = self.connect()
        except DomainBlocked as exc:
            self.emit(
                {
                    "event": "domain_blocked",
                    "code": exc.code,
                    "message": _short(exc.message),
                }
            )
            for lead in leads:
                self.emit(
                    {
                        "event": "lead",
                        "id": lead.get("id"),
                        "status": "blocked",
                        "email": "",
                        "pattern": "",
                        "order": 0,
                        "suggested_email": "",
                        "attempts": [],
                        "error": "MAIL FROM rejected: %s %s"
                        % (exc.code, _short(exc.message)),
                    }
                )
            self.emit(
                {
                    "event": "done",
                    "catch_all": None,
                    "rcpt_count": 0,
                    "elapsed": self.elapsed(),
                    "errors": ["MAIL FROM rejected: %s" % exc.code],
                }
            )
            return 0
        except DomainTempFail as exc:
            self.emit(
                {
                    "event": "domain_tempfail",
                    "code": exc.code,
                    "message": _short(exc.message),
                }
            )
            for lead in leads:
                self.emit(
                    {
                        "event": "lead",
                        "id": lead.get("id"),
                        "status": "temp_fail",
                        "email": "",
                        "pattern": "",
                        "order": 0,
                        "suggested_email": "",
                        "attempts": [],
                        "error": "MAIL FROM temporary failure: %s %s"
                        % (exc.code, _short(exc.message)),
                    }
                )
            self.emit(
                {
                    "event": "done",
                    "catch_all": None,
                    "rcpt_count": 0,
                    "elapsed": self.elapsed(),
                    "errors": ["MAIL FROM temporary failure: %s" % exc.code],
                }
            )
            return 0

        if not connected:
            for lead in leads:
                self.emit(
                    {
                        "event": "lead",
                        "id": lead.get("id"),
                        "status": "blocked",
                        "email": "",
                        "pattern": "",
                        "order": 0,
                        "suggested_email": "",
                        "attempts": [],
                        "error": _short(self.connect_error),
                    }
                )
            self.emit(
                {
                    "event": "done",
                    "catch_all": None,
                    "rcpt_count": 0,
                    "elapsed": self.elapsed(),
                    "errors": self.errors[-5:],
                }
            )
            return 0

        self.run_catch_all_check()

        if self.catch_all_check == "inconclusive":
            # We could not establish whether the domain is catch-all (e.g. a
            # check candidate was greylisted or policy-blocked). Do not probe
            # further candidates: a 250 here could be catch-all acceptance, so
            # keep the leads retryable instead of claiming a verified address.
            control = self.control_event or {}
            control_class = control.get("class", "")
            status = "temp_fail" if control_class == "temp" else "blocked"
            detail = "catch-all check inconclusive (%s, %s): %s" % (
                control.get("code"),
                control_class or "unknown",
                control.get("message", ""),
            )
            for lead in leads:
                candidates = lead.get("candidates") or []
                self.emit(
                    {
                        "event": "lead",
                        "id": lead.get("id"),
                        "status": status,
                        "email": "",
                        "pattern": "",
                        "order": 0,
                        "suggested_email": (
                            candidates[0].get("email", "") if candidates else ""
                        ),
                        "attempts": [],
                        "error": _short(detail),
                    }
                )
            self.close()
            self.emit(
                {
                    "event": "done",
                    "catch_all": None,
                    "control": self.control_event,
                    "rcpt_count": self.rcpt_count,
                    "elapsed": round(self.elapsed(), 2),
                    "errors": self.errors[-10:],
                }
            )
            return 0

        for lead in leads:
            if self.domain_dead:
                self.emit(
                    {
                        "event": "lead",
                        "id": lead.get("id"),
                        "status": "blocked",
                        "email": "",
                        "pattern": "",
                        "order": 0,
                        "suggested_email": "",
                        "attempts": [],
                        "error": "domain connection failed",
                    }
                )
                continue
            self.run_lead(lead)

        self.close()
        self.emit(
            {
                "event": "done",
                "catch_all": self.catch_all,
                "control": self.control_event,
                "rcpt_count": self.rcpt_count,
                "elapsed": round(self.elapsed(), 2),
                "errors": self.errors[-10:],
            }
        )
        return 0


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------
def emit_json(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":"), ensure_ascii=True) + "\n")
    sys.stdout.flush()


def run(payload, emit=None):
    """Run a payload in-process. Used by the CLI and by tests."""
    if emit is None:
        emit = emit_json
    prober = DomainProber(payload, emit)
    try:
        return prober.run()
    except Exception as exc:
        emit(
            {
                "event": "fatal",
                "error": _short(str(exc)),
                "traceback": traceback.format_exc(limit=8),
            }
        )
        return 1
    finally:
        try:
            prober.close()
        except Exception:
            pass


def tcp_test(host, port, timeout=8):
    """Connect to host:port and read the greeting. Used to verify port 25."""
    started = time.time()
    sock = socket.create_connection((host, int(port)), timeout=timeout)
    try:
        sock.settimeout(timeout)
        banner = sock.recv(512).decode("utf-8", "replace").strip()
    finally:
        sock.close()
    return {
        "event": "tcp_test",
        "ok": True,
        "host": host,
        "port": int(port),
        "banner": _short(banner),
        "elapsed": round(time.time() - started, 2),
    }


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)

    if argv and argv[0] == "--selftest":
        emit_json(
            {
                "event": "selftest",
                "ok": True,
                "python": sys.version.split()[0],
                "executable": sys.executable,
            }
        )
        return 0

    if argv and argv[0] == "--tcp-test":
        parser = argparse.ArgumentParser(prog="smtp_worker.py --tcp-test")
        parser.add_argument("host")
        parser.add_argument("port", nargs="?", type=int, default=25)
        parser.add_argument("--timeout", type=float, default=8)
        args = parser.parse_args(argv[1:])
        try:
            emit_json(tcp_test(args.host, args.port, args.timeout))
            return 0
        except Exception as exc:
            emit_json(
                {
                    "event": "tcp_test",
                    "ok": False,
                    "host": args.host,
                    "port": args.port,
                    "error": _short(str(exc)),
                }
            )
            return 1

    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except Exception as exc:
        emit_json({"event": "fatal", "error": "invalid payload JSON: %s" % exc})
        return 2

    return run(payload, emit_json)


if __name__ == "__main__":
    sys.exit(main())
