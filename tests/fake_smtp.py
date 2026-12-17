import socket
import threading
import time


class FakeSMTPServer:
    """Tiny SMTP server for testing RCPT-TO probing.

    It implements just enough of SMTP to exercise the worker, and records every
    command so tests can assert that DATA is never sent.
    """

    def __init__(
        self,
        valid_addresses=None,
        catch_all=False,
        temp_addresses=None,
        policy_addresses=None,
        reject_mail_from=False,
        greeting="220 fake ESMTP ready",
    ):
        self.valid_addresses = set(valid_addresses or [])
        self.catch_all = catch_all
        self.temp_addresses = set(temp_addresses or [])
        self.policy_addresses = set(policy_addresses or [])
        self.reject_mail_from = reject_mail_from
        self.greeting = greeting

        self.commands = []
        self.rcpt_addresses = []
        self.data_received = False
        self._lock = threading.Lock()
        self._stop = threading.Event()

        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(5)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]

        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------
    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self._handle(conn)
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

    def _handle(self, conn):
        conn.settimeout(5)
        conn.sendall((self.greeting + "\r\n").encode())
        reader = conn.makefile("rb")
        try:
            while True:
                raw = reader.readline()
                if not raw:
                    return
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                with self._lock:
                    self.commands.append(line)
                upper = line.upper()

                if upper.startswith("EHLO"):
                    conn.sendall(b"250-fake greets you\r\n250-8BITMIME\r\n250 HELP\r\n")
                elif upper.startswith("HELO"):
                    conn.sendall(b"250 fake\r\n")
                elif upper.startswith("MAIL FROM"):
                    if self.reject_mail_from:
                        conn.sendall(b"550 5.7.1 sender rejected by policy\r\n")
                    else:
                        conn.sendall(b"250 2.1.0 Ok\r\n")
                elif upper.startswith("RCPT TO"):
                    address = line.split(":", 1)[1].strip().strip("<>").strip()
                    with self._lock:
                        self.rcpt_addresses.append(address)
                    conn.sendall(self._rcpt_reply(address))
                elif upper.startswith("RSET"):
                    conn.sendall(b"250 2.0.0 Reset\r\n")
                elif upper.startswith("DATA"):
                    self.data_received = True
                    conn.sendall(b"500 5.5.1 DATA not allowed in this test\r\n")
                elif upper.startswith("QUIT"):
                    conn.sendall(b"221 2.0.0 Bye\r\n")
                    return
                else:
                    conn.sendall(b"250 2.0.0 Ok\r\n")
        finally:
            try:
                reader.close()
            except Exception:
                pass

    def _rcpt_reply(self, address):
        local = address.split("@", 1)[0].lower()
        if self.catch_all:
            return b"250 2.1.5 Ok\r\n"
        if address.lower() in {a.lower() for a in self.valid_addresses}:
            return b"250 2.1.5 Ok\r\n"
        if address.lower() in {a.lower() for a in self.temp_addresses}:
            return b"450 4.2.0 greylisted, try later\r\n"
        if address.lower() in {a.lower() for a in self.policy_addresses}:
            return b"550 5.7.1 blocked by policy\r\n"
        # A control probe is any localpart that starts with "x".
        if local.startswith("x"):
            return b"550 5.1.1 user unknown\r\n"
        return b"550 5.1.1 user unknown\r\n"

    # ------------------------------------------------------------------
    def stop(self):
        self._stop.set()
        try:
            self._sock.close()
        except Exception:
            pass
        self._thread.join(timeout=5)


def wait_for(predicate, timeout=5.0, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False
