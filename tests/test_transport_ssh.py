import json

from src.config import Config
from src.transport import SSHTransport


class FakeChannel:
    def shutdown_write(self):
        pass

    def recv_exit_status(self):
        return 0


class FakeStdin:
    def __init__(self):
        self.data = b""
        self.channel = FakeChannel()

    def write(self, data):
        self.data += data

    def flush(self):
        pass


class FakeStream:
    def __init__(self, lines):
        self.lines = list(lines)
        self.channel = FakeChannel()

    def readline(self):
        return self.lines.pop(0) if self.lines else b""

    def read(self):
        return b"".join(self.lines)


class FakeClient:
    def __init__(self, events):
        self.events = events
        self.stdin = None

    def exec_command(self, command, timeout=None):
        self.stdin = FakeStdin()
        payload = "\n".join(json.dumps(event) for event in self.events) + "\n"
        lines = [line + b"\n" for line in payload.encode("utf-8").splitlines()]
        return self.stdin, FakeStream(lines), FakeStream([])


def test_ssh_domain_run_handles_binary_streams_and_eof():
    events = [
        {"event": "control", "accepted": False, "check": "rejected"},
        {
            "event": "lead",
            "id": "lead-1",
            "status": "valid",
            "email": "john@example.com",
            "pattern": "first",
            "order": 1,
            "suggested_email": "john@example.com",
            "attempts": [],
        },
        {"event": "done", "catch_all": False, "errors": []},
    ]
    transport = SSHTransport(Config(transport="ssh", ssh_host="vps", ssh_user="root"))
    transport.client = FakeClient(events)
    transport.remote_worker = "/tmp/worker.py"
    transport.python = "python3"
    transport._prepared = True

    result = transport._run_domain_once({"domain": "example.com"})

    assert [event["event"] for event in result] == ["control", "lead", "done"]
    # Payload must be written as UTF-8 bytes to paramiko's binary stdin.
    assert transport.client.stdin.data.startswith(b"{")
    json.loads(transport.client.stdin.data.decode("utf-8"))
