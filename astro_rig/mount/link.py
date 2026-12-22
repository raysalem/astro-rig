"""Serial/TCP links to the mount and the confirmed stop. All stop safety logic lives in this file.

Promoted from the reviewed spikes/mount_probe.py at 34e6876. Different from the probe:
  - send_stops() calls on_fail() after its first failed round instead of printing, and at the first
    missing answer sends the remaining stops at once instead of after an echo wait of up to 3.5 s;
  - HandControlLink.command()'s in-step check is a method, ready();
  - SerialPort.write() waits at most WRITE_S for the bytes to leave (flush() waited forever);
  - a failing log is ignored (note());
  - new: Endpoint.label, still(), confirmed_stop(), stop_or_reconnect() (was emergency_stop()).
"""
from __future__ import annotations

import contextlib
import signal
import socket
import threading
import time
from dataclasses import dataclass
from typing import Callable

from . import protocol as aux
from .protocol import Cmd, Dev, Packet

DEFAULT_HOST = "1.2.3.4"   # SkyPortal WiFi module default (product constant)
DEFAULT_PORT = 2000
DEFAULT_BAUD = 115200      # NexStar+ hand control mini-USB, AUX passthrough (measured 2026-12-20)
HC_BAUD = 9600             # NexStar protocol, same port (measured 2026-12-21)
HC_REPLY_S = 3.5           # the hand control may take this long to answer (NexStar protocol document)
HC_QUIET_S = 0.03          # a good reply is followed by silence (30 byte times at 9600 baud)
ACK_S = 1.0                # normal answers take milliseconds; later than this = stop the mount
WRITE_S = 1.0              # a command (8 bytes) leaves the port in under 10 ms
STOP_ROUNDS = 3
NEW_LINK_TRIES = 2         # connections tried when the stop is not confirmed on the current one
STILL_GAP_S = 0.2          # after a stop: two readings this far apart ...
STILL_DEG = 0.002          # ... may differ by this much
STILL_LIMIT_S = 2.0        # time allowed to slow down
VERSION_DEVICES = (Dev.MB, Dev.HC, Dev.HCP, Dev.AZM, Dev.ALT, Dev.WIFI, Dev.GPS, Dev.BAT)


class MountError(RuntimeError):
    """The mount refused, failed or did not answer; the text is meant for the user."""


def note(log, text: str) -> None:
    """Write to the byte log. A full disk or closed file must never get in the way of a stop."""
    with contextlib.suppress(Exception):
        log.write(text + "\n")
        log.flush()


# ---- transports: write(bytes), read(timeout) -> bytes (b"" = nothing yet), close() ----

class TcpPort:
    def __init__(self, host: str, port: int, timeout: float = 3.0):
        self.name = f"{host}:{port}"
        self.sock = socket.create_connection((host, port), timeout=timeout)

    def write(self, raw: bytes) -> None:
        self.sock.settimeout(2.0)          # never inherit a tiny leftover recv timeout
        self.sock.sendall(raw)

    def read(self, timeout: float) -> bytes:
        self.sock.settimeout(timeout)
        try:
            chunk = self.sock.recv(4096)
        except socket.timeout:
            return b""
        if not chunk:
            raise ConnectionError("mount closed the connection")
        return chunk

    def close(self) -> None:
        self.sock.close()


class SerialPort:
    """A pyserial port; `device` is COM5, /dev/ttyUSB0, or a pyserial URL."""

    def __init__(self, device: str, baud: int = DEFAULT_BAUD, timeout: float = 3.0):
        import serial                      # only needed for this transport
        self.name = f"{device}@{baud}"
        self.ser = serial.serial_for_url(device, baudrate=baud, bytesize=8, parity="N",
                                         stopbits=1, rtscts=False, xonxoff=False,
                                         timeout=timeout, write_timeout=2.0)

    def write(self, raw: bytes) -> None:
        self.ser.write(raw)
        until = time.monotonic() + WRITE_S
        while getattr(self.ser, "out_waiting", 0):     # pyserial's socket:// port has no such counter
            if time.monotonic() > until:
                raise TimeoutError("the serial port does not send")
            time.sleep(0.002)

    def read(self, timeout: float) -> bytes:
        self.ser.timeout = timeout
        first = self.ser.read(1)
        if not first:
            return b""
        waiting = self.ser.in_waiting
        return first + (self.ser.read(waiting) if waiting else b"")

    def close(self) -> None:
        self.ser.close()


