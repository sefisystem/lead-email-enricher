"""Domain extraction from company emails and websites."""

from __future__ import annotations

import re
from typing import Optional, Tuple
from urllib.parse import urlsplit

# Webmail / free providers. These are valid domains but usually mean the lead
# list has no real company domain. They are still probed (unless the user
# filters them), but they are flagged in the output.
FREE_EMAIL_PROVIDERS = {
    # Global webmail
    "gmail.com",
    "googlemail.com",
    "outlook.com",
    "outlook.co.uk",
    "outlook.ca",
    "hotmail.com",
    "hotmail.co.uk",
    "hotmail.ca",
    "live.com",
    "live.co.uk",
    "live.ca",
    "msn.com",
    "msn.ca",
    "yahoo.com",
    "yahoo.co.uk",
    "yahoo.ca",
    "ymail.com",
    "rocketmail.com",
    "aol.com",
    "icloud.com",
    "me.com",
    "mac.com",
    "protonmail.com",
    "proton.me",
    "pm.me",
    "zoho.com",
    "zohomail.com",
    "yandex.com",
    "yandex.ru",
    "gmx.com",
    "gmx.net",
    "mail.com",
    "mail.ru",
    "inbox.com",
    "fastmail.com",
    "hushmail.com",
    "tutanota.com",
    "tuta.com",
    "hey.com",
    # US ISP / consumer mailboxes
    "sbcglobal.net",
    "att.net",
    "bellsouth.net",
    "comcast.net",
    "cox.net",
    "verizon.net",
    "charter.net",
    "earthlink.net",
    "juno.com",
    "netzero.net",
    "twc.com",
    "rr.com",
    "optonline.net",
    "frontier.com",
    "windstream.net",
    "centurylink.net",
    # Canadian ISP / consumer mailboxes
    "bellnet.ca",
    "bell.net",
    "sympatico.ca",
    "shaw.ca",
    "telus.net",
    "rogers.com",
    "videotron.ca",
    "cogeco.ca",
    "eastlink.ca",
    "sasktel.net",
    "mts.net",
    "persona.ca",
    "primus.ca",
    "distributel.net",
    "jet2.net",
}

# Accept-all free providers: their SMTP servers often accept unknown
# recipients, so RCPT TO cannot prove a mailbox exists. Supplied addresses on
# these domains are skipped without any probe.
SKIP_FREE_PROVIDERS = {
    "yahoo.com",
    "yahoo.co.uk",
    "yahoo.ca",
    "ymail.com",
    "rocketmail.com",
    "aol.com",
    "outlook.com",
    "outlook.co.uk",
    "outlook.ca",
    "mail.com",
}

SOCIAL_DOMAINS = {
    "facebook.com",
    "fb.com",
    "linkedin.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "tiktok.com",
    "pinterest.com",
    "threads.net",
    "snapchat.com",
    "reddit.com",
    "medium.com",
}

# Big mailbox providers often rate-limit or block SMTP probes from a new VPS.
# Results from these domains are still recorded, but flagged.
BIG_PROVIDERS = FREE_EMAIL_PROVIDERS | {
    "gmail.com",
    "outlook.com",
    "yahoo.com",
    "aol.com",
    "icloud.com",
    "protonmail.com",
}

_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


def normalize_domain(value: str) -> Optional[str]:
    """Lowercase, IDNA-encode, validate, and strip www/trailing dots."""
    if not value:
        return None
    domain = value.strip().strip(".").lower()
    if domain.startswith("www."):
        domain = domain[4:]
    if not domain or len(domain) > 253:
        return None

    try:
        domain = domain.encode("idna").decode("ascii")
    except (UnicodeError, UnicodeDecodeError):
        return None

    labels = domain.split(".")
    if len(labels) < 2:
        return None
    for label in labels:
        if not label or len(label) > 63:
            return None
        if not _LABEL_RE.match(label):
            return None
    # Reject bare IPv4 addresses (e.g. 192.168.1.1).
    if all(label.isdigit() for label in labels):
        return None
    # A numeric TLD is not a valid public domain.
    if labels[-1].isdigit():
        return None
    return domain


def domain_from_email(value: str) -> Optional[str]:
    """Extract the domain from an email address, ignoring the local part."""
    if not value:
        return None
    email = value.strip()
    if email.lower().startswith("mailto:"):
        email = email[7:]
    email = email.strip().strip("<>").strip()
    if email.count("@") != 1:
        return None
    local, domain = email.rsplit("@", 1)
    if not local.strip():
        return None
    return normalize_domain(domain)


def split_email(value: str) -> Optional[Tuple[str, str]]:
    """Return (local_part, domain) for a valid-looking email, else None."""
    domain = domain_from_email(value)
    if not domain:
        return None
    email = (value or "").strip()
    if email.lower().startswith("mailto:"):
        email = email[7:]
    email = email.strip().strip("<>").strip()
    local = email.rsplit("@", 1)[0].strip()
    if not local:
        return None
    return local, domain


def is_free_provider(domain: str) -> bool:
    return (domain or "").strip().lower() in FREE_EMAIL_PROVIDERS


def is_skipped_free_provider(domain: str) -> bool:
    normalized = (domain or "").strip().lower().strip(".")
    if not normalized:
        return False
    if normalized in SKIP_FREE_PROVIDERS:
        return True
    # Match regional Yahoo / Outlook / AOL domains (yahoo.co.uk, outlook.fr,
    # aol.ca, ...) without listing every country code.
    first_label = normalized.split(".", 1)[0]
    return first_label in {"yahoo", "outlook", "aol"}


def domain_from_website(value: str) -> Optional[str]:
    """Extract a company domain from a URL or bare hostname."""
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None

    if raw.lower().startswith("mailto:"):
        return domain_from_email(raw)
    if "@" in raw and "://" not in raw:
        return domain_from_email(raw)

    if not _SCHEME_RE.match(raw):
        raw = "http://" + raw

    try:
        parts = urlsplit(raw)
    except ValueError:
        return None

    host = parts.hostname
    if not host:
        return None
    return normalize_domain(host)


def domain_type(domain: str) -> str:
    if domain in SOCIAL_DOMAINS:
        return "social"
    if domain in FREE_EMAIL_PROVIDERS:
        return "webmail"
    return "company"


def is_big_provider(domain: str) -> bool:
    return domain in BIG_PROVIDERS


def resolve_lead_domain(company_email: str, website: str):
    """Return (domain, source, note).

    Priority:
      1. Domain of the company email (local part such as info@ stripped).
      2. Domain of the company website.
    """
    email_domain = domain_from_email(company_email)
    if email_domain:
        return email_domain, "company_email", ""

    note = ""
    if (company_email or "").strip():
        note = "company email had no usable domain; used website"

    website_domain = domain_from_website(website)
    if website_domain:
        return website_domain, "website", note

    return "", "", "no usable domain in company email or website"
