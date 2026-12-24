"""Celestron AUX packets: encode, decode, stream framing, command builders.

Copied from spikes/auxproto.py, plus guide(). Protocol facts from the INDI celestron_aux driver (see
docs/plans/2026-12-20-phase0-spikes.md, "Code read"); none of its code.

Packet: 3B len src dst cmd data... cs
  len = 3 + len(data)  (counts src, dst, cmd and data)
  cs  = two's complement of the byte sum from len to the last data byte
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum

PREAMBLE = 0x3B
STEPS_PER_REV = 1 << 24
MAX_DATA = 255 - 3
GUIDE_PER_DEG_S = 1024 * 3600    # guide rates count in 1/1024 arcsec/s


class Dev(IntEnum):
    ANY = 0x00
    MB = 0x01
    HC = 0x04
    HCP = 0x0D
    AZM = 0x10
    ALT = 0x11
    FOCUS = 0x12
    APP = 0x20
    GPS = 0xB0
    WIFI = 0xB5
    BAT = 0xB6
    CHG = 0xB7
    LIGHT = 0xBF


class Cmd(IntEnum):
    """Motor-board commands (GPS reuses some ids with other meanings)."""
    GET_POSITION = 0x01
    GOTO_FAST = 0x02
    SET_POSITION = 0x04
    GET_MODEL = 0x05
    SET_POS_GUIDERATE = 0x06
    SET_NEG_GUIDERATE = 0x07
    LEVEL_START = 0x0B
    LEVEL_DONE = 0x12
    SLEW_DONE = 0x13
    GOTO_SLOW = 0x17
    SEEK_DONE = 0x18
    SEEK_INDEX = 0x19
    MOVE_POS = 0x24
    MOVE_NEG = 0x25
    GET_VER = 0xFE


AXES = (Dev.AZM, Dev.ALT)


class AuxError(ValueError):
    pass


def _name(enum, value: int) -> str:
    try:
        return enum(value).name
    except ValueError:
        return f"0x{value:02X}"


def checksum(body: bytes) -> int:
    """Checksum over len..last data byte (the packet without 3B and cs)."""
    return (-sum(body)) & 0xFF


def int_to_bytes(value: int, n: int) -> bytes:
    if n not in (1, 2, 3):
        raise AuxError(f"AUX values are 1-3 bytes, not {n}")
    if not 0 <= value < (1 << (8 * n)):
        raise AuxError(f"value {value} does not fit in {n} byte(s)")
    return value.to_bytes(n, "big")


def bytes_to_int(data: bytes) -> int:
    return int.from_bytes(data, "big") if data else 0


@dataclass(frozen=True)
class Packet:
    src: int
    dst: int
    cmd: int
    data: bytes = field(default=b"")

    def encode(self) -> bytes:
        if len(self.data) > MAX_DATA:
            raise AuxError(f"data too long: {len(self.data)} > {MAX_DATA}")
        for b in (self.src, self.dst, self.cmd):
            if not 0 <= b <= 0xFF:
                raise AuxError(f"header byte out of range: {b}")
        body = bytes([3 + len(self.data), self.src, self.dst, self.cmd]) + self.data
        return bytes([PREAMBLE]) + body + bytes([checksum(body)])

    @property
    def value(self) -> int:
        return bytes_to_int(self.data)

    def is_reply_to(self, request: "Packet") -> bool:
        return (self.src == request.dst and self.dst == request.src
                and self.cmd == request.cmd)

    def __str__(self) -> str:
        data = " ".join(f"{b:02X}" for b in self.data)
        return (f"{_name(Dev, self.src)}->{_name(Dev, self.dst)} "
                f"{_name(Cmd, self.cmd)} [{data}]")


def decode(frame: bytes) -> Packet:
    """Decode exactly one packet; raises AuxError if it is not one."""
    if len(frame) < 6:
        raise AuxError(f"frame too short: {len(frame)} bytes")
    if frame[0] != PREAMBLE:
        raise AuxError(f"bad preamble 0x{frame[0]:02X}")
    n = frame[1]
    if n < 3:
        raise AuxError(f"bad length byte {n}")
    if len(frame) != n + 3:
        raise AuxError(f"length byte says {n + 3} bytes, frame has {len(frame)}")
    if checksum(frame[1:-1]) != frame[-1]:
        raise AuxError(f"checksum 0x{frame[-1]:02X}, expected 0x{checksum(frame[1:-1]):02X}")
    return Packet(frame[2], frame[3], frame[4], bytes(frame[5:-1]))


class StreamDecoder:
    """Frame packets out of a TCP byte stream.

    Skips bytes until a preamble, keeps a partial packet for the next feed,
    and on a bad checksum drops that preamble byte and searches again.
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self.skipped = 0      # bytes dropped while searching for a preamble
        self.bad = 0          # candidate packets with a bad checksum or length

    def feed(self, chunk: bytes) -> list[Packet]:
        self._buf += chunk
        out: list[Packet] = []
        while True:
            i = self._buf.find(PREAMBLE)
            if i < 0:
                self.skipped += len(self._buf)
                self._buf.clear()
                return out
            if i:
                self.skipped += i
                del self._buf[:i]
            if len(self._buf) < 2:
                return out
            total = self._buf[1] + 3
            if self._buf[1] < 3:
                self.bad += 1
                del self._buf[:1]
                continue
            if len(self._buf) < total:
                return out
            try:
                out.append(decode(bytes(self._buf[:total])))
            except AuxError:
                self.bad += 1
                del self._buf[:1]
                continue
            del self._buf[:total]

    @property
    def pending(self) -> int:
        return len(self._buf)


