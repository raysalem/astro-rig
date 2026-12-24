"""SimMount: the real Mount (locking, watchdog, limits, confirmed stop) on simulated motors.

Only the serial port is replaced: SimPort answers the hand control's NexStar commands from a
real-time motion model with acceleration.
"""
from __future__ import annotations

import math
import time

from ..mount import protocol as aux
from ..mount.driver import Mount
from ..mount.protocol import Cmd, Dev, Packet

RATE_DEG_S = (0, 0.008, 0.017, 0.033, 0.067, 0.27, 0.5, 0.95, 2.0, 4.0)    # rate 7 measured, others nominal
ACCEL_DEG_S2 = 4.0
STEP_S = 0.005
REPLY_S = 0.04                     # with the link's 0.03 s of silence: 70 ms, as measured


class _Axis:
    def __init__(self, deg: float):
        self.deg = deg
        self.speed = 0.0                   # now, deg/s
        self.wanted = 0.0                  # speed to reach, when not going to a target
        self.target: float | None = None
        self.top = 0.0                     # fastest speed on the way to the target

    def advance(self, dt: float, accel: float) -> None:
        while dt > 0 and (self.speed or self.wanted or self.target is not None):
            h = min(dt, STEP_S)
            dt -= h
            wanted = self.wanted
            if self.target is not None:
                left = self.target - self.deg
                if abs(left) <= max(abs(self.speed) * h, 1e-4) and abs(self.speed) <= 2 * accel * h + 0.05:
                    self.deg, self.speed, self.wanted, self.target = self.target, 0.0, 0.0, None
                    return
                wanted = math.copysign(min(self.top, math.sqrt(2 * accel * 0.8 * abs(left))), left)
            change = max(-accel * h, min(accel * h, wanted - self.speed))
            self.speed += change
            self.deg += self.speed * h


class SimPort:
    """The hand control's serial port. Set `silent` to see what an unanswered stop looks like, or put
    an axis into `dead`: that motor neither obeys nor answers, the hand control reports it as it does."""

    def __init__(self, az_deg: float = 0.0, alt_deg: float = 0.0, goto_deg_s: float = 4.0):
        self.name = "simulated"
        self.silent = False
        self.dead: set[Dev] = set()
        self.axes = {Dev.AZM: _Axis(az_deg), Dev.ALT: _Axis(alt_deg)}
        self.goto_deg_s = goto_deg_s
        self._t = time.monotonic()
        self._out = b""

    def write(self, raw: bytes) -> None:
        if raw[:1] == b"K":
            reply = raw[1:2] + b"#"
        elif raw[:1] == b"V":
            reply = b"\x05\x1f#"
        elif raw[2] in self.dead:
            reply = b"\x00" * (raw[7] + 1) + b"#"      # one byte too many = the motor did not answer
        else:
            data = self._apply(Packet(Dev.APP, raw[2], raw[3], raw[4:3 + raw[1]]))
            reply = data.ljust(raw[7], b"\x00")[:raw[7]] + b"#"
        if not self.silent:
            self._out += reply

    def read(self, timeout: float) -> bytes:
        time.sleep(min(REPLY_S, timeout) if self._out else timeout)
        out, self._out = self._out, b""
        return out

    def angles(self) -> tuple[float, float]:
        """Azimuth and altitude of the motors as of the last command; for the simulated camera."""
        return self.axes[Dev.AZM].deg, self.axes[Dev.ALT].deg

    def close(self) -> None:
        """The motors keep running, as the real ones do."""
        self._out = b""

    def _apply(self, p: Packet) -> bytes:
        now = time.monotonic()
        dt, self._t = now - self._t, now
        for a in self.axes.values():
            a.advance(dt, ACCEL_DEG_S2 * max(1.0, self.goto_deg_s / 4.0))
        axis = self.axes[p.dst]
        if p.cmd == Cmd.GET_VER:
            return b"\x05\x14"
        if p.cmd == Cmd.GET_POSITION:
            return aux.int_to_bytes(aux.deg_to_steps(axis.deg), 3)
        if p.cmd == Cmd.SLEW_DONE:
            return b"\xff" if axis.target is None else b"\x00"
        if p.cmd in (Cmd.MOVE_POS, Cmd.MOVE_NEG):
            axis.target = None
            axis.wanted = RATE_DEG_S[p.data[0]] * (1 if p.cmd == Cmd.MOVE_POS else -1)
        elif p.cmd in (Cmd.SET_POS_GUIDERATE, Cmd.SET_NEG_GUIDERATE):
            axis.target = None
            axis.wanted = p.value / aux.GUIDE_PER_DEG_S * (1 if p.cmd == Cmd.SET_POS_GUIDERATE else -1)
        elif p.cmd in (Cmd.GOTO_FAST, Cmd.GOTO_SLOW):
            way = (aux.steps_to_deg(p.value) - axis.deg + 180.0) % 360.0 - 180.0
            axis.target, axis.wanted = axis.deg + way, 0.0
            axis.top = self.goto_deg_s if p.cmd == Cmd.GOTO_FAST else self.goto_deg_s / 4
        return b""


class _SimEndpoint:
    hand_control = True
    label = "simulated mount"

    def __init__(self, port: SimPort):
        self.port = port

    def open(self, timeout: float = 3.0) -> SimPort:
        return self.port


class SimMount(Mount):
    """Starts at az 0, alt 0 like a mount that was just switched on. A higher `goto_deg_s` than the
    real 4 makes GoTos quick; jogs keep their real speed. Other options as for Mount."""

    def __init__(self, az_deg: float = 0.0, alt_deg: float = 0.0, goto_deg_s: float = 4.0, **options):
        self.port = SimPort(az_deg, alt_deg, goto_deg_s)
        self._top_deg_s = max(self._top_deg_s, 1.5 * goto_deg_s)
        super().__init__(_SimEndpoint(self.port), **options)
