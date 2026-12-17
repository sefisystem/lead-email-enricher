import csv

from src.config import Config
from src.mx import MXResult
from src.pipeline import run_pipeline
from tests.fake_smtp import FakeSMTPServer


class LoopbackMXResolver:
    def __init__(self, timeout=5, max_hosts=2):
        pass

    def resolve(self, domain):
        return MXResult(domain=domain, hosts=["127.0.0.1"], source="mx")


def test_full_pipeline_with_local_transport_and_fake_smtp(tmp_path, monkeypatch):
    server = FakeSMTPServer(valid_addresses=["jmorad@flye.ai"])
    leads_path = tmp_path / "leads.csv"
    with leads_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["owner_name", "company_email", "company_website"])
        writer.writerow(["John Morad", "info@flye.ai", "https://flye.ai"])

    monkeypatch.setattr("src.pipeline.MXResolver", LoopbackMXResolver)

    config = Config(
        transport="local",
        helo_hostname="verifier.example.com",
        mail_from="probe@example.com",
        smtp_port=server.port,
        smtp_timeout=3,
        port25_check_host="127.0.0.1",
        port25_check_port=server.port,
        concurrency=1,
        delay_seconds=0,
        out_dir=str(tmp_path / "out"),
        resume=False,
    )

    try:
        summary = run_pipeline(config, str(leads_path))
    finally:
        server.stop()

    assert summary["total"] == 1
    assert summary["valid"] == 1

    with open(summary["outputs"]["verified"], encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    row = rows[0]
    assert row["valid_email"] == "jmorad@flye.ai"
    assert row["pattern"] == "flastname"
    assert row["pattern_order"] == "3"
    assert row["domain_source"] == "company_email"
    assert row["is_catch_all"] == "False"
    assert row["catch_all_check"] == "rejected"

    # Pattern 1, 2 and 3 were probed; DATA was never sent.
    assert server.data_received is False
    assert server.rcpt_addresses[0].startswith("x")
    assert server.rcpt_addresses[1:] == [
        "john@flye.ai",
        "johnmorad@flye.ai",
        "jmorad@flye.ai",
    ]


def test_full_pipeline_verifies_supplied_addresses_and_guesses_only_when_discarded(
    tmp_path, monkeypatch
):
    server = FakeSMTPServer(
        valid_addresses=[
            "elysiancleanltd@gmail.com",
            "maurice.jones@kerridge.ca",
            "janeroe@kerridge.ca",
        ]
    )
    leads_path = tmp_path / "leads.csv"
    with leads_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["owner_name", "company_email", "website"])
        writer.writerow(["Candice Crantz", "elysiancleanltd@gmail.com", "https://elysiancleaning.ca"])
        writer.writerow(["Maurice Jones", "maurice.jones@kerridge.ca", "https://kirei.ca"])
        writer.writerow(["Jane Roe", "info@kerridge.ca", "https://kerridge.ca"])

    monkeypatch.setattr("src.pipeline.MXResolver", LoopbackMXResolver)
    config = Config(
        transport="local",
        helo_hostname="verifier.example.com",
        mail_from="probe@example.com",
        smtp_port=server.port,
        smtp_timeout=3,
        port25_check_host="127.0.0.1",
        port25_check_port=server.port,
        concurrency=1,
        delay_seconds=0,
        out_dir=str(tmp_path / "out"),
        resume=False,
    )

    try:
        summary = run_pipeline(config, str(leads_path))
    finally:
        server.stop()

    assert summary["total"] == 3
    assert summary["valid"] == 3
    with open(summary["outputs"]["all"], encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))

    by_name = {row["owner_name"]: row for row in rows}
    assert by_name["Candice Crantz"]["email_handling"] == "provided_free_provider"
    assert by_name["Candice Crantz"]["valid_email"] == "elysiancleanltd@gmail.com"
    assert by_name["Candice Crantz"]["pattern"] == "provided"
    assert by_name["Candice Crantz"]["candidates_generated"] == "elysiancleanltd@gmail.com"

    assert by_name["Maurice Jones"]["email_handling"] == "provided_owner_address"
    assert by_name["Maurice Jones"]["valid_email"] == "maurice.jones@kerridge.ca"
    assert by_name["Maurice Jones"]["pattern"] == "provided"

    assert by_name["Jane Roe"]["email_handling"] == "provided_discarded"
    assert "info@kerridge.ca" not in by_name["Jane Roe"]["candidates_generated"]
    assert by_name["Jane Roe"]["valid_email"] == "janeroe@kerridge.ca"
    assert by_name["Jane Roe"]["pattern"] == "firstname"
    assert by_name["Jane Roe"]["pattern_order"] == "2"

    # Control probes start with a random local part; supplied addresses are
    # probed exactly once and the discarded role address is never sent.
    probed = server.rcpt_addresses
    assert probed.count("elysiancleanltd@gmail.com") == 1
    assert probed.count("maurice.jones@kerridge.ca") == 1
    assert "info@kerridge.ca" not in probed
    assert probed.index("maurice.jones@kerridge.ca") < probed.index("jane@kerridge.ca")
    assert probed.index("jane@kerridge.ca") < probed.index("janeroe@kerridge.ca")
    assert server.data_received is False
