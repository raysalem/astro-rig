"""The fake hand control of fake_aux.py plus GoTo, for testing astro_rig.mount. Localhost only."""
from __future__ import annotations

import math

from spikes import auxproto as aux
from spikes.auxproto import Cmd, Packet
from tests.fake_aux import FakeHandControl


class FakeGotoControl(FakeHandControl):
    """`stuck_at`: GoTos report done after that many degrees. `deaf`: hears nothing, answers nothing."""

    def __init__(self, az=10.0, alt=20.0, goto_deg_s=60.0, stuck_at=None, **kw):
        self.target = {}
        self.goto_deg_s, self.stuck_at, self.deaf = goto_deg_s, stuck_at, False
        super().__init__(**kw)
        self.place(az, alt)

    def place(self, az, alt):
        with self.lock:
            for ax, deg in zip(aux.AXES, (az, alt)):
                self.pos[ax] = aux.deg_to_steps(deg)

    def _advance(self):
        before = dict(self.pos)
        super()._advance()
        for ax, target in list(self.target.items()):
            left, went = aux.delta_deg(before[ax], target), aux.delta_deg(before[ax], self.pos[ax])
            if abs(went) >= abs(left) or left * went < 0:
                self.pos[ax], self.speed[ax] = target, 0.0
                del self.target[ax]

    def _apply(self, p: Packet):
        if self.deaf:
            self.mute = True
            return Packet(p.dst, p.src, p.cmd, b"")
        if p.cmd in (Cmd.GOTO_FAST, Cmd.GOTO_SLOW):
            with self.lock:
                self._advance()
                left = aux.delta_deg(self.pos[p.dst], p.value)
                if self.stuck_at is not None:
                    left = math.copysign(min(abs(left), self.stuck_at), left)
                self.target[p.dst] = (self.pos[p.dst] + round(left * aux.STEPS_PER_REV / 360)) % aux.STEPS_PER_REV
                self.speed[p.dst] = math.copysign(self.goto_deg_s, left)
            return Packet(p.dst, p.src, p.cmd, b"")
        if p.cmd == Cmd.SLEW_DONE:
            with self.lock:
                self._advance()
                return Packet(p.dst, p.src, p.cmd, b"\x00" if p.dst in self.target else b"\xff")
        if p.cmd in (Cmd.MOVE_POS, Cmd.MOVE_NEG) and not self.ignore_stop:
            with self.lock:
                self._advance()
                self.target.pop(p.dst, None)
        return super()._apply(p)
