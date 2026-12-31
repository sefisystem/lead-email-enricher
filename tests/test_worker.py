import pytest

from tests.fake_smtp import FakeSMTPServer
from src import smtp_worker


DOMAIN = "example.com"


def make_payload(candidates, catch_all=False, **overrides):
    payload = {
        "domain": DOMAIN,
        "mx_hosts": ["127.0.0.1"],
        "port": 0,
        "timeout": 3,
        "helo": "verifier.example.com",
        "mail_from": "probe@example.com",
        "delay_seconds": 0,
        "max_rcpt_per_session": 20,
        "max_seconds": 60,
        "greylist_retry_seconds": 0,
        "probe_catchall": catch_all,
        "leads": [
            {
                "id": "lead-1",
                "candidates": [
                    {"order": index + 1, "key": "pattern%d" % (index + 1), "email": email}
                    for index, email in enumerate(candidates)
                ],
            }
        ],
    }
    payload.update(overrides)
    return payload


def run_worker(server, payload):
    payload["port"] = server.port
    events = []
    code = smtp_worker.run(payload, events.append)
    return code, events


def lead_event(events):
    return next(event for event in events if event["event"] == "lead")


def control_event(events):
    return next(event for event in events if event["event"] == "control")


def test_catch_all_when_first_three_candidates_all_accepted():
    server = FakeSMTPServer(catch_all=True)
    try:
        candidates = [
            "john@example.com",
            "johndoe@example.com",
            "jdoe@example.com",
        ]
        code, events = run_worker(server, make_payload(candidates))
        assert code == 0
        control = control_event(events)
        assert control["accepted"] is True
        assert control["check"] == "accepted"
        assert [item["email"] for item in control["probes"]] == candidates
        assert lead_event(events)["status"] == "catch_all"
        assert lead_event(events)["suggested_email"] == "john@example.com"
        # The three candidate guesses are the catch-all check; no random probe.
        assert server.rcpt_addresses == candidates
        assert server.data_received is False
    finally:
        server.stop()


def test_finds_first_valid_candidate_and_stops():
    server = FakeSMTPServer(valid_addresses=["jdoe@example.com"])
    try:
        candidates = [
            "john@example.com",
            "johndoe@example.com",
            "jdoe@example.com",
            "djohn@example.com",
            "john.doe@example.com",
            "doejohn@example.com",
            "doe.john@example.com",
        ]
        code, events = run_worker(server, make_payload(candidates))
        assert code == 0
        event = lead_event(events)
        assert event["status"] == "valid"
        assert event["email"] == "jdoe@example.com"
        assert event["pattern"] == "pattern3"
        # First candidate rejection proves not catch-all; candidates 1-3 are
        # each probed exactly once (probe cache avoids duplicates).
        control = control_event(events)
        assert control["accepted"] is False
        assert control["check"] == "rejected"
        assert [item["email"] for item in control["probes"]] == ["john@example.com"]
        assert server.rcpt_addresses == [
            "john@example.com",
            "johndoe@example.com",
            "jdoe@example.com",
        ]
        assert server.data_received is False
    finally:
        server.stop()


def test_accepted_then_rejected_candidate_is_valid_not_catch_all():
    server = FakeSMTPServer(valid_addresses=["john@example.com"])
    try:
        candidates = [
            "john@example.com",
            "johndoe@example.com",
            "jdoe@example.com",
        ]
        code, events = run_worker(server, make_payload(candidates))
        assert code == 0
        control = control_event(events)
        assert control["accepted"] is False
        assert control["check"] == "rejected"
        assert [item["email"] for item in control["probes"]] == [
            "john@example.com",
            "johndoe@example.com",
        ]
        event = lead_event(events)
        assert event["status"] == "valid"
        assert event["email"] == "john@example.com"
        assert server.rcpt_addresses == [
            "john@example.com",
            "johndoe@example.com",
        ]
    finally:
        server.stop()


