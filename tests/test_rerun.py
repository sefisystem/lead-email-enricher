import csv
import json

from src.config import Config
from src.mx import MXResult
from src.pipeline import run_pipeline
from src.rerun import (
    build_manifest_rerun,
    build_rerun_leads,
    write_rerun_report,
)


def write_rerun_inputs(tmp_path):
    leads_path = tmp_path / "leads.csv"
    with leads_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["lead_id", "owner_name", "company_email"])
        writer.writerows(
            [
                ["row_a", "John Doe", "info@a.com"],
                ["row_b", "Jane Roe", "jane@b.com"],
                ["row_c", "Sam Lee", "sam@c.com"],
                ["row_d", "Bob Smith", "bob@yahoo.com"],
                ["row_e", "Pat Park", "pat@park.com"],
            ]
        )

    prior_state = {
        "version": 1,
        "results": {
            "row_a": {
                "status": "not_found",
                "attempts": [
                    {"pattern": "first", "email": "JOHN@A.COM"},
                    {"pattern": "flastname", "email": "jdoe@a.com"},
                ],
            },
            "row_b": {
                "status": "not_found",
                "attempts": [{"pattern": "provided", "email": "jane@b.com"}],
            },
            "row_c": {"status": "valid", "valid_email": "sam@c.com", "attempts": []},
            "row_d": {"status": "not_found", "attempts": []},
        },
    }
    state_path = tmp_path / "prior_state.json"
    state_path.write_text(json.dumps(prior_state), encoding="utf-8")
    return leads_path, state_path


def test_build_rerun_leads_selects_only_untried_candidates(tmp_path):
    leads_path, state_path = write_rerun_inputs(tmp_path)

    selected, report = build_rerun_leads(str(leads_path), str(state_path))

    # Only the lead with untried candidates is selected.
    assert [lead.lead_id for lead in selected] == ["row_a"]
    lead = selected[0]
    emails = [candidate["email"] for candidate in lead.candidates]
    assert "john@a.com" not in emails  # attempted (case-insensitive match)
    assert "jdoe@a.com" not in emails  # attempted
    assert emails[0] == "john.doe@a.com"
    assert len(emails) == 6
    assert "rerun" in lead.notes.lower()

    # Every prior not_found lead is accounted for in the report.
    by_id = {row["lead_id"]: row for row in report}
    assert set(by_id) == {"row_a", "row_b", "row_d"}
    assert by_id["row_a"]["selected"] == "yes"
    assert by_id["row_a"]["prior_attempts"] == 2
    assert by_id["row_a"]["new_candidates"] == 6
    assert by_id["row_b"]["selected"] == "no"
    assert by_id["row_b"]["new_candidates"] == 0
    assert "already tried" in by_id["row_b"]["note"]
    assert by_id["row_d"]["selected"] == "no"
    assert "skipped" in by_id["row_d"]["note"]


def test_write_rerun_report_roundtrip(tmp_path):
    leads_path, state_path = write_rerun_inputs(tmp_path)
    _selected, report = build_rerun_leads(str(leads_path), str(state_path))
    out = tmp_path / "report.csv"
    count = write_rerun_report(out, report)
    assert count == 3
    with out.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 3
    assert rows[0]["lead_id"] == "row_a"
    assert rows[0]["selected"] == "yes"
    assert "john.doe@a.com" in rows[0]["new_candidate_emails"]


