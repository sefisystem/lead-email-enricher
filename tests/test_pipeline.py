import csv
import json

import pytest

from src.config import Config
from src.mx import MXResult
from src.pipeline import run_pipeline


class FakeMXResolver:
    def __init__(self, timeout=5, max_hosts=2):
        self.timeout = timeout
        self.max_hosts = max_hosts

    def resolve(self, domain):
        if domain == "a.com":
            return MXResult(domain=domain, hosts=["mx.a.com"], source="mx")
        if domain == "b.com":
            return MXResult(domain=domain, hosts=["mx.b.com"], source="mx")
        if domain == "null.com":
            return MXResult(
                domain=domain,
                hosts=[],
                source="null",
                error="domain publishes a null MX",
            )
        return MXResult(domain=domain, hosts=[], source="none", error="no MX")


class FakeTransport:
    def __init__(self):
        self.prepared = False
        self.closed = False
        self.calls = []

    def prepare(self):
        self.prepared = True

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
        events = []
        if domain == "b.com":
            events.append(
                {
                    "event": "control",
                    "accepted": True,
                    "check": "accepted",
                    "code": 250,
                    "class": "accepted",
                    "message": "ok",
                }
            )
            for lead in payload["leads"]:
                events.append(
                    {
                        "event": "lead",
                        "id": lead["id"],
                        "status": "catch_all",
                        "email": "",
                        "pattern": "",
                        "order": 0,
                        "suggested_email": lead["candidates"][0]["email"],
                        "attempts": [],
                    }
                )
        else:
            events.append(
                {
                    "event": "control",
                    "accepted": False,
                    "check": "rejected",
                    "code": 550,
                    "class": "rejected",
                    "message": "user unknown",
                }
            )
            for index, lead in enumerate(payload["leads"]):
                if index == 0:
                    candidate = lead["candidates"][0]
                    events.append(
                        {
                            "event": "lead",
                            "id": lead["id"],
                            "status": "valid",
                            "email": candidate["email"],
                            "pattern": candidate["key"],
                            "order": candidate["order"],
                            "suggested_email": candidate["email"],
                            "attempts": [
                                {
                                    "order": candidate["order"],
                                    "pattern": candidate["key"],
                                    "email": candidate["email"],
                                    "code": 250,
                                    "class": "accepted",
                                    "message": "ok",
                                }
                            ],
                        }
                    )
                else:
                    events.append(
                        {
                            "event": "lead",
                            "id": lead["id"],
                            "status": "not_found",
                            "email": "",
                            "pattern": "",
                            "order": 0,
                            "suggested_email": lead["candidates"][0]["email"],
                            "attempts": [
                                {
                                    "order": 1,
                                    "pattern": "first",
                                    "email": lead["candidates"][0]["email"],
                                    "code": 550,
                                    "class": "rejected",
                                    "message": "user unknown",
                                }
                            ],
                        }
                    )
        events.append({"event": "done", "catch_all": domain == "b.com", "errors": []})
        return events

    def close(self):
        self.closed = True


def write_leads(path):
    rows = [
        ["John Doe", "https://a.com"],
        ["Jane Roe", "https://a.com"],
        ["Sam Lee", "https://b.com"],
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["owner_name", "website"])
        writer.writerows(rows)


