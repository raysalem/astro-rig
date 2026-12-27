"""The mount proves itself after every connection. The camera may be on it while the Sun is down.

Every move the program relies on is made once, small, and measured with the motors' own position counters. That finds a
wrong direction or speed, a motor that is stuck or slips past a stop, and a bad connection. It cannot see play in the
gears or a camera that sags: the alignment photos do that.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Callable
from dataclasses import dataclass

from .runs import Position, _Run, wait_for
from .worker import Cancelled, SessionError

FOLLOW_LIMIT_DEG = 30 / 3600      # distance from the path: a third of a star's trail in a 6 s photo without following
GOTO_LIMIT_DEG = 0.1              # what centring accepts; the SE's motor boards end within 0.05
DRIFT_LIMIT_DEG = 5 / 3600        # after a stop
FOLLOW_DEG_S = 60 / 3600          # four times the sky
FOLLOW_S, SETTLE_S = 7.0, 4.0     # the error counts once the motors have caught up with the path
GOTO_DEG = 5.0
STOP_AFTER_S = 1.2                # into a GoTo of 2.8 s, at full speed
STEPS_S = (8.0,) * 5 + (7.0,) * 3  # about, for the time left: five times following, GoTo, stop, GoTo back
HIGH_DEG, FAR_DEG = 60.0, 200.0   # from here on the GoTo goes down, or back towards the start of the cable


@dataclass(frozen=True)
class Check:
    name: str
    error_deg: float
    limit_deg: float

    @property
    def ok(self) -> bool:
        return self.error_deg <= self.limit_deg            # False for nan too

    def view(self) -> dict:
        return {"name": self.name, "error_deg": self.error_deg, "limit_deg": self.limit_deg, "ok": self.ok}


def apart(a: Position, az: float, alt: float) -> float:
    d_az, d_alt = ((x - y + 180.0) % 360.0 - 180.0 for x, y in ((a.az_deg, az), (a.alt_deg, alt)))
    return math.hypot(d_az * math.cos(math.radians(alt)), d_alt)


class Calibration(_Run):
    def __init__(self, rig, photos):
        super().__init__(rig, photos)
        self._bare = True
        self.checks: list[Check] = []
        self.step = ""
        self._at = (0, 0.0)                      # number of the step, and when it began
        self._then: Callable[[], None] = lambda: None

    def start(self, bare: bool = True, then: Callable[[], None] = lambda: None) -> None:
        """bare: no camera is on the mount, so the Sun does not matter. `then` runs once every check has passed."""
        self._bare, self._then = bare, then
        self.checks, self.step, self._at = [], "Starting", (0, time.monotonic())
        self._launch()

    def _drop(self) -> None:
        self.checks = []

    def _guard(self) -> None:
        then = self._then
        super()._guard()
        if self.state == "done":
            then()

    def _next(self, name: str) -> None:
        self.step, self._at = name, (self._at[0] + 1, time.monotonic())

    def _left_s(self) -> int:
        n, since = self._at
        now = max(0.0, STEPS_S[n - 1] - (time.monotonic() - since)) if n else 0.0
        return round(now + sum(STEPS_S[n:]))

    def view(self) -> dict:
        return {"state": self.state, "message": self.message, "step": self.step if self.running else "",
                "n": self._at[0], "of": len(STEPS_S), "left_s": self._left_s() if self.running else None,
                "checks": [c.view() for c in list(self.checks)]}

    def _work(self, original):
        home = self._here()
        for name, az, alt in (("right", 1, 0), ("left", -1, 0), ("up", 0, 1), ("down", 0, -1), ("both motors", 1, 1)):
            self._follow(f"Following, {name}", az * FOLLOW_DEG_S, alt * FOLLOW_DEG_S)
        here = self._here()
        az = here.az_deg + (-GOTO_DEG if here.travel_deg > FAR_DEG else GOTO_DEG)
        alt = here.alt_deg + (-GOTO_DEG if here.alt_deg > HIGH_DEG else GOTO_DEG)
        self._goto("GoTo, 5\u00b0 each way", az % 360.0, alt)
        self._stop_midway(home)
        self._goto("GoTo, back to the start", home.az_deg, home.alt_deg)
        bad = [c.name for c in self.checks if not c.ok]
        if bad:
            return "failed", f"Outside the limit: {'; '.join(bad)}."
        return "done", ""

    def _here(self) -> Position:
        return wait_for(self.rig.position(), self.cancel_event)

    def _follow(self, name: str, az_deg_s: float, alt_deg_s: float) -> None:
        self._next(name)
        start, began, end, worst = self._here(), None, threading.Event(), 0.0

        def path(ahead_s: float) -> tuple[float, float]:
            nonlocal began
            if began is None:                    # the job may have waited for the motors
                began = time.monotonic()
            t = time.monotonic() - began + ahead_s
            return (start.az_deg + az_deg_s * t) % 360.0, start.alt_deg + alt_deg_s * t
        fut, seen = self.rig.track(path, end, bare=self._bare), 0
        try:
            while (began is None or time.monotonic() - began < FOLLOW_S) and not fut.done():
                if self.cancel_event.wait(0.2):
                    raise Cancelled("Stopped.")
                off = self.rig.off_path()
                if off is not None and began is not None and time.monotonic() - began > SETTLE_S:
                    worst, seen = max(worst, off), seen + 1
        finally:
            end.set()
        try:
            wait_for(fut, self.cancel_event)
        except Cancelled:                        # that is how following ends
            if self.cancel_event.is_set():
                raise
        if not seen:
            raise SessionError(f"{name}: the mount did not say where it was.")
        self._keep(Check(name, worst, FOLLOW_LIMIT_DEG))
        self._stands(name)

    def _goto(self, name: str, az: float, alt: float) -> None:
        self._next(name)
        wait_for(self.rig.goto(az, alt, self.cancel_event, bare=self._bare), self.cancel_event)
        self._keep(Check(name, apart(self._here(), az, alt), GOTO_LIMIT_DEG))
        self._stands(name)

    def _stop_midway(self, home: Position) -> None:
        """The stop that matters most is the one at full speed."""
        self._next("Stopping a GoTo halfway")
        start, end = self._here(), threading.Event()
        fut = self.rig.goto(home.az_deg, home.alt_deg, end, bare=self._bare)
        try:
            if self.cancel_event.wait(STOP_AFTER_S):
                raise Cancelled("Stopped.")
        finally:
            end.set()
        try:
            wait_for(fut, self.cancel_event)
        except Cancelled:                        # that is how it should end
            if self.cancel_event.is_set():
                raise
        here = self._here()
        if apart(here, start.az_deg, start.alt_deg) < 0.1 or apart(here, home.az_deg, home.alt_deg) < 0.1:
            raise SessionError("The GoTo could not be stopped halfway: it had not started, or was already over.")
        self._stands(self.step)

    def _stands(self, name: str) -> None:
        a = self._here()
        if self.cancel_event.wait(0.5):
            raise Cancelled("Stopped.")
        moved = apart(self._here(), a.az_deg, a.alt_deg)
        old = next((c for c in self.checks if c.name == DRIFT), None)
        worst = Check(DRIFT, max(moved, old.error_deg if old else 0.0), DRIFT_LIMIT_DEG)
        self.checks = [*(c for c in self.checks if c is not old), worst]

    def _keep(self, check: Check) -> None:
        self.checks = [*self.checks, check]


DRIFT = "Movement after a stop"
