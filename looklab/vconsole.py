"""Minimal client for Valve's remote console (launch option -vconsole, TCP 29000).

Every message is: 4-byte type, u16 version (0xD4), u32 total length, u16 handle, payload.
All numbers are big-endian. A command is type CMND with a NUL-terminated string.
"""
import re
import socket
import struct
import threading
import time

PORT = 29000
VERSION = 0xD4
HEADER = struct.Struct(">4sHIH")
MAX_MESSAGE = 16 * 1024 * 1024
_TEXT = re.compile(rb"[\t\n\r\x20-\x7e\x80-\xff]+")


def encode(kind, payload):
    return HEADER.pack(kind, VERSION, HEADER.size + len(payload), 0) + payload


def printed_text(payload):
    """The log text of a PRNT payload. It is the longest readable run after the channel id."""
    runs = _TEXT.findall(payload[4:])
    return max(runs, key=len, default=b"").decode("utf-8", "replace")


class Cancelled(Exception):
    pass


class VConsole:
    def __init__(self, host="127.0.0.1", port=None, log=None, cancel=None):
        self._sock = socket.create_connection((host, port or PORT), timeout=5)
        self._sock.settimeout(None)
        self._log = log
        self.cancel = cancel or threading.Event()
        self._lines = []
        self._cond = threading.Condition()
        self.closed = False
        self.last_print = time.monotonic()
        threading.Thread(target=self._read, daemon=True).start()

    def _exactly(self, n):
        buf = bytearray()
        while len(buf) < n:
            part = self._sock.recv(n - len(buf))
            if not part:
                raise ConnectionError("console closed")
            buf += part
        return bytes(buf)

    def _read(self):
        try:
            while True:
                kind, _version, length, _handle = HEADER.unpack(self._exactly(HEADER.size))
                if not HEADER.size <= length <= MAX_MESSAGE:
                    raise ConnectionError(f"bad message length {length} for {kind!r}")
                payload = self._exactly(length - HEADER.size)
                if kind == b"PRNT":
                    self._add(printed_text(payload))
        except OSError as e:  # ConnectionError is one too
            self._add(f"[looklab] console connection ended: {e}")
        finally:
            with self._cond:
                self.closed = True
                self._cond.notify_all()

    def _add(self, text):
        with self._cond:
            self._lines.append(text)
            self.last_print = time.monotonic()
            self._cond.notify_all()
        if self._log and not self._log.closed:
            self._log.write(text if text.endswith("\n") else text + "\n")
            self._log.flush()

    def check(self):
        if self.cancel.is_set():
            raise Cancelled
        if self.closed:
            raise ConnectionError("Deadlock closed by itself.")

    def sleep(self, seconds):
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self.check()
            time.sleep(min(left, 0.2))

    def mark(self):
        with self._cond:
            return len(self._lines)

    def since(self, mark):
        with self._cond:
            return "".join(t if t.endswith("\n") else t + "\n" for t in self._lines[mark:])

    def send(self, command):
        if "\0" in command or "\n" in command:
            raise ValueError("one command at a time")
        if self._log:
            self._log.write(f"> {command}\n")
        try:
            self._sock.sendall(encode(b"CMND", command.encode() + b"\0"))
        except OSError:
            raise ConnectionError("Deadlock closed by itself.") from None

    def ask(self, command, settle=0.6, timeout=10):
        """Send a command and return what is printed until the console is quiet for `settle` seconds."""
        mark = self.mark()
        self.send(command)
        end = time.monotonic() + timeout
        self.sleep(settle)
        while time.monotonic() < end and time.monotonic() - self.last_print < settle:
            self.sleep(0.05)
        return self.since(mark)

    def wait_for(self, pattern, mark=0, timeout=60):
        """The first match of `pattern` printed after `mark`, or None."""
        rx = re.compile(pattern)
        end = time.monotonic() + timeout
        while True:
            m = rx.search(self.since(mark))
            if m:
                return m
            self.check()
            with self._cond:
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(min(left, 0.5))

    def wait_quiet(self, seconds=6, timeout=120):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.check()
            if time.monotonic() - self.last_print >= seconds:
                return True
            time.sleep(0.1)
        return False

    def close(self):
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()