@dataclass(frozen=True)
class Endpoint:
    """Where the mount is: a TCP host:port, or a serial device."""
    host: str | None = None
    port: int = DEFAULT_PORT
    serial: str | None = None
    baud: int = DEFAULT_BAUD
    hand_control: bool = False             # serial only: NexStar protocol instead of raw AUX

    @property
    def label(self) -> str:
        if self.serial:
            return self.serial + (", hand control" if self.hand_control else ", raw AUX")
        return f"{self.host or DEFAULT_HOST}:{self.port}, WiFi"

    def open(self, timeout: float = 3.0):
        if self.serial:
            return SerialPort(self.serial, self.baud, timeout)
        return TcpPort(self.host or DEFAULT_HOST, self.port, timeout)


class Link:
    """One connection to the AUX bus, with a byte log."""

    version_devices = VERSION_DEVICES

    def __init__(self, endpoint: Endpoint, log, timeout: float = 3.0):
        self.log = log
        self.t0 = time.monotonic()
        self.io = endpoint.open(timeout)
        self.dec = aux.StreamDecoder()
        self.echoes = 0
        self.other = 0
        self._note(f"connected {self.io.name}")

    def _note(self, text: str) -> None:
        note(self.log, f"{time.monotonic() - self.t0:9.3f} {text}")

    def send(self, p: Packet) -> None:
        raw = p.encode()
        self._note(f"TX {raw.hex(' ').upper()}  {p}")
        self.io.write(raw)

    def _recv(self, until: float) -> list[Packet]:
        left = until - time.monotonic()
        if left <= 0:
            return []
        chunk = self.io.read(left)
        if not chunk:
            return []
        self._note(f"RX {chunk.hex(' ').upper()}")
        pkts = self.dec.feed(chunk)
        for p in pkts:
            self._note(f"   {p}")
        return pkts

    def request(self, p: Packet, timeout: float = 1.0) -> Packet | None:
        """Send p and return the matching reply, or None on timeout."""
        self.send(p)
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            for r in self._recv(until):
                if r.is_reply_to(p):
                    return r
                if r.src == Dev.APP:
                    self.echoes += 1
                else:
                    self.other += 1
        self._note(f"   no reply to {p} within {timeout}s")
        return None

    def ready(self) -> bool:
        """Hook: get in step, so the next reply belongs to the next command (raw AUX replies carry addresses)."""
        return True

    def urgent(self, packets: list[Packet]) -> None:
        """Hook: send stops at once when earlier replies are missing (raw AUX never waits for them)."""

    def close(self) -> None:
        try:
            self.io.close()
        finally:
            self._note("closed")