def read_csv_rows(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def make_config(tmp_path):
    return Config(
        transport="local",
        helo_hostname="verifier.example.com",
        mail_from="probe@example.com",
        out_dir=str(tmp_path / "out"),
        ip_block_file=str(tmp_path / "ip-blocked-domains.json"),
        concurrency=2,
        delay_seconds=0,
        resume=None,
    )


def test_pipeline_outputs_valid_catchall_and_unverified(tmp_path, monkeypatch):
    leads_path = tmp_path / "leads.csv"
    write_leads(leads_path)

    transport = FakeTransport()
    monkeypatch.setattr("src.pipeline.MXResolver", FakeMXResolver)
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport)

    summary = run_pipeline(make_config(tmp_path), str(leads_path))

    assert transport.prepared is True
    assert transport.closed is True
    assert set(transport.calls) == {"a.com", "b.com"}
    assert summary["total"] == 3
    assert summary["valid"] == 1
    assert summary["catch_all_leads"] == 1

    all_rows = read_csv_rows(summary["outputs"]["all"])
    by_name = {row["owner_name"]: row for row in all_rows}
    assert by_name["John Doe"]["status"] == "valid"
    assert by_name["John Doe"]["valid_email"] == "john@a.com"
    assert by_name["Jane Roe"]["status"] == "not_found"
    assert by_name["Sam Lee"]["status"] == "catch_all"
    assert by_name["Sam Lee"]["is_catch_all"] == "True"
    assert by_name["Sam Lee"]["suggested_email"] == "sam@b.com"

    verified = read_csv_rows(summary["outputs"]["verified"])
    assert [row["owner_name"] for row in verified] == ["John Doe"]

    catch_all = read_csv_rows(summary["outputs"]["catch_all"])
    assert [row["owner_name"] for row in catch_all] == ["Sam Lee"]

    unverified = read_csv_rows(summary["outputs"]["unverified"])
    assert [row["owner_name"] for row in unverified] == ["Jane Roe"]

    state = json.loads((tmp_path / "out" / "leads_state.json").read_text(encoding="utf-8"))
    assert len(state["results"]) == 3


def test_proofpoint_domains_are_parked_without_probing(tmp_path, monkeypatch):
    leads_path = tmp_path / "leads.csv"
    with leads_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["owner_name", "website"])
        writer.writerows(
            [
                ["John Doe", "https://a.com"],
                ["Pat Parked", "https://parked.com"],
            ]
        )

    class ParkResolver(FakeMXResolver):
        def resolve(self, domain):
            if domain == "parked.com":
                return MXResult(
                    domain=domain,
                    hosts=["mx1-us1.ppe-hosted.com"],
                    source="mx",
                )
            return super().resolve(domain)

    transport = FakeTransport()
    monkeypatch.setattr("src.pipeline.MXResolver", ParkResolver)
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport)

    config = make_config(tmp_path)
    config.park_proofpoint = True
    summary = run_pipeline(config, str(leads_path))

    assert transport.calls == ["a.com"]
    rows = {row["owner_name"]: row for row in read_csv_rows(summary["outputs"]["all"])}
    assert rows["Pat Parked"]["status"] == "ip_blocked"
    assert "parked" in rows["Pat Parked"]["error"].lower()
    assert rows["Pat Parked"]["mx_host"] == "mx1-us1.ppe-hosted.com"
    block_file = tmp_path / "ip-blocked-domains.json"
    assert block_file.exists()
    blocked = json.loads(block_file.read_text(encoding="utf-8"))
    assert "parked.com" in blocked["domains"]


def test_resume_skips_completed_leads(tmp_path, monkeypatch):
    leads_path = tmp_path / "leads.csv"
    write_leads(leads_path)

    transport = FakeTransport()
    monkeypatch.setattr("src.pipeline.MXResolver", FakeMXResolver)
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport)

    config = make_config(tmp_path)
    run_pipeline(config, str(leads_path))
    assert len(transport.calls) == 2

    # Second run: everything is terminal, so no transport is built at all.
    built = []

    def forbidden(config):
        built.append(True)
        return FakeTransport()

    monkeypatch.setattr("src.pipeline.build_transport", forbidden)
    summary = run_pipeline(make_config(tmp_path), str(leads_path))
    assert built == []
    assert summary["valid"] == 1


def test_retry_failed_retries_only_retryable(tmp_path, monkeypatch):
    leads_path = tmp_path / "leads.csv"
    write_leads(leads_path)

    transport = FakeTransport()
    monkeypatch.setattr("src.pipeline.MXResolver", FakeMXResolver)
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport)

    run_pipeline(make_config(tmp_path), str(leads_path))

    state_path = tmp_path / "out" / "leads_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    for key, value in state["results"].items():
        if value["valid_email"] == "" and value["status"] == "not_found":
            value["status"] = "temp_fail"
    state_path.write_text(json.dumps(state), encoding="utf-8")

    transport2 = FakeTransport()
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport2)
    config = make_config(tmp_path)
    config.resume = True
    config.retry_failed = True
    run_pipeline(config, str(leads_path))
    # Only a.com has a retryable lead (Jane Roe -> temp_fail).
    assert transport2.calls == ["a.com"]


