"""Transports that execute the SMTP worker on the VPS (or locally)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
import threading
from pathlib import Path
from typing import Dict, List, Optional

from .config import Config

WORKER_PATH = Path(__file__).with_name("smtp_worker.py")


class TransportError(RuntimeError):
    pass


def _parse_events(lines: List[str], stderr_text: str) -> List[Dict]:
    events = []
    bad_lines = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            bad_lines.append(line)
            continue
        if isinstance(obj, dict):
            events.append(obj)
    if not events:
        detail = stderr_text.strip() or "\n".join(bad_lines[:5])
        raise TransportError("worker produced no JSON events. %s" % detail)
    return events


def _to_text(value) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value or ""


class BaseTransport:
    name = "base"

    def prepare(self) -> None:
        raise NotImplementedError

    def run_domain(self, payload: Dict) -> List[Dict]:
        raise NotImplementedError

    def check(self) -> Dict:
        raise NotImplementedError

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Local transport
# ---------------------------------------------------------------------------
class LocalTransport(BaseTransport):
    """Run the worker on this machine (useful on the VPS itself, and for tests)."""

    name = "local"

    def __init__(self, config: Config):
        self.config = config
        self.python = sys.executable
        self.python_version = ""
        self.worker_path = str(WORKER_PATH)

    def prepare(self) -> None:
        if not WORKER_PATH.exists():
            raise TransportError("worker not found: %s" % WORKER_PATH)
        result = subprocess.run(
            [self.python, str(WORKER_PATH), "--selftest"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode != 0:
            raise TransportError(
                "local worker self-test failed: %s" % (result.stderr or result.stdout)
            )
        data = json.loads(result.stdout.strip().splitlines()[-1])
        self.python_version = data.get("python", "")

    def run_domain(self, payload: Dict) -> List[Dict]:
        timeout = float(payload.get("max_seconds", 900)) + 120
        process = subprocess.Popen(
            [self.python, "-u", self.worker_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        stderr_chunks: List[str] = []

        def drain() -> None:
            try:
                stderr_chunks.append(process.stderr.read())
            except Exception:
                pass

        thread = threading.Thread(target=drain, daemon=True)
        thread.start()

        assert process.stdin is not None
        process.stdin.write(json.dumps(payload))
        process.stdin.flush()
        process.stdin.close()

        lines: List[str] = []
        assert process.stdout is not None
        for line in process.stdout:
            lines.append(line)

        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise TransportError("local worker timed out after %.0fs" % timeout)

        thread.join(timeout=5)
        stderr_text = "".join(stderr_chunks)
        events = _parse_events(lines, stderr_text)
        return events

    def check(self) -> Dict:
        self.prepare()
        port25 = self._tcp_test()
        return {
            "ok": bool(port25.get("ok")),
            "transport": "local",
            "python": self.python,
            "python_version": self.python_version,
            "port25": port25,
        }

    def _tcp_test(self) -> Dict:
        try:
            result = subprocess.run(
                [
                    self.python,
                    str(WORKER_PATH),
                    "--tcp-test",
                    self.config.port25_check_host,
                    str(self.config.port25_check_port),
                    "--timeout",
                    str(self.config.smtp_timeout),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            return json.loads(result.stdout.strip().splitlines()[-1])
        except Exception as exc:  # noqa: BLE001
            return {"event": "tcp_test", "ok": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# SSH transport
# ---------------------------------------------------------------------------
class SSHTransport(BaseTransport):
    name = "ssh"

    def __init__(self, config: Config):
        self.config = config
        self.client = None
        self.python = config.remote_python or "python3"
        self.python_version = ""
        self.remote_worker = ""
        self.host_key_fingerprint = ""
        self._prepared = False
        self._lock = threading.RLock()
        self._generation = 0
        self._paramiko = None

    # -- connection --------------------------------------------------------
    def _import_paramiko(self):
        if self._paramiko is None:
            try:
                import paramiko  # noqa: PLC0415
            except ImportError as exc:
                raise TransportError(
                    "paramiko is required for SSH transport. Run: pip install paramiko"
                ) from exc
            self._paramiko = paramiko
        return self._paramiko

    def _connect(self) -> None:
        paramiko = self._import_paramiko()
        client = paramiko.SSHClient()
        client.load_system_host_keys()
        if self.config.ssh_strict_host_key:
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
        else:
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        kwargs = {
            "hostname": self.config.ssh_host,
            "port": self.config.ssh_port,
            "username": self.config.ssh_user,
            "timeout": self.config.ssh_timeout,
            "banner_timeout": self.config.ssh_timeout,
            "auth_timeout": self.config.ssh_timeout,
            "allow_agent": True,
            "look_for_keys": True,
        }
        if self.config.ssh_key:
            kwargs["key_filename"] = os.path.expanduser(self.config.ssh_key)
            if self.config.ssh_key_passphrase:
                kwargs["passphrase"] = self.config.ssh_key_passphrase
        if self.config.ssh_password:
            kwargs["password"] = self.config.ssh_password

        client.connect(**kwargs)
        transport = client.get_transport()
        if transport is None:
            raise TransportError("SSH transport could not be established")
        transport.set_keepalive(30)

        key = transport.get_remote_server_key()
        self.host_key_fingerprint = hashlib.sha256(key.asbytes()).hexdigest()
        self.client = client

    def _run_simple(self, command: str, timeout: float = 30) -> tuple:
        if self.client is None:
            raise TransportError("SSH client is not connected")
        stdin, stdout, stderr = self.client.exec_command(command, timeout=timeout)
        out = _to_text(stdout.read())
        err = _to_text(stderr.read())
        status = stdout.channel.recv_exit_status()
        return status, out, err

    def _detect_python(self) -> None:
        candidates = []
        for candidate in (self.config.remote_python, "python3", "python"):
            if candidate and candidate not in candidates:
                candidates.append(candidate)

        errors = []
        for candidate in candidates:
            try:
                status, out, err = self._run_simple(
                    "%s --version" % shlex.quote(candidate), timeout=15
                )
            except Exception as exc:  # noqa: BLE001
                errors.append("%s: %s" % (candidate, exc))
                continue
            version_text = (out + err).strip()
            if status == 0 and "Python 3" in version_text:
                self.python = candidate
                self.python_version = version_text
                return
            errors.append("%s: %s" % (candidate, version_text or "no version output"))

        raise TransportError(
            "No Python 3 interpreter found on the VPS. Install python3 or set "
            "VPS_REMOTE_PYTHON. Tried: %s" % "; ".join(errors)
        )

    # -- worker upload -----------------------------------------------------
    def _remote_worker_path(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()[:12]
        return "/tmp/lead_email_enricher_worker_%s.py" % digest

    def _upload_worker(self) -> None:
        data = WORKER_PATH.read_bytes()
        remote = self._remote_worker_path(data)
        self.remote_worker = remote

        # Always upload: the file is small, and this guarantees the VPS runs
        # the exact worker version shipped with this tool.
        sftp = self.client.open_sftp()
        try:
            sftp.putfo(io.BytesIO(data), remote)
            try:
                sftp.chmod(remote, 0o700)
            except Exception:
                # Some SFTP servers disallow chmod; the file contains no secrets.
                pass
        finally:
            sftp.close()

    def _verify_worker(self) -> None:
        if not self.remote_worker:
            raise TransportError("remote worker has not been uploaded")
        status, out, err = self._run_simple(
            "%s -u %s --selftest"
            % (shlex.quote(self.python), shlex.quote(self.remote_worker)),
            timeout=20,
        )
        if status != 0:
            raise TransportError(
                "remote worker self-test failed: %s" % (err.strip() or out.strip())
            )
        try:
            payload = json.loads(out.strip().splitlines()[-1])
        except Exception as exc:  # noqa: BLE001
            raise TransportError("could not parse remote worker self-test: %s" % exc)
        if not payload.get("ok"):
            raise TransportError("remote worker self-test returned not ok")

    # -- public API --------------------------------------------------------
    def prepare(self) -> None:
        with self._lock:
            if self._prepared:
                return
            self._connect()
            self._detect_python()
            self._upload_worker()
            self._verify_worker()
            self._prepared = True

    def _ensure_prepared(self) -> None:
        if not self._prepared:
            self.prepare()

    def _run_domain_once(self, payload: Dict) -> List[Dict]:
        command = "%s -u %s" % (
            shlex.quote(self.python),
            shlex.quote(self.remote_worker),
        )
        stdin, stdout, stderr = self.client.exec_command(command)
        try:
            stdin.write(json.dumps(payload).encode("utf-8"))
            stdin.flush()
            stdin.channel.shutdown_write()
        except Exception as exc:  # noqa: BLE001
            raise TransportError("could not send payload to remote worker: %s" % exc)

        stderr_chunks: List[str] = []

        def drain() -> None:
            try:
                stderr_chunks.append(_to_text(stderr.read()))
            except Exception:
                pass

        thread = threading.Thread(target=drain, daemon=True)
        thread.start()

        lines: List[str] = []
        while True:
            raw_line = stdout.readline()
            if not raw_line:
                break
            lines.append(_to_text(raw_line))
        stdout.channel.recv_exit_status()
        thread.join(timeout=5)
        stderr_text = "".join(stderr_chunks)

        events = _parse_events(lines, stderr_text)
        return events

    def run_domain(self, payload: Dict) -> List[Dict]:
        self._ensure_prepared()
        paramiko = self._import_paramiko()
        last_error: Optional[Exception] = None

        for attempt in (1, 2):
            generation = self._generation
            try:
                return self._run_domain_once(payload)
            except (paramiko.SSHException, EOFError, OSError, AttributeError, TransportError) as exc:
                last_error = exc
                if attempt == 2:
                    break
                self._reconnect(generation)

        raise TransportError("SSH worker failed: %s" % last_error)

    def _reconnect(self, failed_generation: int) -> None:
        with self._lock:
            if self._generation != failed_generation:
                return  # another thread already reconnected
            try:
                if self.client is not None:
                    self.client.close()
            except Exception:
                pass
            self.client = None
            self._prepared = False
            self._connect()
            self._detect_python()
            self._upload_worker()
            self._verify_worker()
            self._prepared = True
            self._generation += 1

    def _tcp_test(self) -> Dict:
        command = "%s -u %s --tcp-test %s %d --timeout %s" % (
            shlex.quote(self.python),
            shlex.quote(self.remote_worker),
            shlex.quote(self.config.port25_check_host),
            self.config.port25_check_port,
            self.config.smtp_timeout,
        )
        status, out, err = self._run_simple(command, timeout=30)
        try:
            return json.loads(out.strip().splitlines()[-1])
        except Exception:  # noqa: BLE001
            return {
                "event": "tcp_test",
                "ok": False,
                "error": (err or out).strip() or "no output from tcp test",
            }

    def check(self) -> Dict:
        self.prepare()
        port25 = self._tcp_test()
        return {
            "ok": bool(port25.get("ok")),
            "transport": "ssh",
            "ssh_host": self.config.ssh_host,
            "ssh_user": self.config.ssh_user,
            "python": self.python,
            "python_version": self.python_version,
            "host_key_sha256": self.host_key_fingerprint,
            "port25": port25,
        }

    def close(self) -> None:
        with self._lock:
            if self.client is not None:
                try:
                    self.client.close()
                except Exception:
                    pass
            self.client = None
            self._prepared = False


def build_transport(config: Config) -> BaseTransport:
    if config.transport == "local":
        return LocalTransport(config)
    return SSHTransport(config)