class HandControlLink(Link):
    """AUX motor commands wrapped in the hand control's NexStar "P" passthrough.

    Request: 'P', 1 + number of data bytes, device, command, 3 data bytes, reply length.
    Reply: that many bytes, then '#'. If the motor did not answer, the hand control sends one
    byte more before the '#' (NexStar protocol document), so length and silence are both checked.
    Replies carry no address: after any missing or odd reply the link is "dirty" and no later
    '#' is believed until the hand control has echoed a fresh letter back.
    """

    version_devices = (Dev.AZM, Dev.ALT)   # others only cost a 3.5 s wait each
    _nonce = 0                             # shared by all links: a new link must not repeat a letter
    REPLY_LEN = {Cmd.GET_POSITION: 3, Cmd.GET_VER: 2, Cmd.GET_MODEL: 2, Cmd.SLEW_DONE: 1}

    def __init__(self, endpoint: Endpoint, log, timeout: float = 3.0):
        self._dirty = True                 # a reply owed to an earlier link may still arrive
        self.echoed = True                 # False once an echo went unanswered
        super().__init__(endpoint, log, timeout)

    def _write(self, raw: bytes) -> None:
        self._note(f"TX {raw.hex(' ').upper()}")
        self._dirty = True                 # until the matching reply is complete
        self.io.write(raw)

    def _collect(self, n: int, timeout: float) -> bytes:
        until = time.monotonic() + timeout
        buf = b""
        while len(buf) < n and (left := until - time.monotonic()) > 0:
            buf += self.io.read(left)
        return buf

    def resync(self) -> bool:
        """Echo a fresh letter; everything before its echo belongs to older commands."""
        letter = bytes([ord("a") + HandControlLink._nonce % 26])
        HandControlLink._nonce += 1
        self._write(b"K" + letter)
        until = time.monotonic() + HC_REPLY_S
        buf = b""
        while (left := until - time.monotonic()) > 0:
            buf += self.io.read(left)
            if buf.endswith(letter + b"#") and not self.io.read(HC_QUIET_S):
                self._note(f"RX {buf.hex(' ').upper()}  (in step again)")
                self._dirty, self.echoed = False, True
                return True
        self.echoed = False
        self._note(f"RX {buf[-64:].hex(' ').upper()}  (hand control does not echo)")
        return False

    def ready(self) -> bool:
        if not self._dirty and (stray := self.io.read(0)):
            self._note(f"RX {stray.hex(' ').upper()}  (nobody asked)")
            self._dirty = True
        return not self._dirty or self.resync()

    def command(self, raw: bytes, reply_len: int, timeout: float = ACK_S) -> bytes | None:
        """Send one NexStar command; the reply without its '#', or None if there is no valid one."""
        if not self.ready():
            return None
        self._write(raw)
        got = self._collect(reply_len + 1, timeout)
        extra = self.io.read(HC_QUIET_S) if len(got) > reply_len else b""
        self._note(f"RX {(got + extra).hex(' ').upper()}")
        if len(got) != reply_len + 1 or got[-1:] != b"#" or extra:
            return None                    # still dirty: the next command resyncs first
        self._dirty = False
        return got[:-1]

    @classmethod
    def frame(cls, p: Packet) -> bytes:
        if len(p.data) > 3:
            raise aux.AuxError(f"passthrough carries at most 3 data bytes: {p}")
        return (bytes([ord("P"), 1 + len(p.data), p.dst, p.cmd]) + p.data.ljust(3, b"\x00")
                + bytes([cls.REPLY_LEN.get(p.cmd, 0)]))

    def request(self, p: Packet, timeout: float = ACK_S) -> Packet | None:
        self._note(f"   {p}")
        data = self.command(self.frame(p), self.REPLY_LEN.get(p.cmd, 0), timeout)
        if data is None:
            self._note(f"   no valid reply to {p}")
            return None
        return Packet(p.dst, p.src, p.cmd, data)

    def urgent(self, packets: list[Packet]) -> None:
        if self._dirty:
            for p in packets:
                self._note(f"   urgent, not waiting for replies: {p}")
                self._write(self.frame(p))


def open_link(endpoint: Endpoint, log, timeout: float = 3.0) -> Link:
    return (HandControlLink if endpoint.hand_control else Link)(endpoint, log, timeout)


def detect_mode(device: str, log, baud: int = DEFAULT_BAUD) -> Endpoint:
    """Ask the hand control for an echo at 9600 baud; no answer means raw AUX at `baud`."""
    ep = Endpoint(serial=device, baud=HC_BAUD, hand_control=True)
    link = HandControlLink(ep, log)
    try:
        if link.command(b"Kx", 1) == b"x":
            return ep
    finally:
        link.close()
    return Endpoint(serial=device, baud=baud)