def test_manifest_rerun_filters_against_all_sources_and_combines_output(tmp_path):
    input_a = tmp_path / "a.csv"
    input_b = tmp_path / "b.csv"
    for path, lead_id in ((input_a, "row_a"), (input_b, "row_b")):
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["lead_id", "owner_name", "company_email"])
            writer.writerow([lead_id, "John Doe", "info@a.com"])

    state_a = tmp_path / "a_state.json"
    state_b = tmp_path / "b_state.json"
    state_a.write_text(
        json.dumps(
            {
                "results": {
                    "row_a": {
                        "status": "not_found",
                        "attempts": [
                            {"pattern": "first", "email": "john@a.com"},
                            {"pattern": "flastname", "email": "jdoe@a.com"},
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    # Source B's lead has no attempts of its own, but its would-be jdoe@a.com
    # candidate was already rejected by source A and must be skipped too.
    state_b.write_text(
        json.dumps(
            {
                "results": {
                    "row_b": {"status": "not_found", "attempts": []},
                    "row_other": {"status": "valid", "attempts": []},
                }
            }
        ),
        encoding="utf-8",
    )
    # An in-flight rerun's state may be supplied as an attempts-only ledger:
    # it filters candidates but does not add extra rows to the report.
    progress_state = tmp_path / "progress_state.json"
    progress_state.write_text(
        json.dumps(
            {
                "results": {
                    "some_other_key": {
                        "status": "not_found",
                        "attempts": [{"pattern": "lastname", "email": "doe@a.com"}],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    combined_input = tmp_path / "combined" / "notfound-input.csv"
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "status": "not_found",
                "combined_input": "combined/notfound-input.csv",
                "attempted_states": ["progress_state.json"],
                "sources": [
                    {"label": "list_a", "input": "a.csv", "state": "a_state.json"},
                    {"label": "list_b", "input": "b.csv", "state": "b_state.json"},
                ],
            }
        ),
        encoding="utf-8",
    )

    result = build_manifest_rerun(str(manifest))

    assert [lead.key for lead in result.selected] == [
        "list_a::row_a",
        "list_b::row_b",
    ]
    assert [lead.source_list for lead in result.selected] == ["list_a", "list_b"]
    assert [lead.original_lead_id for lead in result.selected] == ["row_a", "row_b"]
    for lead in result.selected:
        emails = [candidate["email"] for candidate in lead.candidates]
        assert "john@a.com" not in emails
        assert "jdoe@a.com" not in emails
        assert "doe@a.com" not in emails  # only in attempted_states ledger
        assert "johndoe@a.com" in emails
    assert result.attempted_states == [str(progress_state)]

    assert len(result.report) == 2
    assert {row["source_list"] for row in result.report} == {"list_a", "list_b"}
    assert {row["lead_id"] for row in result.report} == {"row_a", "row_b"}
    assert all(row["selected"] == "yes" for row in result.report)
    # The combined input is written with the unique prefixed IDs.
    with result.combined_input_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["lead_id"] for row in rows] == ["list_a::row_a", "list_b::row_b"]
    assert [row["original_lead_id"] for row in rows] == ["row_a", "row_b"]
    assert [row["source_list"] for row in rows] == ["list_a", "list_b"]


class RerunFakeMXResolver:
    def __init__(self, timeout=5, max_hosts=2):
        pass

    def resolve(self, domain):
        return MXResult(domain=domain, hosts=["mx.%s" % domain], source="mx")


class RerunFakeTransport:
    def __init__(self):
        self.payloads = []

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
        self.payloads.append(payload)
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
        events.append({"event": "done", "catch_all": False, "errors": []})
        return events

    def close(self):
        pass


def test_rerun_pipeline_probes_only_untried_candidates(tmp_path, monkeypatch):
    leads_path, state_path = write_rerun_inputs(tmp_path)
    selected, _report = build_rerun_leads(str(leads_path), str(state_path))

    transport = RerunFakeTransport()
    monkeypatch.setattr("src.pipeline.MXResolver", RerunFakeMXResolver)
    monkeypatch.setattr("src.pipeline.build_transport", lambda config: transport)

    config = Config(
        transport="local",
        helo_hostname="verifier.example.com",
        mail_from="probe@example.com",
        out_dir=str(tmp_path / "rerun_out"),
        ip_block_file=str(tmp_path / "ip-blocked-domains.json"),
        concurrency=1,
        delay_seconds=0,
        resume=None,
    )
    summary = run_pipeline(
        config,
        str(leads_path),
        leads=selected,
        summary_extra={"rerun_leads_selected": len(selected)},
    )

    assert summary["total"] == 1
    assert summary["valid"] == 1
    assert summary["rerun_leads_selected"] == 1
    sent = [
        candidate["email"]
        for lead in transport.payloads[0]["leads"]
        for candidate in lead["candidates"]
    ]
    assert "john@a.com" not in sent
    assert "jdoe@a.com" not in sent
    assert sent[0] == "john.doe@a.com"

    state = json.loads(
        (tmp_path / "rerun_out" / "leads_state.json").read_text(encoding="utf-8")
    )
    assert list(state["results"]) == ["row_a"]
    summary_json = json.loads(
        open(summary["outputs"]["summary"], encoding="utf-8").read()
    )
    assert summary_json["rerun_leads_selected"] == 1
