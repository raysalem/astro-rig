"""Phase 0 mount probe: first contact with a Celestron mount over AUX.

Transports: TCP to the SkyPortal WiFi module (default 1.2.3.4:2000), or a
serial port (the NexStar+ hand control's mini-USB port: --serial COM5). The hand control
speaks one of two ways there, and --mode auto finds out which: its own NexStar protocol
(9600 baud; motor commands go through its "P" passthrough) or raw AUX (115200 baud).

Read-only by default: firmware versions, model, both axis positions.
With --move it nudges each axis at a fixed rate and back, measuring speed
and direction. Safety:
  - every nudge is capped at MAX_SECS; a stop to both axes is sent in a
    finally block, also on Ctrl+C and on errors (on a fresh connection if
    the socket died);
  - while the ALT axis moves, motion aborts if altitude falls more than
    --alt-drop degrees below where it started.
Every byte sent and received is logged to captures/ (git-ignored).

Run from the repo root:
  uv run --offline python -m spikes.mount_probe --serial COM5          (read only)
  uv run --offline python -m spikes.mount_probe --serial COM5 --move   (owner at the scope)
  uv run --offline python -m spikes.mount_probe [--host 1.2.3.4]       (WiFi module)
"""
from __future__ import annotations

import argparse
import contextlib
import signal
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from spikes import auxproto as aux
from spikes.auxproto import Cmd, Dev, Packet

DEFAULT_HOST = "1.2.3.4"   # SkyPortal WiFi module default (product constant)
DEFAULT_PORT = 2000
DEFAULT_BAUD = 115200      # NexStar+ hand control mini-USB, AUX passthrough (measured 2026-12-20)
MAX_SECS = 5.0
HC_BAUD = 9600             # NexStar protocol, same port (measured 2026-12-21)
HC_REPLY_S = 3.5           # the hand control may take this long to answer (NexStar protocol document)
HC_QUIET_S = 0.03          # a good reply is followed by silence (30 byte times at 9600 baud)
ACK_S = 1.0                # normal answers take milliseconds; later than this = stop the mount
STOP_ROUNDS = 3
VERSION_DEVICES = (Dev.MB, Dev.HC, Dev.HCP, Dev.AZM, Dev.ALT, Dev.WIFI, Dev.GPS, Dev.BAT)


class ProbeAbort(RuntimeError):
    pass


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
        import serial                      # dev dependency; only needed for this transport
        self.name = f"{device}@{baud}"
        self.ser = serial.serial_for_url(device, baudrate=baud, bytesize=8, parity="N",
                                         stopbits=1, rtscts=False, xonxoff=False,
                                         timeout=timeout, write_timeout=2.0)

    def write(self, raw: bytes) -> None:
        self.ser.write(raw)
        self.ser.flush()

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
        self.log.write(f"{time.monotonic() - self.t0:9.3f} {text}\n")
        self.log.flush()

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

    def command(self, raw: bytes, reply_len: int, timeout: float = ACK_S) -> bytes | None:
        """Send one NexStar command; the reply without its '#', or None if there is no valid one."""
        if not self._dirty and (stray := self.io.read(0)):
            self._note(f"RX {stray.hex(' ').upper()}  (nobody asked)")
            self._dirty = True
        if self._dirty and not self.resync():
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


@dataclass
class Nudge:
    axis: str
    rate: int
    secs: float
    start_deg: float
    end_deg: float
    moved_deg: float
    deg_per_s: float
    stopped: bool


@dataclass
class Result:
    versions: dict[str, str] = field(default_factory=dict)
    model: str | None = None
    position_deg: dict[str, float] = field(default_factory=dict)
    nudges: list[Nudge] = field(default_factory=list)
    echoes: int = 0
    other_packets: int = 0
    skipped_bytes: int = 0
    bad_packets: int = 0
    aborted: str | None = None


def read_pos(link: Link, axis: int) -> int:
    r = link.request(aux.get_position(axis))
    if r is None:
        raise ProbeAbort(f"no position reply from {axis.name}")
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