def read_pos(link: Link, axis: int) -> int:
    r = link.request(aux.get_position(axis))
    if r is None:
        raise MountError(f"no position reply from {axis.name}")
    return aux.parse_position(r)


@contextlib.contextmanager
def deferred_interrupt():
    """Hold Ctrl+C back while stopping; yields a list that is non-empty if it was pressed."""
    pressed: list[int] = []
    if threading.current_thread() is not threading.main_thread():
        yield pressed
        return
    old = signal.signal(signal.SIGINT, lambda *_: pressed.append(1))
    try:
        yield pressed
    finally:
        signal.signal(signal.SIGINT, old)


def send_stops(link: Link, packets: list[Packet], on_fail: Callable[[], None] = lambda: None) -> bool:
    """Send every stop packet until the mount has acknowledged each one; True only then.

    False means "not confirmed", never "probably fine". Raises OSError if the link broke.
    on_fail() is called after the first failed round, while the retries go on.
    """
    pending = list(packets)
    for n in range(STOP_ROUNDS):
        try:
            link.urgent(pending)
        except KeyboardInterrupt:
            pass                           # the loop below sends them again
        waiting = []
        for i, p in enumerate(pending):
            if waiting and not getattr(link, "echoed", True):
                waiting += pending[i:]     # no echo: do not wait 3.5 s more for each packet
                break
            try:
                acked = link.request(p, timeout=ACK_S) is not None
            except KeyboardInterrupt:
                link._note(f"   Ctrl+C during stop; {p} goes again")
                acked = False
            if not acked:
                if not waiting:
                    link.urgent(pending[i + 1:])   # the other axis must not wait for an echo
                waiting.append(p)
        pending = waiting
        if not pending:
            return True
        if n == 0:                         # say it now, not after all the retries
            on_fail()
    link._note("   stop NOT confirmed: " + ", ".join(str(p) for p in pending))
    return False


def send_stop_all(link: Link, on_fail: Callable[[], None] = lambda: None) -> bool:
    return send_stops(link, aux.stop_all(), on_fail)


def still(link: Link) -> bool:
    """True once both axes read the same twice: a stop can be acknowledged and still not obeyed."""
    until = time.monotonic() + STILL_LIMIT_S
    last = [read_pos(link, axis) for axis in aux.AXES]
    while time.monotonic() < until:
        time.sleep(STILL_GAP_S)
        now = [read_pos(link, axis) for axis in aux.AXES]
        if all(abs(aux.delta_deg(a, b)) <= STILL_DEG for a, b in zip(last, now)):
            return True
        last = now
    link._note("   still moving after the stop")
    return False


def confirmed_stop(link: Link, on_fail: Callable[[], None] = lambda: None) -> bool:
    """Stop both axes on this link; True only if every stop was acknowledged and both axes stand still."""
    return send_stop_all(link, on_fail) and still(link)


def stop_or_reconnect(link: Link | None, endpoint: Endpoint, log,
                      on_fail: Callable[[], None] = lambda: None) -> Link | None:
    """Confirmed stop on `link`, else on new connections. The working link, or None = not confirmed.

    `link` is closed unless it is the one returned. on_fail() is called at every failure, the
    first one as early as possible.
    """
    for attempt in range(NEW_LINK_TRIES + 1):
        try:
            if attempt:
                link = open_link(endpoint, log, timeout=2.0)
            if link is not None and confirmed_stop(link, on_fail):
                return link
        except Exception as e:             # any failure at all: try again on a new link
            note(log, f"stop failed: {e}")
        if link is not None:
            on_fail()
            with contextlib.suppress(Exception):
                link.close()               # a serial port must be closed before it can reopen
            link = None
        elif attempt:
            on_fail()                      # could not even connect
        if 0 < attempt < NEW_LINK_TRIES:
            time.sleep(0.3)
    return None