# ---- command builders (we are APP) -------------------------------------

def _axis(axis: int) -> int:
    if axis not in AXES:
        raise AuxError(f"not a motor axis: {_name(Dev, axis)}")
    return axis


def get_position(axis: int) -> Packet:
    return Packet(Dev.APP, _axis(axis), Cmd.GET_POSITION)


def get_version(dev: int) -> Packet:
    return Packet(Dev.APP, dev, Cmd.GET_VER)


def get_model() -> Packet:
    return Packet(Dev.APP, Dev.AZM, Cmd.GET_MODEL)


def slew_done(axis: int) -> Packet:
    return Packet(Dev.APP, _axis(axis), Cmd.SLEW_DONE)


def move(axis: int, rate: int) -> Packet:
    """Fixed-rate move: rate -9..9, sign = direction, 0 = stop."""
    if not -9 <= rate <= 9:
        raise AuxError(f"rate must be -9..9, not {rate}")
    cmd = Cmd.MOVE_NEG if rate < 0 else Cmd.MOVE_POS
    return Packet(Dev.APP, _axis(axis), cmd, int_to_bytes(abs(rate), 1))


def guide(axis: int, deg_s: float) -> Packet:
    """Turn at a steady slow speed until told otherwise; the sign is the direction."""
    cmd = Cmd.SET_NEG_GUIDERATE if deg_s < 0 else Cmd.SET_POS_GUIDERATE
    return Packet(Dev.APP, _axis(axis), cmd, int_to_bytes(round(abs(deg_s) * GUIDE_PER_DEG_S), 3))


def goto(axis: int, steps: int, fast: bool = True) -> Packet:
    cmd = Cmd.GOTO_FAST if fast else Cmd.GOTO_SLOW
    return Packet(Dev.APP, _axis(axis), cmd, int_to_bytes(steps % STEPS_PER_REV, 3))


def stop(axis: int) -> list[Packet]:
    """Stop one axis: move at rate 0 first (it ends the motion), then guide rate 0."""
    return [move(axis, 0), Packet(Dev.APP, _axis(axis), Cmd.SET_POS_GUIDERATE, int_to_bytes(0, 3))]


def stop_all() -> list[Packet]:
    """Both axes; the packets that end motion go first."""
    return [p for pair in zip(*(stop(axis) for axis in AXES)) for p in pair]


# ---- reply parsers -----------------------------------------------------

def parse_position(p: Packet) -> int:
    if p.cmd != Cmd.GET_POSITION or len(p.data) != 3:
        raise AuxError(f"not a position reply: {p}")
    return p.value


def parse_version(p: Packet) -> str:
    """4 bytes -> 'major.minor.build' (build is 16-bit); 2 bytes -> 'major.minor'."""
    if p.cmd != Cmd.GET_VER or len(p.data) not in (2, 4):
        raise AuxError(f"not a version reply: {p}")
    d = p.data
    if len(d) == 2:
        return f"{d[0]}.{d[1]:02d}"
    return f"{d[0]}.{d[1]:02d}.{d[2] * 256 + d[3]}"


def parse_slew_done(p: Packet) -> bool:
    if p.cmd != Cmd.SLEW_DONE or len(p.data) != 1:
        raise AuxError(f"not a slew-done reply: {p}")
    return p.data[0] == 0xFF


def steps_to_deg(steps: int) -> float:
    return steps * 360.0 / STEPS_PER_REV


def deg_to_steps(deg: float) -> int:
    return round((deg % 360.0) * STEPS_PER_REV / 360.0) % STEPS_PER_REV


def delta_deg(a_steps: int, b_steps: int) -> float:
    """Signed b - a in degrees, wrapped to (-180, 180]."""
    d = (b_steps - a_steps) % STEPS_PER_REV
    if d > STEPS_PER_REV // 2:
        d -= STEPS_PER_REV
    return steps_to_deg(d)