def test_two_accepted_out_of_three_is_valid_not_catch_all():
    server = FakeSMTPServer(
        valid_addresses=["john@example.com", "johndoe@example.com"]
    )
    try:
        candidates = [
            "john@example.com",
            "johndoe@example.com",
            "jdoe@example.com",
        ]
        code, events = run_worker(server, make_payload(candidates))
        assert code == 0
        control = control_event(events)
        assert control["accepted"] is False
        assert control["check"] == "rejected"
        event = lead_event(events)
        assert event["status"] == "valid"
        assert event["email"] == "john@example.com"
        assert server.rcpt_addresses == [
            "john@example.com",
            "johndoe@example.com",
            "jdoe@example.com",
        ]
    finally:
        server.stop()


def test_none_of_first_three_accepted_continues_with_remaining_four():
    server = FakeSMTPServer(valid_addresses=["djohn@example.com"])
    try:
        candidates = [
            "john@example.com",
            "johndoe@example.com",
            "jdoe@example.com",
            "djohn@example.com",
            "john.doe@example.com",
            "doejohn@example.com",
            "doe.john@example.com",
        ]
        code, events = run_worker(server, make_payload(candidates))
        assert code == 0
        event = lead_event(events)
        assert event["status"] == "valid"
        assert event["email"] == "djohn@example.com"
        assert event["pattern"] == "pattern4"
        assert event["order"] == 4
        assert server.rcpt_addresses == candidates[:4]
    finally:
        server.stop()


def test_fewer_than_three_candidates_skips_catchall_check():
    server = FakeSMTPServer(valid_addresses=["john@example.com"])
    try:
        code, events = run_worker(server, make_payload(["john@example.com"]))
        assert code == 0
        control = control_event(events)
        assert control["check"] == "not_applicable"
        assert control["accepted"] is None
        event = lead_event(events)
        assert event["status"] == "valid"
        assert event["email"] == "john@example.com"
        assert server.rcpt_addresses == ["john@example.com"]
    finally:
        server.stop()


def test_not_found_when_all_rejected():
    server = FakeSMTPServer()
    try:
        candidates = ["john@example.com", "jdoe@example.com"]
        code, events = run_worker(server, make_payload(candidates))
        assert code == 0
        event = lead_event(events)
        assert event["status"] == "not_found"
        assert len(event["attempts"]) == 2
        assert all(attempt["code"] == 550 for attempt in event["attempts"])
        assert server.data_received is False
    finally:
        server.stop()


def test_greylist_marks_temp_fail():
    server = FakeSMTPServer(temp_addresses=["john@example.com"])
    try:
        code, events = run_worker(server, make_payload(["john@example.com"]))
        assert code == 0
        event = lead_event(events)
        assert event["status"] == "temp_fail"
        assert event["attempts"][0]["class"] == "temp"
    finally:
        server.stop()


def test_mixed_rejected_and_temp_is_temp_fail_not_not_found():
    server = FakeSMTPServer(temp_addresses=["jdoe@example.com"])
    try:
        code, events = run_worker(
            server, make_payload(["john@example.com", "jdoe@example.com"])
        )
        assert code == 0
        event = lead_event(events)
        assert event["status"] == "temp_fail"
        assert [attempt["class"] for attempt in event["attempts"]] == [
            "rejected",
            "temp",
        ]
    finally:
        server.stop()


def test_mixed_rejected_and_blocked_is_blocked_not_not_found():
    server = FakeSMTPServer(policy_addresses=["jdoe@example.com"])
    try:
        code, events = run_worker(
            server, make_payload(["john@example.com", "jdoe@example.com"])
        )
        assert code == 0
        event = lead_event(events)
        assert event["status"] == "blocked"
        assert [attempt["class"] for attempt in event["attempts"]] == [
            "rejected",
            "blocked",
        ]
    finally:
        server.stop()


