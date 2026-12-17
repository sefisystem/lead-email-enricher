from src.domains import (
    domain_from_email,
    domain_from_website,
    domain_type,
    normalize_domain,
    resolve_lead_domain,
    split_email,
)


def test_domain_from_company_email_strips_local_part():
    assert domain_from_email("info@flye.ai") == "flye.ai"
    assert domain_from_email("Info@Flye.AI") == "flye.ai"
    assert domain_from_email("mailto:info@flye.ai") == "flye.ai"


def test_domain_from_email_rejects_invalid_values():
    assert domain_from_email("") is None
    assert domain_from_email("not-an-email") is None
    assert domain_from_email("a@b") is None
    assert domain_from_email("a@@example.com") is None
    assert domain_from_email("a@192.168.1.1") is None


def test_website_domain_variants():
    cases = {
        "flye.ai": "flye.ai",
        "www.flye.ai": "flye.ai",
        "https://flye.ai": "flye.ai",
        "https://www.flye.ai/about?x=1": "flye.ai",
        "http://blog.flye.ai:8080/path": "blog.flye.ai",
        "flye.ai/path": "flye.ai",
        "  https://WWW.FLYE.AI.  ": "flye.ai",
    }
    for value, expected in cases.items():
        assert domain_from_website(value) == expected, value


def test_website_domain_rejects_junk():
    assert domain_from_website("") is None
    assert domain_from_website("not a url") is None
    assert domain_from_website("https://") is None


def test_domain_normalization_and_validation():
    assert normalize_domain("WWW.Example.COM.") == "example.com"
    assert normalize_domain("example") is None
    assert normalize_domain("-bad.com") is None
    assert normalize_domain("bad-.com") is None
    assert normalize_domain("a..b.com") is None
    assert normalize_domain("127.0.0.1") is None


def test_company_email_domain_wins_over_website():
    domain, source, note = resolve_lead_domain("info@flye.ai", "https://other.com")
    assert (domain, source) == ("flye.ai", "company_email")
    assert note == ""


def test_website_is_fallback():
    domain, source, _ = resolve_lead_domain("", "https://www.acme.co.uk/about")
    assert (domain, source) == ("acme.co.uk", "website")


def test_invalid_company_email_falls_back_to_website():
    domain, source, note = resolve_lead_domain("broken-email", "https://acme.com")
    assert (domain, source) == ("acme.com", "website")
    assert "website" in note


def test_no_domain():
    domain, source, note = resolve_lead_domain("", "")
    assert domain == ""
    assert source == ""
    assert note


def test_domain_type_flags_webmail_and_social():
    assert domain_type("gmail.com") == "webmail"
    assert domain_type("linkedin.com") == "social"
    assert domain_type("flye.ai") == "company"


def test_canadian_isp_domains_are_free_providers():
    for domain in ("shaw.ca", "telus.net", "bellnet.ca", "sympatico.ca", "rogers.com", "yahoo.ca", "hotmail.ca"):
        assert domain_type(domain) == "webmail", domain


def test_split_email():
    assert split_email("Info@Flye.AI") == ("Info", "flye.ai")
    assert split_email("mailto:info@flye.ai") == ("info", "flye.ai")
    assert split_email("broken") is None
    assert split_email("a@b") is None