def send_stops(link: Link, packets: list[Packet]) -> bool:
    """Send every stop packet until the mount has acknowledged each one; True only then.

    False means "not confirmed", never "probably fine". Raises OSError if the link broke.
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
                waiting.append(p)
        pending = waiting
        if not pending:
            return True
        if n == 0:                         # say it now, not after all the retries
            print("STOP NOT CONFIRMED: if the mount is moving, switch it off now. Still trying to stop it.", flush=True)
    link._note("   stop NOT confirmed: " + ", ".join(str(p) for p in pending))
    return False


def send_stop_all(link: Link) -> bool:
    return send_stops(link, aux.stop_all())


def nudge(link: Link, axis: int, rate: int, secs: float, alt_floor_drop: float,
          poll: float = 0.2) -> Nudge:
    secs = min(secs, MAX_SECS)
    start = read_pos(link, axis)
    alt_start = start if axis == Dev.ALT else None
    t_start = time.monotonic()             # wall-clock cap includes the move's ack wait
    try:
        if link.request(aux.move(axis, rate), timeout=ACK_S) is None:
            raise ProbeAbort(f"no answer to the {axis.name} move")
        while time.monotonic() - t_start < secs:
            time.sleep(poll)
            if alt_start is not None:
                drop = aux.delta_deg(alt_start, read_pos(link, axis))
                if drop < -alt_floor_drop:
                    raise ProbeAbort(f"altitude fell {-drop:.2f} deg (limit {alt_floor_drop})")
    finally:
        with deferred_interrupt() as pressed:
            confirmed = send_stops(link, aux.stop(axis))
    if pressed:
        raise KeyboardInterrupt
    if not confirmed:
        raise ProbeAbort(f"{axis.name} did not confirm the stop")
    elapsed = time.monotonic() - t_start
    time.sleep(0.3)
    a = read_pos(link, axis)
    time.sleep(0.3)
    b = read_pos(link, axis)
    if a != b:
        raise ProbeAbort(f"{axis.name} still moving after stop ({aux.delta_deg(a, b):+.4f} deg in 0.3 s)")
    moved = aux.delta_deg(start, b)
    return Nudge(axis.name, rate, round(elapsed, 2), aux.steps_to_deg(start),
                 aux.steps_to_deg(b), moved, moved / elapsed if elapsed else 0.0,
                 stopped=True)


def probe(endpoint: Endpoint, log, move: bool = False, rate: int = 7,
          secs: float = 2.0, alt_drop: float = 3.0, axes=(Dev.AZM,)) -> Result:
    if not 1 <= rate <= 9:
        raise ValueError("rate must be 1..9")
    axes = tuple(axes)
    if not axes or any(a not in aux.AXES for a in axes):
        raise ValueError("axes must be AZM and/or ALT")
    res = Result()
    link = open_link(endpoint, log)
    moved = False
    try:
        if isinstance(link, HandControlLink) and (v := link.command(b"V", 2)):
            res.versions["HC"] = f"{v[0]}.{v[1]:02d}"
        for dev in link.version_devices:
            r = link.request(aux.get_version(dev), timeout=0.5)
            if r is not None:
                try:
                    res.versions[dev.name] = aux.parse_version(r)
                except aux.AuxError:
                    res.versions[dev.name] = f"raw {r.data.hex()}"
        r = link.request(aux.get_model(), timeout=0.5)
        if r is not None:
            res.model = f"0x{r.value:04X}"
        for axis in aux.AXES:
            res.position_deg[axis.name] = aux.steps_to_deg(read_pos(link, axis))
        if move:
            moved = True
            for axis in axes:
                for sign in (1, -1):
                    res.nudges.append(nudge(link, axis, sign * rate, secs, alt_drop))
    except (ProbeAbort, KeyboardInterrupt) as e:
        res.aborted = str(e) or type(e).__name__
    except aux.AuxError as e:
        res.aborted = f"unexpected reply: {e}"
    except OSError as e:
        res.aborted = f"link error: {e}"
    finally:
        if moved:
            with deferred_interrupt() as pressed:
                try:
                    ok = send_stop_all(link)
                except Exception:          # any failure: retry the stop on a new link
                    ok = False
                if not ok:
                    try:
                        link.close()       # a serial port must be closed before it can reopen
                    except Exception:
                        pass
                    ok = emergency_stop(endpoint, log)
                    res.aborted = ((res.aborted or "the stop was not confirmed") + "; stop on a new link "
                                   + ("confirmed" if ok else "NOT CONFIRMED: switch the mount off"))
            if pressed and not res.aborted:
                res.aborted = "KeyboardInterrupt"
        res.echoes, res.other_packets = link.echoes, link.other
        res.skipped_bytes, res.bad_packets = link.dec.skipped, link.dec.bad
        try:
            link.close()
        except Exception:
            pass
    return res


def emergency_stop(endpoint: Endpoint, log, tries: int = 3) -> bool:
    """Stop both axes on a new connection; True only if every stop was acknowledged."""
    for _ in range(tries):
        try:
            link = open_link(endpoint, log, timeout=2.0)
            try:
                if send_stop_all(link):
                    return True
            finally:
                link.close()
        except (OSError, KeyboardInterrupt):
            pass
        time.sleep(0.3)
    return False


def report(res: Result) -> str:
    lines = ["firmware: " + (", ".join(f"{k} {v}" for k, v in res.versions.items()) or "none")]
    lines.append(f"model: {res.model}")
    lines.append("position: " + ", ".join(f"{k} {v:.3f} deg" for k, v in res.position_deg.items()))
    for n in res.nudges:
        lines.append(f"nudge {n.axis} rate {n.rate:+d} for {n.secs}s: {n.start_deg:.3f} -> "
                     f"{n.end_deg:.3f} deg, moved {n.moved_deg:+.3f} deg "
                     f"({n.deg_per_s:+.3f} deg/s), stopped={n.stopped}")
    lines.append(f"bus: {res.echoes} echoes of our packets, {res.other_packets} other packets, "
                 f"{res.skipped_bytes} skipped bytes, {res.bad_packets} bad packets")
    lines.append("RESULT: " + (f"ABORTED ({res.aborted})" if res.aborted else "OK"))
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="mount_probe", description=__doc__.splitlines()[0])
    ap.add_argument("--serial", help="serial device for the hand control's USB port, e.g. COM5 (else TCP)")
    ap.add_argument("--mode", choices=("auto", "hc", "aux"), default="auto",
                    help="with --serial: hc = hand control's NexStar protocol, aux = raw AUX (default: find out)")
    ap.add_argument("--baud", type=int, default=DEFAULT_BAUD, help="raw AUX only")
    ap.add_argument("--host", default=DEFAULT_HOST, help="WiFi module address (TCP)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--move", action="store_true", help="nudge each axis and back (owner at the scope)")
    ap.add_argument("--axes", default="AZM", help="axes to nudge: AZM, ALT or AZM,ALT (default AZM)")
    ap.add_argument("--rate", type=int, default=7, help="fixed rate 1-9 (default 7)")
    ap.add_argument("--secs", type=float, default=2.0, help=f"seconds per nudge (cap {MAX_SECS})")
    ap.add_argument("--alt-drop", type=float, default=3.0, help="abort if altitude falls this many deg")
    ap.add_argument("--captures", default="captures")
    a = ap.parse_args(argv)
    names = [x.strip().upper() for x in a.axes.split(",")]
    if not names or any(n not in ("AZM", "ALT") for n in names):
        ap.error("--axes takes AZM, ALT or AZM,ALT")
    axes = tuple(dict.fromkeys(Dev[n] for n in names))      # validated before any log file is made
    ep = Endpoint(host=a.host, port=a.port, serial=a.serial, baud=a.baud)
    if a.serial and a.mode == "hc":
        ep = Endpoint(serial=a.serial, baud=HC_BAUD, hand_control=True)
    where = a.serial if a.serial else f"{a.host}:{a.port}"
    out = Path(a.captures)
    out.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    log_path = out / f"mount-{stamp}.log"
    with open(log_path, "w", encoding="utf-8") as log:
        try:
            if a.serial and a.mode == "auto":
                ep = detect_mode(a.serial, log, a.baud)
            if a.serial:
                print(f"link: {a.serial}, " + ("hand control (NexStar, 9600 baud)" if ep.hand_control
                                              else f"raw AUX, {ep.baud} baud"))
            res = probe(ep, log, a.move, a.rate, a.secs, a.alt_drop, axes)
        except OSError as e:
            print(f"cannot reach the mount at {where}: {e}")
            if a.serial:
                print("Check: USB cable in the hand control's mini-USB port, mount powered, CPWI and other mount apps closed.")
            else:
                print("Check: laptop on the SkyPortal-xxxx Wi-Fi, mount powered, SkyPortal app closed.")
            return 2
        text = report(res)
        log.write("\n" + text + "\n")
    print(text)
    if res.aborted:
        print("If the mount is still moving: switch the mount off.")
    print(f"log: {log_path}")
    return 1 if res.aborted else 0


if __name__ == "__main__":
    sys.exit(main())