def test_policy_block_is_not_mistaken_for_missing_mailbox():
    server = FakeSMTPServer(policy_addresses=["john@example.com"])
    try:
        code, events = run_worker(server, make_payload(["john@example.com"]))
        assert code == 0
        event = lead_event(events)
        assert event["status"] == "blocked"
        assert event["attempts"][0]["class"] == "blocked"
    finally:
        server.stop()


def test_temp_catchall_probe_marks_leads_temp_fail_without_further_probes():
    server = FakeSMTPServer(temp_addresses=["john@example.com"])
    try:
        candidates = [
            "john@example.com",
            "johndoe@example.com",
            "jdoe@example.com",
        ]
        code, events = run_worker(server, make_payload(candidates))
        assert code == 0
        event = lead_event(events)
        assert event["status"] == "temp_fail"
        assert "catch-all check inconclusive" in event["error"]
        assert event["suggested_email"] == "john@example.com"
        # Only the first check candidate was probed.
        assert server.rcpt_addresses == ["john@example.com"]
    finally:
        server.stop()


def test_blocked_catchall_probe_marks_leads_blocked_without_further_probes():
    server = FakeSMTPServer(policy_addresses=["john@example.com"])
    try:
        candidates = [
            "john@example.com",
            "johndoe@example.com",
            "jdoe@example.com",
        ]
        code, events = run_worker(server, make_payload(candidates))
        assert code == 0
        event = lead_event(events)
        assert event["status"] == "blocked"
        assert "catch-all check inconclusive" in event["error"]
        assert server.rcpt_addresses == ["john@example.com"]
    finally:
        server.stop()


def test_mixed_accepted_and_blocked_catchall_probe_is_inconclusive():
    server = FakeSMTPServer(
        valid_addresses=["john@example.com"],
        policy_addresses=["johndoe@example.com"],
    )
    try:
        candidates = [
            "john@example.com",
            "johndoe@example.com",
            "jdoe@example.com",
        ]
        code, events = run_worker(server, make_payload(candidates))
        assert code == 0
        control = control_event(events)
        assert control["accepted"] is None
        assert control["check"] == "inconclusive"
        event = lead_event(events)
        assert event["status"] == "blocked"
        assert server.rcpt_addresses == ["john@example.com", "johndoe@example.com"]
    finally:
        server.stop()


def test_greeting_block_surfaces_server_reason():
    server = FakeSMTPServer(
        greeting="521 mx.example Service not available - no PTR record for 203.0.113.10"
    )
    try:
        code, events = run_worker(server, make_payload(["john@example.com"]))
        assert code == 0
        event = lead_event(events)
        assert event["status"] == "blocked"
        assert "521" in event["error"]
        assert "no PTR record" in event["error"]
        assert server.rcpt_addresses == []
    finally:
        server.stop()


def test_mail_from_rejection_blocks_whole_domain_without_rcpt():
    server = FakeSMTPServer(reject_mail_from=True)
    try:
        code, events = run_worker(server, make_payload(["john@example.com"]))
        assert code == 0
        event = lead_event(events)
        assert event["status"] == "blocked"
        assert "MAIL FROM rejected" in event["error"]
        assert server.rcpt_addresses == []
    finally:
        server.stop()


def test_multiline_ehlo_is_parsed():
    server = FakeSMTPServer(valid_addresses=["john@example.com"])
    try:
        code, events = run_worker(server, make_payload(["john@example.com"]))
        assert code == 0
        connect = next(event for event in events if event["event"] == "connect")
        assert connect["ehlo_code"] == 250
        assert lead_event(events)["status"] == "valid"
    finally:
        server.stop()


