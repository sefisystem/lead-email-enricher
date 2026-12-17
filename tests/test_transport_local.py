from src.config import Config
from src.transport import LocalTransport


def make_payload(port, candidates):
    return {
        "domain": "example.com",
        "mx_hosts": ["127.0.0.1"],
        "port": port,
        "timeout": 3,
        "helo": "verifier.example.com",
        "mail_from": "probe@example.com",
        "delay_seconds": 0,
        "max_rcpt_per_session": 20,
        "max_seconds": 60,
        "control_localpart": "xcontrolprobe",
        "probe_catchall": False,
        "leads": [
            {
                "id": "lead-1",
                "candidates": [
                    {"order": 1, "key": "first", "email": candidates[0]},
                    {"order": 3, "key": "flastname", "email": candidates[1]},
                ],
            }
        ],
    }


def test_local_transport_runs_worker_subprocess():
    from tests.fake_smtp import FakeSMTPServer

    server = FakeSMTPServer(valid_addresses=["jdoe@example.com"])
    transport = LocalTransport(Config(transport="local"))
    try:
        transport.prepare()
        events = transport.run_domain(
            make_payload(server.port, ["john@example.com", "jdoe@example.com"])
        )
        lead = next(event for event in events if event["event"] == "lead")
        assert lead["status"] == "valid"
        assert lead["email"] == "jdoe@example.com"
        assert server.data_received is False
    finally:
        transport.close()
        server.stop()
