import csv
import json

import pytest

from src.config import Config
from src.models import (
    IPBlockStore,
    ip_block_evidence,
    is_ip_block_message,
)
from src.mx import MXResult
from src.pipeline import run_pipeline


class AnyMXResolver:
    def __init__(self, timeout=5, max_hosts=2):
        pass

    def resolve(self, domain):
        return MXResult(domain=domain, hosts=["mx." + domain], source="mx")


class ScriptedTransport:
    """Return scripted per-domain outcomes as worker-style lead events."""

    def __init__(self, outcomes):
        self.outcomes = outcomes
        self.calls = []

    def prepare(self):
        pass

    def check(self):
        return {
            "ok": True,
            "transport": "local",
            "python": "fake-python",
            "port25": {"ok": True, "host": "fake", "port": 25, "banner": "220 fake"},
        }

    def run_domain(self, payload):
        domain = payload["domain"]
        self.calls.append(domain)
        outcome = self.outcomes[domain]
        events = [
            {
                "event": "control",
                "accepted": False,
                "check": "rejected",
                "code": 550,
                "class": "rejected",
                "message": "user unknown",
            }
        ]
        for lead in payload["leads"]:
            event = {
                "event": "lead",
                "id": lead["id"],
                "status": outcome["status"],
                "email": "",
                "pattern": "",
                "order": 0,
                "suggested_email": lead["candidates"][0]["email"],
                "attempts": outcome.get("attempts", []),
                "error": outcome.get("error", ""),
            }
            if outcome["status"] == "valid":
                event["email"] = lead["candidates"][0]["email"]
                event["pattern"] = lead["candidates"][0]["key"]
                event["order"] = lead["candidates"][0]["order"]
            events.append(event)
        events.append({"event": "done", "catch_all": False, "errors": []})
        return events

    def close(self):
        pass


def write_leads(path, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["owner_name", "website"])
        writer.writerows(rows)


def make_config(tmp_path, **overrides):
    values = dict(
        transport="local",
        helo_hostname="verifier.example.com",
        mail_from="probe@example.com",
        out_dir=str(tmp_path / "out"),
        ip_block_file=str(tmp_path / "ip-blocked-domains.json"),
        concurrency=1,
        delay_seconds=0,
        resume=None,
    )
    values.update(overrides)
    return Config(**values)


@pytest.mark.parametrize(
    "message",
    [
        "parked: Proofpoint gateway mx1-us1.ppe-hosted.com (IP reputation block)",
        "554 5.5.4 Your IP address 113.30.149.119 has a bad reputation",
        "550 5.7.1 Connection refused - [1.2.3.4] blocked by Vade Threat List",
        "MAIL FROM rejected: 550 5.7.1 Blacklisted (abc)",
        "Mail from <1.2.3.4> was refused due to the sender IP found in ERS-DUL",
        "521 Service not available - no PTR record for 1.2.3.4",
    ],
)
def test_ip_block_patterns_match_observed_blocks(message):
    assert is_ip_block_message(message) is True


@pytest.mark.parametrize(
    "message",
    [
        "MX connection failed: example.com: timed out",
        "MX connection failed: example.com: [Errno 101] Network is unreachable",
        "MX connection failed: example.com: [Errno -2] Name or service not known",
        "catch-all check inconclusive (554, blocked): 554 5.7.1 Relay access denied",
        "550 5.7.64 TenantAttribution; Relay Access Denied",
        "550 5.7.1 blocked by policy",
        "550 5.4.1 Recipient address rejected: Access denied",
    ],
)
def test_ip_block_patterns_ignore_non_ip_failures(message):
    assert is_ip_block_message(message) is False


def test_ip_block_evidence_checks_error_and_attempts():
    assert ip_block_evidence("") == ""
    assert ip_block_evidence("timed out") == ""
    attempts = [
        {"message": "550 5.1.1 user unknown"},
        {"message": "550 5.7.1 Blacklisted"},
    ]
    assert "Blacklisted" in ip_block_evidence("", attempts)


def test_store_persists_and_dedupes(tmp_path):
    path = tmp_path / "ip.json"
    store = IPBlockStore(str(path))
    assert store.add("blocked.com", reason="test", mx_host="mx", evidence="ev") is True
    assert store.add("blocked.com", reason="again") is False
    loaded = IPBlockStore(str(path))
    assert loaded.contains("blocked.com")
    assert loaded.get("blocked.com")["block_count"] == 2
    assert len(loaded) == 1