def test_dry_run_does_not_build_transport(tmp_path, monkeypatch):
    leads_path = tmp_path / "leads.csv"
    write_leads(leads_path)

    monkeypatch.setattr("src.pipeline.MXResolver", FakeMXResolver)
    monkeypatch.setattr(
        "src.pipeline.build_transport",
        lambda config: pytest.fail("dry run must not build a transport"),
    )
    config = make_config(tmp_path)
    config.dry_run = True
    summary = run_pipeline(config, str(leads_path))
    assert summary["total"] == 3
    rows = read_csv_rows(summary["outputs"]["all"])
    assert {row["status"] for row in rows} == {"dry_run"}


def test_null_mx_is_reported(tmp_path, monkeypatch):
    leads_path = tmp_path / "leads.csv"
    with leads_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["owner_name", "website"])
        writer.writerow(["Null Person", "https://null.com"])

    monkeypatch.setattr("src.pipeline.MXResolver", FakeMXResolver)
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: FakeTransport())
    summary = run_pipeline(make_config(tmp_path), str(leads_path))
    rows = read_csv_rows(summary["outputs"]["all"])
    assert rows[0]["status"] == "null_mx"
    assert rows[0]["mx_source"] == "null"


def test_select_session_slice_is_stable_and_covers_all_domains():
    from src.pipeline import select_session_slice

    domains = ["d%d.com" % i for i in range(1, 8)]  # 7 domains
    pending = [(d, []) for d in domains]
    slices = [
        select_session_slice(domains, pending, index, 3) for index in (1, 2, 3)
    ]
    # ceil(7/3) = 3 -> 3, 3, 1
    assert [[g[0] for g in s[0]] for s in slices] == [
        ["d1.com", "d2.com", "d3.com"],
        ["d4.com", "d5.com", "d6.com"],
        ["d7.com"],
    ]
    assert [(s[1], s[2]) for s in slices] == [(1, 3), (4, 6), (7, 7)]
    # A completed domain in the middle does not shift other sessions' slices.
    pending2 = [(d, []) for d in domains if d not in ("d2.com", "d5.com")]
    slices2 = [
        select_session_slice(domains, pending2, index, 3) for index in (1, 2, 3)
    ]
    assert [[g[0] for g in s[0]] for s in slices2] == [
        ["d1.com", "d3.com"],
        ["d4.com", "d6.com"],
        ["d7.com"],
    ]


def test_session_runs_only_its_slice(tmp_path, monkeypatch):
    leads_path = tmp_path / "leads.csv"
    with leads_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["owner_name", "website"])
        writer.writerow(["John Doe", "https://a.com"])
        writer.writerow(["Sam Lee", "https://b.com"])
        writer.writerow(["Null Person", "https://null.com"])

    transport = FakeTransport()
    monkeypatch.setattr("src.pipeline.MXResolver", FakeMXResolver)
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport)

    config = make_config(tmp_path)
    config.session_index, config.session_count = 2, 3
    summary = run_pipeline(config, str(leads_path))
    # 3 domains -> slices of 1; session 2 processes only the second domain.
    assert transport.calls == ["b.com"]
    assert summary["total"] == 3

    # Session 1 resumes: processes only a.com, leaving the state accumulated.
    transport2 = FakeTransport()
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport2)
    config1 = make_config(tmp_path)
    config1.resume = True
    config1.session_index, config1.session_count = 1, 3
    run_pipeline(config1, str(leads_path))
    assert transport2.calls == ["a.com"]

    # Session 3 resumes and picks up the last domain.
    transport3 = FakeTransport()
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport3)
    config3 = make_config(tmp_path)
    config3.resume = True
    config3.session_index, config3.session_count = 3, 3
    summary3 = run_pipeline(config3, str(leads_path))
    # null.com has no MX, so it finishes before any transport call.
    assert transport3.calls == []
    assert summary3["valid"] == 1 and summary3["catch_all_leads"] == 1
    rows3 = {row["owner_name"]: row for row in read_csv_rows(summary3["outputs"]["all"])}
    assert rows3["Null Person"]["status"] == "null_mx"
    assert rows3["Null Person"]["mx_source"] == "null"
    # The other two sessions' results carried through the shared state.
    assert rows3["John Doe"]["status"] == "valid"
    assert rows3["Sam Lee"]["status"] == "catch_all"