def test_pace_handshake_spaces_attempts(monkeypatch):
    prober = smtp_worker.DomainProber(
        make_payload(["john@example.com"]), lambda event: None
    )
    clock = {"now": 1000.0}
    sleeps = []

    class FakeTimeModule:
        @staticmethod
        def time():
            return clock["now"]

        @staticmethod
        def sleep(seconds):
            sleeps.append(round(seconds, 3))
            clock["now"] += seconds

    monkeypatch.setattr(smtp_worker, "time", FakeTimeModule())
    prober.delay_seconds = 5.0

    prober.pace_handshake()
    assert sleeps == []  # the first attempt of a domain starts immediately

    clock["now"] += 1.0
    prober.pace_handshake()
    assert sleeps == [4.0]  # tops the gap up to a full 5 seconds

    prober.pace_handshake()
    assert sleeps == [4.0, 5.0]


def test_default_pace_is_six_seconds():
    prober = smtp_worker.DomainProber(
        {"domain": "example.com", "leads": []}, lambda event: None
    )
    assert prober.delay_seconds == 6.0
    assert prober.delay_jitter_seconds == 0.0


def test_pace_handshake_adds_jitter(monkeypatch):
    prober = smtp_worker.DomainProber(
        make_payload(["john@example.com"]), lambda event: None
    )
    clock = {"now": 1000.0}
    sleeps = []

    class FakeTimeModule:
        @staticmethod
        def time():
            return clock["now"]

        @staticmethod
        def sleep(seconds):
            sleeps.append(round(seconds, 3))
            clock["now"] += seconds

    monkeypatch.setattr(smtp_worker, "time", FakeTimeModule())
    draws = iter([1.5, 0.0, 2.0])
    monkeypatch.setattr(smtp_worker.random, "uniform", lambda a, b: next(draws))
    prober.delay_seconds = 8.0
    prober.delay_jitter_seconds = 2.0

    prober.pace_handshake()  # first handshake starts immediately
    assert sleeps == []

    prober.pace_handshake()  # 8 + 1.5 = 9.5s gap
    assert sleeps == [9.5]

    prober.pace_handshake()  # 8 + 0.0 = 8.0s gap
    assert sleeps == [9.5, 8.0]

    clock["now"] += 3.0
    prober.pace_handshake()  # 8 + 2.0 - 3.0 = 7.0s remaining
    assert sleeps == [9.5, 8.0, 7.0]


def test_every_handshake_attempt_is_paced(monkeypatch):
    server = FakeSMTPServer(valid_addresses=["jdoe@example.com"])
    paced = []

    def counting_pace(self):
        paced.append(1)

    monkeypatch.setattr(smtp_worker.DomainProber, "pace_handshake", counting_pace)
    try:
        candidates = [
            "john@example.com",
            "johndoe@example.com",
            "jdoe@example.com",
            "djohn@example.com",
        ]
        code, events = run_worker(server, make_payload(candidates))
        assert code == 0
        assert lead_event(events)["status"] == "valid"
    finally:
        server.stop()
    # Initial connect, catch-all check probe on candidate 1 (rejected), then
    # candidate 2 (rejected) and candidate 3 (valid); candidate 1 is cached.
    assert len(paced) == 4


@pytest.mark.parametrize(
    "code,text,expected",
    [
        (250, "2.1.5 Ok", "accepted"),
        (251, "2.1.5 Forward", "accepted"),
        (550, "5.1.1 user unknown", "rejected"),
        (
            550,
            "5.4.1 Recipient address rejected: Access denied. For more information "
            "see https://aka.ms/EXOSmtpErrors [YT2PEPF000001C8.CANPRD01.PROD.OUTLOOK.COM]",
            "rejected",
        ),
        (550, "5.7.1 Access denied", "blocked"),
        (554, "5.7.1 sorry, no such address!", "rejected"),
        (554, "5.7.1 blocked by policy", "blocked"),
        (550, "5.7.1 blocked by policy", "blocked"),
        (450, "4.2.0 greylisted", "temp"),
        (421, "4.4.1 closing", "temp"),
        (554, "5.7.1 rejected as spam", "blocked"),
        (599, "weird", "rejected"),
    ],
)
def test_classify_reply(code, text, expected):
    assert smtp_worker.classify_reply(code, text) == expected