def test_ip_blocked_result_is_persisted_and_skipped_on_retry(tmp_path, monkeypatch):
    leads_path = tmp_path / "leads.csv"
    write_leads(
        leads_path,
        [
            ["Ip Blocked", "https://blocked.com"],
            ["Net Fail", "https://timeout.com"],
        ],
    )
    blocked_msg = (
        "MX connection failed: mx.blocked.com: unexpected greeting 550: "
        "550 5.7.1 Connection refused - [1.2.3.4] blocked by Vade Threat List"
    )
    outcomes = {
        "blocked.com": {
            "status": "blocked",
            "error": blocked_msg,
            "attempts": [],
        },
        "timeout.com": {
            "status": "blocked",
            "error": "MX connection failed: timeout.com: timed out",
            "attempts": [],
        },
    }
    transport1 = ScriptedTransport(outcomes)
    monkeypatch.setattr("src.pipeline.MXResolver", AnyMXResolver)
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport1)
    summary = run_pipeline(make_config(tmp_path), str(leads_path))
    rows = {
        row["owner_name"]: row
        for row in csv.DictReader(
            open(summary["outputs"]["all"], encoding="utf-8-sig", newline="")
        )
    }
    assert rows["Ip Blocked"]["status"] == "ip_blocked"
    assert rows["Net Fail"]["status"] == "blocked"
    store = IPBlockStore(str(tmp_path / "ip-blocked-domains.json"))
    assert store.contains("blocked.com")
    assert not store.contains("timeout.com")

    # Resume with --retry-failed: only timeout.com should be probed again.
    transport2 = ScriptedTransport(
        {
            "timeout.com": {
                "status": "blocked",
                "error": "MX connection failed: timeout.com: timed out",
                "attempts": [],
            }
        }
    )
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport2)
    config2 = make_config(
        tmp_path, resume=True, retry_failed=True
    )
    summary2 = run_pipeline(config2, str(leads_path))
    assert transport2.calls == ["timeout.com"]
    rows2 = {
        row["owner_name"]: row
        for row in csv.DictReader(
            open(summary2["outputs"]["all"], encoding="utf-8-sig", newline="")
        )
    }
    assert rows2["Ip Blocked"]["status"] == "ip_blocked"

    # A fresh run with the same block list file skips blocked.com too.
    transport3 = ScriptedTransport(
        {
            "timeout.com": {
                "status": "blocked",
                "error": "MX connection failed: timeout.com: timed out",
                "attempts": [],
            }
        }
    )
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport3)
    config3 = make_config(
        tmp_path,
        out_dir=str(tmp_path / "out2"),
        resume=False,
    )
    run_pipeline(config3, str(leads_path))
    assert "blocked.com" not in transport3.calls
    assert transport3.calls == ["timeout.com"]


def test_old_blocked_ip_rows_migrated_on_resume(tmp_path, monkeypatch):
    leads_path = tmp_path / "leads.csv"
    write_leads(leads_path, [["Ip Blocked", "https://blocked.com"]])

    outcomes = {
        "blocked.com": {
            "status": "blocked",
            "error": "MX connection failed: blocked.com: timed out",
            "attempts": [],
        }
    }
    transport = ScriptedTransport(outcomes)
    monkeypatch.setattr("src.pipeline.MXResolver", AnyMXResolver)
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport)
    run_pipeline(make_config(tmp_path), str(leads_path))

    # Simulate an older state file where the IP block was stored as "blocked".
    state_path = tmp_path / "out" / "leads_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    key = next(iter(state["results"]))
    state["results"][key]["error"] = (
        "MAIL FROM rejected: 550 5.7.1 Blacklisted (35caf306)"
    )
    state_path.write_text(json.dumps(state), encoding="utf-8")
    block_file = tmp_path / "ip-blocked-domains.json"
    if block_file.exists():
        block_file.unlink()

    def forbidden(config):
        raise AssertionError("IP-blocked domain must not be probed again")

    monkeypatch.setattr("src.pipeline.build_transport", forbidden)
    summary = run_pipeline(
        make_config(tmp_path, resume=True, retry_failed=True), str(leads_path)
    )
    assert summary["counts"].get("ip_blocked") == 1
    assert summary["counts"].get("blocked", 0) == 0
    migrated = json.loads(state_path.read_text(encoding="utf-8"))
    assert migrated["results"][key]["status"] == "ip_blocked"
    assert IPBlockStore(
        str(tmp_path / "ip-blocked-domains.json")
    ).contains("blocked.com")
