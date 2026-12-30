import dns.exception
import dns.resolver

from src.mx import MXResolver, is_proofpoint_mx


class FakeMX:
    def __init__(self, preference, exchange):
        self.preference = preference
        self.exchange = exchange


def test_mx_records_are_sorted_and_deduplicated(monkeypatch):
    def fake_resolve(domain, rtype, lifetime, search):
        assert rtype == "MX"
        return [
            FakeMX(20, "mx2.example.com."),
            FakeMX(10, "mx1.example.com."),
            FakeMX(30, "mx1.example.com."),
        ]

    monkeypatch.setattr("dns.resolver.resolve", fake_resolve)
    result = MXResolver(max_hosts=2).resolve("example.com")
    assert result.source == "mx"
    assert result.hosts == ["mx1.example.com", "mx2.example.com"]


def test_null_mx_is_detected(monkeypatch):
    monkeypatch.setattr(
        "dns.resolver.resolve", lambda *args, **kwargs: [FakeMX(0, ".")]
    )
    result = MXResolver().resolve("example.com")
    assert result.source == "null"
    assert result.hosts == []
    assert "null MX" in result.error


def test_a_record_fallback(monkeypatch):
    def fake_resolve(domain, rtype, lifetime, search):
        if rtype == "MX":
            raise dns.resolver.NoAnswer()
        if rtype == "A":
            return [object()]
        raise dns.resolver.NoAnswer()

    monkeypatch.setattr("dns.resolver.resolve", fake_resolve)
    result = MXResolver().resolve("example.com")
    assert result.source == "a_record"
    assert result.hosts == ["example.com"]


def test_nxdomain(monkeypatch):
    def fake_resolve(*args, **kwargs):
        raise dns.resolver.NXDOMAIN()

    monkeypatch.setattr("dns.resolver.resolve", fake_resolve)
    result = MXResolver().resolve("does-not-exist.invalid")
    assert result.source == "none"
    assert "NXDOMAIN" in result.error


def test_dns_timeout(monkeypatch):
    def fake_resolve(*args, **kwargs):
        raise dns.exception.Timeout()

    monkeypatch.setattr("dns.resolver.resolve", fake_resolve)
    result = MXResolver().resolve("example.com")
    assert result.source == "error"
    assert "timed out" in result.error.lower()


def test_proofpoint_mx_detection():
    assert is_proofpoint_mx(["mx1-us1.ppe-hosted.com"]) is True
    assert is_proofpoint_mx(["mxa-0037d001.gslb.pphosted.com"]) is True
    assert is_proofpoint_mx(["mail.example.com", "mx0a-001b2d01.pphosted.com"]) is True
    assert is_proofpoint_mx(["mx.example.com"]) is False
    assert is_proofpoint_mx(["pphosted.com.evil.example"]) is False
    assert is_proofpoint_mx([]) is False


def test_results_are_cached(monkeypatch):
    calls = []

    def fake_resolve(domain, rtype, lifetime, search):
        calls.append(rtype)
        return [FakeMX(10, "mx1.example.com.")]

    monkeypatch.setattr("dns.resolver.resolve", fake_resolve)
    resolver = MXResolver()
    first = resolver.resolve("example.com")
    second = resolver.resolve("example.com")
    assert first is second
    assert calls == ["MX"]
