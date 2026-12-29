"""Mount: position, hold-to-move, GoTo, following a path and stop, safe to use from several threads.

One command is on the wire at a time. Whoever holds the line (`_line`, `_stop`) is `_owner`; a stop
waits for the command in flight only, and everybody else waits for the stop. `_gen` counts stops: a
motion command carries the count from when it was asked for and is not sent if a stop came since.
`_asked_stops` counts only the caller's stops, for the time a jog spends in its own internal stop.
`_claimed` says who may start a motion: a GoTo or track() holds it from the call to the end of its stop, a jog
while it starts, so of two that start together exactly one wins and the other changes nothing.
While `_motion` is set, a missing reply to any command stops the mount before the line is released.
"""
from __future__ import annotations

import atexit
import contextlib
import math
import secrets
import threading
import time
from dataclasses import dataclass, field
from threading import Event
from typing import Callable, Mapping

from . import link as links
from . import protocol as aux
from .link import Endpoint, HandControlLink, Link, MountError
from .protocol import Dev, Packet

USB_ID = (0x067B, 0x23D3)          # Prolific PL2303GL in the NexStar+ hand control
SPEEDS = {"slow": 4, "medium": 6, "fast": 8}       # fixed rates of the motor boards

KEEP_ALIVE_S = 0.6
JOG_MAX_S = 30.0
WATCH_POLL_S = 0.05
LIMIT_POLL_S = 0.1
LIMIT_STALE_S = 1.5                # a jog whose position was not read for this long is stopped
STOP_WARN_S = 4.0                  # a stop not confirmed by then is reported while it goes on
LOOK_AHEAD_S = 0.6                 # next reading, stop and slowing down (70-80 ms per command, measured 2026-12-21)

GOTO_POLL_S = 0.1
GOTO_BASE_S = 30.0                 # time limit = base + distance / the slowest acceptable speed
GOTO_MIN_DEG_S = 1.5
LEG_MAX_DEG = 170.0                # one AUX GoTo; longer ways are split so the direction is never ambiguous
FAST_NEAR_DEG = 2.0                # good enough after GOTO_FAST
SLOW_NEAR_DEG = 0.05               # good enough after GOTO_SLOW
SHORT_S = 2.0                      # "done" but not there for this long = something blocks the mount
ALT_SLACK_DEG = 0.5                # overshoot allowed past floor and ceiling in a GoTo
NOISE_DEG = 0.001                  # smaller changes between two readings are not motion
AZ_SLACK_DEG = 2.0
WRONG_WAY_DEG = 3.0                # a GoTo that leaves the way from start to target by more is stopped
GOTO_STALE_S = 3.0                 # like LIMIT_STALE_S; a GoTo asks more between two positions

TRACK_POLL_S = 1.0
TRACK_PULL_S = 4.0                 # an error is taken out over this long: smooth enough for a photo
TRACK_MAX_DEG_S = 0.1              # 24 times the sky; only straight overhead is faster
TRACK_LOST_DEG = 0.3               # farther off than this and the mount does not do what it is told
TRACK_STEP_DEG_S = 0.2 / 3600      # a smaller change of speed is not sent
TRACK_STALE_S = 10.0               # like GOTO_STALE_S, at a speed that does no harm

# Position changes while nothing was asked to move: more than this is a power cycle, not the arrow keys.
JUMP_DEG = 1.0
TOP_DEG_S = 5.0
IDLE_S, AFTER_STOP_S = 2.0, 6.0    # longest time at TOP_DEG_S that counts as an explanation

GOTO_RUNNING = "A GoTo is running. Press STOP first."
JOG_RUNNING = "An arrow move is running. Release the arrow first."
TRACK_RUNNING = "The mount is following the sky. Press STOP first."
JUMPED = ("the position jumped, was the mount switched off? The cable count restarts at zero when you "
          "connect again: first check that the cables are not wound around the mount")
NO_POWER = ("the hand control answers, but the mount's motors do not. USB alone powers the hand control, so its screen "
            "says nothing about the mount: check the mount's own switch and light, and the hand control's plug in the base")
SWITCH_OFF = "the stop was not confirmed: switch the mount off"


class MountStopped(MountError):
    """The move ended because somebody asked for it (stop or cancel), not because of a fault."""


@dataclass(frozen=True)
class MountStatus:
    az_deg: float
    alt_deg: float
    cable_travel_deg: float        # signed azimuth degrees turned since the connection was made
    moving: bool                   # a move started here is running
    link: str
    firmware: Mapping[str, str]
    activity: str = "idle"         # "idle", "jog", "goto", "track" or "stopping"
    stop_unconfirmed: bool = False # True: tell the user to switch the mount off
    note: str = ""                 # why the last move was stopped
    needs_reconnect: bool = False  # True: the position jumped, only a new Mount may move again
    off_deg: float | None = None   # by the motors' counters: from the path now, or from the target of the last GoTo
    off_kind: str = ""             # "track" or "goto"


@dataclass
class _Motion:
    gen: int
    alt_low: float                 # measured altitude must stay inside these
    alt_high: float
    jog: tuple[int, int, str] | None = None            # az, alt, speed; None = GoTo or track
    press: str = ""                # which button press may keep the jog alive
    ended: str | None = None       # why it was stopped: the first reason counts; "" = somebody asked
    started: float = field(default_factory=time.monotonic)
    alive: float = field(default_factory=time.monotonic)
    checked: float = field(default_factory=time.monotonic)
    kind: str = "goto"             # what to call it when there is no jog
    stale_s: float | None = None   # None: GOTO_STALE_S


def _signed(deg: float) -> float:
    return (deg + 180.0) % 360.0 - 180.0


class Mount:
    """Fits session.ports.MountPort. All methods may be called from any thread.

    on_stop_unconfirmed() runs on its own thread as soon as a first round of stops went
    unanswered, while retries go on. Until a stop is confirmed, stop_unconfirmed stays True, every
    motion is refused and stop() may be called again. Azimuth travel counts from the position at
    connection time; if the position jumps while nothing was asked to move (power cycle), motion is
    refused until a new Mount is made.
    """

    _top_deg_s = TOP_DEG_S

    def __init__(self, endpoint: Endpoint, *, alt_floor: float = -5.0, alt_ceiling: float = 80.0,
                 az_travel: float = 270.0, on_stop_unconfirmed: Callable[[], None] | None = None,
                 log=None):
        if not -90 <= alt_floor < alt_ceiling <= 90 or not 180 <= az_travel <= 360:
            raise ValueError("need -90 <= alt_floor < alt_ceiling <= 90 and 180 <= az_travel <= 360")
        self.alt_floor, self.alt_ceiling, self.az_travel = alt_floor, alt_ceiling, az_travel
        self.on_stop_unconfirmed = on_stop_unconfirmed
        self._endpoint, self._log = endpoint, log
        self._cv = threading.Condition()       # guards the fields below; never held during I/O
        self._owner: int | None = None         # thread that may use the link
        self._waiting: dict[object, bool] = {}     # stops waiting for the line: ticket -> closing
        self._stopping = False
        self._stops_done = 0
        self._deadlines: dict[object, tuple[float, int]] = {}  # running stops: when to report, _stops_done then
        self._gen = 0
        self._asked_stops = 0
        self._claimed = ""                     # "goto", "track", "jog" or ""
        self._motion: _Motion | None = None
        self._unconfirmed = False
        self._closed = False
        self._note = ""                        # why the last move ended, "" if as asked
        self._off: tuple[float | None, str] = None, ""
        self._why = ""                         # why the last stop came
        self._jumped = ""                      # not "": the position is no longer trusted
        self._link: Link | None = None         # line owner only, like the next four
        self._steps: dict[int, int] = {}
        self._read_at: dict[int, float] = {}
        self._explained_s = IDLE_S
        self._travel = 0.0                     # signed azimuth degrees since connection
        self.firmware: dict[str, str] = {}
        try:
            self._read_firmware()
            self._read_position()
        except BaseException:
            self._drop_link()
            raise
        self._wake = Event()                   # set by close()
        self._watchers = [threading.Thread(target=self._run_watch, args=args, name=args[0].__name__, daemon=True)
                          for args in ((self._watch_time, WATCH_POLL_S), (self._watch_limits, LIMIT_POLL_S))]
        self._watchers.append(threading.Thread(target=self._watch_stops, name="_watch_stops", daemon=True))
        for thread in self._watchers:
            thread.start()
        atexit.register(self._at_exit)

    # ---- public ----

    @property
    def stop_unconfirmed(self) -> bool:
        return self._unconfirmed

    def status(self) -> MountStatus:
        """Reads the position only when idle; during a move or a stop it returns the last reading."""
        with self._cv:
            if self._closed:
                raise MountError("the mount connection is closed")
            idle = self._activity() == "idle" and not self._unconfirmed
        if idle:
            with contextlib.suppress(MountStopped):
                self._read_position()
        with self._cv:
            return MountStatus(aux.steps_to_deg(self._steps[Dev.AZM]), self._alt(), self._travel,
                               self._motion is not None or self._stopping, self._endpoint.label,
                               dict(self.firmware), self._activity(), self._unconfirmed,
                               self._jumped or self._note, bool(self._jumped), *self._off)

    def _activity(self) -> str:
        if self._stop_pending():
            return "stopping"
        return self._claimed or ("jog" if self._motion else "idle")

    def jog(self, az: int, alt: int, speed: str) -> str:
        """Start a move and return once every motor in it has acknowledged. `az` and `alt` are -1, 0 or
        +1, not both 0; with both set the motors run together. The returned press is what
        keep_alive() needs. The same jog again takes the running one over (the old press no longer
        counts, the 30 s cap goes on); a different one first stops the running one. Refused during
        a GoTo."""
        if az not in (-1, 0, 1) or alt not in (-1, 0, 1) or az == alt == 0 or speed not in SPEEDS:
            raise ValueError(f"no such move: {az!r} {alt!r} {speed!r}")
        wanted, press = (az, alt, speed), secrets.token_hex(4)
        with self._cv:
            m = self._motion
            if m and m.jog == wanted and not self._unconfirmed:
                now = time.monotonic()
                if self._stop_pending() or now - m.alive > KEEP_ALIVE_S:
                    raise MountStopped("a stop is in progress")
                m.press, m.alive = press, now
                return press
        with self._claim("jog") as (asked, gen, running):
            if running and not self._stop("", gen):
                raise MountError(SWITCH_OFF)
            self._start_jog(self._begin(asked), wanted, press)
        return press

    def _start_jog(self, gen: int, wanted: tuple[int, int, str], press: str) -> None:
        d_az, d_alt, speed = wanted
        self._read_position(gen)
        why = self._limit_ahead(d_az, d_alt)
        if why:
            raise MountError(f"cannot move: {why}")
        alt = self._alt()
        motion = _Motion(gen, min(self.alt_floor, alt) - 0.1, max(self.alt_ceiling, alt) + 0.1, wanted, press)
        self._set_motion(motion)               # outside: a refusal here must not stop anything
        with self._stop_on_error(motion):
            # altitude last: the axis that can hit something never runs while azimuth is still to start
            for axis, direction in ((Dev.AZM, d_az), (Dev.ALT, d_alt)):
                if direction:
                    self._ask(aux.move(axis, direction * SPEEDS[speed]), gen=gen)
            self._check_gen(gen)

    def keep_alive(self, press: str | None = None) -> None:
        """Extend the jog that returned `press`; any other press, or none, extends nothing."""
        with self._cv:
            if self._unconfirmed:
                raise MountError(SWITCH_OFF)
            m, now = self._motion, time.monotonic()
            if m and m.jog and press == m.press and now - m.alive <= KEEP_ALIVE_S:    # too late is too late
                m.alive = now

    def goto(self, az_deg: float, alt_deg: float, cancel: Event) -> None:
        if not (math.isfinite(az_deg) and math.isfinite(alt_deg)):
            raise ValueError("azimuth and altitude must be numbers")
        if not self.alt_floor <= alt_deg <= self.alt_ceiling:
            raise MountError(f"altitude {alt_deg:.1f} is outside {self.alt_floor:g} to {self.alt_ceiling:g} degrees")
        with self._claim("goto") as (asked, _, _):
            self._run_goto(self._begin(asked), az_deg, alt_deg, cancel)

    def _run_goto(self, gen: int, az_deg: float, alt_deg: float, cancel: Event) -> None:
        self._read_position(gen)
        if cancel.is_set():
            raise MountStopped("cancelled")
        start, alt = self._travel, self._alt()
        end = self._az_end(az_deg)
        az0 = aux.steps_to_deg(self._steps[Dev.AZM]) - start          # azimuth where travel is 0
        legs = max(1, math.ceil(abs(end - start) / LEG_MAX_DEG))
        until = time.monotonic() + GOTO_BASE_S + max(abs(end - start), abs(alt_deg - alt)) / GOTO_MIN_DEG_S
        motion = _Motion(gen, min(self.alt_floor, alt) - ALT_SLACK_DEG,
                         max(self.alt_ceiling, alt) + ALT_SLACK_DEG)
        self._set_motion(motion)
        with self._stop_on_error(motion):
            for n in range(1, legs + 1):
                self._slew(motion, az0, start + (end - start) * n / legs, alt_deg, True, until, cancel)
            self._slew(motion, az0, end, alt_deg, False, until, cancel)
            d_az, d_alt = _signed(az_deg - aux.steps_to_deg(self._steps[Dev.AZM])), alt_deg - self._alt()
            self._off = math.hypot(d_az * math.cos(math.radians(alt_deg)), d_alt), "goto"
            with self._cv:
                self._check_gen(gen)
                self._motion = None

    def track(self, path: Callable[[float], tuple[float, float]], cancel: Event) -> None:
        """Follow `path` until stop() or cancel (MountStopped) or a fault (MountError). `path(s)` gives the azimuth
        and altitude wanted `s` seconds from now (may be negative). It has to start where the mount is.
        The motors keep turning by themselves between two commands, at the speed of the sky."""
        with self._claim("track") as (asked, _, _):
            self._run_track(self._begin(asked), path, cancel)

    def _run_track(self, gen: int, path: Callable[[float], tuple[float, float]], cancel: Event) -> None:
        self._read_position(gen)
        if cancel.is_set():
            raise MountStopped("cancelled")
        self._track_rates(path)                # says at once what is not possible
        alt = self._alt()
        motion = _Motion(gen, min(self.alt_floor, alt) - 0.1, max(self.alt_ceiling, alt) + 0.1, kind="track",
                         stale_s=TRACK_STALE_S)
        self._set_motion(motion)
        with self._stop_on_error(motion):
            sent: dict[int, float] = {}
            while True:
                for axis, rate in self._track_rates(path).items():
                    if axis not in sent or abs(rate - sent[axis]) > TRACK_STEP_DEG_S:
                        self._ask(aux.guide(axis, rate), gen=gen)
                        sent[axis] = rate
                if cancel.wait(TRACK_POLL_S):
                    raise MountStopped("cancelled")
                travel = self._travel
                self._read_position(gen)
                motion.checked = time.monotonic()
                if self._jumped:
                    raise MountError(self._jumped)
                why = self._outside(motion, self._alt(), self._travel)
                if why is None and abs(self._travel) > self.az_travel and self._travel * (self._travel - travel) > 0:
                    why = f"cable limit, {self.az_travel:g} degrees from the start"
                if why:
                    raise MountError(f"stopped at the {why}")

    def _track_rates(self, path: Callable[[float], tuple[float, float]]) -> dict[int, float]:
        """Speed per axis: that of the path, and a pull towards it."""
        now = time.monotonic()
        (az, alt), (az_next, alt_next) = path(0.0), path(TRACK_POLL_S)
        rates, off = {}, []
        for axis, here, there in ((Dev.AZM, az, az_next), (Dev.ALT, alt, alt_next)):
            speed = _signed(there - here) / TRACK_POLL_S
            if not abs(speed) <= 0.9 * TRACK_MAX_DEG_S:            # also when it is no number
                raise MountError("this is too close to straight overhead to follow")
            wanted = here + speed * (self._read_at[axis] - now)    # when the motor said where it is
            error = _signed(wanted - aux.steps_to_deg(self._steps[axis]))
            off.append(error * (math.cos(math.radians(alt)) if axis == Dev.AZM else 1.0))
            rates[axis] = max(-TRACK_MAX_DEG_S, min(TRACK_MAX_DEG_S, speed + error / TRACK_PULL_S))
        self._off = math.hypot(*off), "track"
        if math.hypot(*off) > TRACK_LOST_DEG:
            raise MountError(f"the mount is {math.hypot(*off):.1f} degrees from where it should be")
        return rates

    def stop(self) -> bool:
        with self._cv:
            self._asked_stops += 1
        return self._stop("")

    def close(self) -> None:
        """Stop, then give the port back. Raises MountError if the stop was not confirmed."""
        with self._cv:
            if self._closed:
                return
            self._asked_stops += 1
        ok = self._stop("", closing=True)
        self._wake.set()
        atexit.unregister(self._at_exit)
        if not ok:
            raise MountError(SWITCH_OFF)

    # ---- the line: one command at a time, stops first ----

    def _stop_pending(self) -> bool:
        return self._stopping or bool(self._waiting)

    @contextlib.contextmanager
    def _line(self):
        me = threading.get_ident()
        try:
            with self._cv:
                while self._owner is not None or self._stop_pending():
                    if self._stop_pending():
                        raise MountStopped("a stop is in progress")
                    self._cv.wait()
                self._owner = me
            yield
        finally:
            self._release(me)

    def _release(self, me: int) -> None:
        with self._cv:
            if self._owner == me:
                self._owner = None
                self._cv.notify_all()

    def _ask(self, packet: Packet, parse: Callable = lambda reply: None, gen: int | None = None):
        """One command and its parsed reply. With `gen`, it is not sent if a stop came since."""
        with self._line():
            self._check_gen(gen)
            if self._closed:
                raise MountError("the mount connection is closed")
            if self._unconfirmed:
                raise MountError(SWITCH_OFF)
            try:
                if self._link is None:
                    self._link = links.open_link(self._endpoint, self._log)
                reply = None
                if self._link.ready():
                    self._check_gen(gen)       # getting in step can take seconds
                    reply = self._link.request(packet, timeout=links.ACK_S)
                if reply is None:
                    why = "the mount did not answer"
                else:
                    value = parse(reply)
                    if packet.cmd == aux.Cmd.GET_POSITION:
                        self._remember(packet.dst, value)
                    return value
            except OSError as e:
                why = f"lost the connection to the mount: {e}"
                if self._motion is None:
                    self._drop_link()          # the next command connects again
            except aux.AuxError as e:
                why = f"unexpected reply from the mount: {e}"
            if self._explained_s == IDLE_S:
                self._explained_s = 0.0        # it may have been off: only the same position is fine
            if self._motion is not None and not self._run_stop(why):
                raise MountError(f"{why}; {SWITCH_OFF}")
            raise MountError(why)

    def _remember(self, axis: int, steps: int) -> None:
        now = time.monotonic()
        with self._cv:
            if axis in self._steps:
                change = aux.delta_deg(self._steps[axis], steps)
                if axis == Dev.AZM:
                    self._travel += change
                usual = JUMP_DEG + self._top_deg_s * min(now - self._read_at[axis], self._explained_s)
                zero = 2 * SLOW_NEAR_DEG
                if self._motion is not None:   # a short power cut in the middle of a move
                    track = self._motion.kind == "track"
                    way = (TRACK_MAX_DEG_S if track else self._top_deg_s) * (now - self._read_at[axis])
                    usual, zero = (TRACK_LOST_DEG if track else JUMP_DEG) + way, zero + way
                # a mount that was just switched on reads exactly 0
                if abs(change) > usual or steps == 0 and abs(change) > zero:
                    self._jumped = JUMPED
            self._steps[axis], self._read_at[axis] = steps, now
            if axis == aux.AXES[-1]:
                self._explained_s = IDLE_S

    def _drop_link(self) -> None:
        link, self._link = self._link, None
        if link is not None:
            with contextlib.suppress(Exception):
                link.close()

    def _check_gen(self, gen: int | None) -> None:
        if gen is not None and gen != self._gen:
            raise MountStopped(self._why or "stopped")

    @contextlib.contextmanager
    def _claim(self, kind: str):
        """The right to start a motion, or MountError without touching the one that has it.
        Yields the caller's stop count, the stop count and the running jog, all from the same moment."""
        with self._cv:
            if self._unconfirmed:              # at once, not after a stop that may hang
                raise MountError(SWITCH_OFF)
            if self._claimed in ("goto", "track") or (self._motion and not self._motion.jog):
                what = self._claimed if self._claimed in ("goto", "track") else self._motion.kind
                raise MountError(TRACK_RUNNING if what == "track" else GOTO_RUNNING)
            if self._claimed or (self._motion and kind != "jog"):
                raise MountError(JOG_RUNNING)
            if self._stop_pending():           # its end would take this claim away again
                raise MountStopped("a stop is in progress")
            self._claimed = kind
            at_entry = self._asked_stops, self._gen, self._motion
            self._claims = mine = object()
        try:
            yield at_entry
        finally:
            with self._cv:
                if self._claims is mine:       # a stop may have given it back already
                    self._claimed = ""

    def _begin(self, asked: int) -> int:
        """The stop count a new motion belongs to; refuses while motion is not allowed.
        `asked` is the count of the caller's stops from when the motion was asked for."""
        with self._cv:
            if asked != self._asked_stops:
                raise MountStopped("stopped")
            if self._closed:
                raise MountError("the mount connection is closed")
            if self._unconfirmed:
                raise MountError(SWITCH_OFF)
            if self._stop_pending():
                raise MountStopped("a stop is in progress")
            return self._gen

    def _set_motion(self, motion: _Motion) -> None:
        with self._cv:
            self._check_gen(motion.gen)
            if self._motion:
                raise MountError(JOG_RUNNING if self._motion.jog else
                                 TRACK_RUNNING if self._motion.kind == "track" else GOTO_RUNNING)
            if self._jumped:                   # seen while reading the start position
                raise MountError(self._jumped)
            if not all(thread.is_alive() for thread in self._watchers):
                raise MountError("the safety watch is not running: connect again")
            self._motion = motion
            self._note = ""
            self._off = None, ""

    # ---- stopping ----

    def _stop(self, why: str, gen: int | None = None, closing: bool = False) -> bool:
        """Confirmed stop of both axes. A stop that runs or ends meanwhile counts for this one, as no
        motion command can have been sent after it. With `gen`: nothing to do if one came since."""
        me = threading.get_ident()
        warn = self._warn_later()              # no new thread here: starting one can take a while
        try:
            with self._cv:
                if gen is not None and gen != self._gen and not self._stop_pending():
                    return not self._unconfirmed
                self._gen += 1                 # from here on no queued motion command is sent
                if self._motion and self._motion.ended is None:
                    self._motion.ended = why   # now: another stop may get the line first
                done = self._stops_done
                ticket = object()
                self._waiting[ticket] = closing
                try:
                    while self._owner is not None and (closing or self._stops_done == done):
                        self._cv.wait()
                    if self._stops_done != done and not closing:
                        return not self._unconfirmed
                    self._owner = me
                finally:
                    self._waiting.pop(ticket, None)
                    self._cv.notify_all()
            return self._run_stop(why, closing)
        finally:
            self._deadlines.pop(warn, None)
            self._release(me)

    def _run_stop(self, why: str, closing: bool = False) -> bool:
        """The caller owns the line."""
        ok = False
        warn = self._warn_later()
        with self._cv:
            self._gen += 1
            self._stopping = True
            if self._motion:                   # a stop after the end keeps the reason of the end
                if self._motion.ended is None:
                    self._motion.ended = why
                self._note = why = self._motion.ended
            self._why = why
        try:
            with links.deferred_interrupt() as pressed:
                link, self._link = self._link, None
                self._link = links.stop_or_reconnect(link, self._endpoint, self._log, self._stop_failed)
                ok = self._link is not None
                if closing or self._closed:
                    self._drop_link()
        finally:
            if not ok:
                self._stop_failed()
            with self._cv:
                self._unconfirmed = not ok
                self._motion = None
                self._stopping = False
                self._stops_done += 1
                # this stop counts for those that waited, though their threads have yet to notice
                self._waiting = {t: c for t, c in self._waiting.items() if c and not closing}
                self._explained_s = AFTER_STOP_S
                self._closed = self._closed or closing
                if self._claimed != "jog":     # over now, even if its thread has yet to notice
                    self._claimed = ""
                self._cv.notify_all()
            self._deadlines.pop(warn, None)
        if pressed:
            raise KeyboardInterrupt
        return ok

    def _warn_later(self) -> object:
        """Have the stop that starts now reported if it is not over in STOP_WARN_S, whatever it hangs on."""
        ticket = object()
        self._deadlines[ticket] = (time.monotonic() + STOP_WARN_S, self._stops_done)
        return ticket

    def _watch_stops(self) -> None:
        while not self._wake.wait(WATCH_POLL_S):
            try:
                for when, done in list(self._deadlines.values()):
                    if time.monotonic() > when:
                        self._stop_failed(done)
            except Exception as e:
                links.note(self._log, f"_watch_stops: {e!r}")

    def _stop_failed(self, done: int | None = None) -> None:
        """With `done`: only if no stop has ended since that count."""
        with self._cv:
            if self._unconfirmed or done not in (None, self._stops_done):
                return
            self._unconfirmed = True
        if self.on_stop_unconfirmed:           # own thread: it must not delay the retries
            with contextlib.suppress(RuntimeError):
                threading.Thread(target=self.on_stop_unconfirmed, name="stop-unconfirmed", daemon=True).start()

    @contextlib.contextmanager
    def _stop_on_error(self, m: _Motion):
        """MountStopped leaves here only for a stop or cancel; a watchdog's stop is a fault."""
        try:
            yield
        except BaseException as e:
            ok = self._stop("" if isinstance(e, MountStopped) else str(e) or type(e).__name__, m.gen)
            fault = isinstance(e, MountStopped) and m.ended
            why = fault or str(e)
            if not ok and isinstance(e, Exception) and SWITCH_OFF not in why:
                raise MountError(f"{why}; {SWITCH_OFF}") from e
            if fault:
                raise MountError(why) from e
            raise

    def _at_exit(self) -> None:
        with contextlib.suppress(MountError):
            self.close()

    # ---- watching a move ----

    def _run_watch(self, watch: Callable[[_Motion], str | None], pause: float) -> None:
        while not self._wake.wait(pause):
            m = self._motion
            if m is None:
                continue
            try:
                try:
                    why = watch(m)
                except MountStopped:
                    continue
                except Exception as e:         # whatever it is, the move is no longer watched
                    why = str(e) or type(e).__name__
                if why:
                    self._stop(why, m.gen)
            except Exception as e:             # the move is still there: the next turn tries again
                links.note(self._log, f"{threading.current_thread().name}: {e!r}")

    def _watch_time(self, m: _Motion) -> str | None:
        if self._jumped:
            return self._jumped
        now = time.monotonic()
        if m.jog is None:
            return "the position could not be checked" if now - m.checked > (m.stale_s or GOTO_STALE_S) else None
        if now - m.alive > KEEP_ALIVE_S:
            return "nobody holds the button any more"
        if now - m.started > JOG_MAX_S:
            return f"moved for {JOG_MAX_S:g} s without a pause"
        if now - m.checked > LIMIT_STALE_S:
            return "the position could not be checked"
        return None

    def _watch_limits(self, m: _Motion) -> str | None:
        why = self._watch_time(m)              # also here, in case the other watcher is gone or stuck
        if why or m.jog is None:
            return why
        travel, alt, before = self._travel, self._alt(), m.checked
        self._read_position(m.gen)
        now = time.monotonic()
        ahead = LOOK_AHEAD_S / max(now - before, 0.01)         # expect the same speed for this long
        d_alt, d_az = self._alt() - alt, self._travel - travel
        m.checked = now
        return self._outside(m, self._alt() + d_alt * ahead, self._travel + d_az * ahead, d_alt, d_az)

    def _outside(self, m: _Motion, alt: float, travel: float, d_alt: float = 0, d_az: float = 0) -> str | None:
        """Why this position is out of bounds. Coming back in from outside is fine."""
        if alt < m.alt_low or (d_alt < -NOISE_DEG and alt < self.alt_floor and m.jog):
            return f"altitude floor {self.alt_floor:g} degrees"
        if alt > m.alt_high or (d_alt > NOISE_DEG and alt > self.alt_ceiling and m.jog):
            return f"altitude ceiling {self.alt_ceiling:g} degrees"
        if m.jog and travel * d_az > 0 and abs(travel) > self.az_travel:
            return f"cable limit, {self.az_travel:g} degrees from the start"
        return None

    def _limit_ahead(self, d_az: int, d_alt: int) -> str | None:
        if d_alt < 0 and self._alt() <= self.alt_floor:
            return f"altitude floor {self.alt_floor:g} degrees"
        if d_alt > 0 and self._alt() >= self.alt_ceiling:
            return f"altitude ceiling {self.alt_ceiling:g} degrees"
        if self._travel * d_az >= self.az_travel:
            return f"cable limit, {self.az_travel:g} degrees from the start"
        return None

    # ---- GoTo ----

    def _az_end(self, az_deg: float) -> float:
        """Travel (from the start position) at which the target is reached with the shortest allowed way."""
        near = self._travel + _signed(az_deg - aux.steps_to_deg(self._steps[Dev.AZM]))
        ways = [t for t in (near - 360, near, near + 360) if abs(t) <= self.az_travel]
        if not ways:
            raise MountError(f"azimuth {az_deg:.1f} is beyond the cable limit; turn the mount back first")
        return min(ways, key=lambda t: abs(t - self._travel))

    def _slew(self, m: _Motion, az0: float, travel: float, alt: float, fast: bool, until: float,
              cancel: Event) -> None:
        """One AUX GoTo of both axes; azimuth is given as travel, `az0` being where travel is 0."""
        targets = {Dev.AZM: aux.deg_to_steps(az0 + travel), Dev.ALT: aux.deg_to_steps(alt)}
        ways = (("azimuth", lambda: self._travel, *sorted((self._travel, travel))),
                ("altitude", self._alt, *sorted((self._alt(), alt))))
        for axis, steps in targets.items():
            if cancel.is_set():
                raise MountStopped("cancelled")
            self._ask(aux.goto(axis, steps, fast), gen=m.gen)
        az_limit = max(self.az_travel, abs(self._travel)) + AZ_SLACK_DEG
        short_since = None
        while True:
            if cancel.wait(GOTO_POLL_S):
                raise MountStopped("cancelled")
            if time.monotonic() > until:
                raise MountError("the GoTo took too long")
            done = [self._ask(aux.slew_done(axis), aux.parse_slew_done, m.gen) for axis in targets]
            self._read_position(m.gen)
            m.checked = time.monotonic()
            why = self._outside(m, self._alt(), self._travel)
            if why is None and abs(self._travel) > az_limit:
                why = f"cable limit, {self.az_travel:g} degrees from the start"
            if why:
                raise MountError(f"stopped at the {why}")
            for name, now, low, high in ways:
                if not low - WRONG_WAY_DEG <= now() <= high + WRONG_WAY_DEG:
                    raise MountError(f"stopped: {name} went the wrong way")
            if not all(done):
                short_since = None
                continue
            off = max(abs(aux.delta_deg(self._steps[axis], steps)) for axis, steps in targets.items())
            if off <= (FAST_NEAR_DEG if fast else SLOW_NEAR_DEG):
                return
            short_since = short_since or time.monotonic()
            if time.monotonic() - short_since > SHORT_S:
                raise MountError(f"the mount stopped {off:.2f} degrees from the target")

    # ---- reading ----

    def _alt(self) -> float:
        return _signed(aux.steps_to_deg(self._steps[Dev.ALT]))

    def _read_position(self, gen: int | None = None) -> None:
        for axis in aux.AXES:
            self._ask(aux.get_position(axis), aux.parse_position, gen)

    def _read_firmware(self) -> None:
        for axis in aux.AXES:
            try:
                self.firmware[axis.name] = self._ask(aux.get_version(axis), aux.parse_version)
            except MountError as e:
                with self._line():
                    alive = isinstance(self._link, HandControlLink) and self._link.resync()
                raise MountError(NO_POWER) from e if alive else e
        with self._line():
            if isinstance(self._link, HandControlLink) and (v := self._link.command(b"V", 2)):
                self.firmware["HC"] = f"{v[0]}.{v[1]:02d}"


def find_mount() -> list[str]:
    """Serial ports of NexStar+ hand controls, by USB id. Opens nothing."""
    from serial.tools import list_ports
    return [p.device for p in list_ports.comports() if (p.vid, p.pid) == USB_ID]


def connect(device: str | None = None, **options) -> Mount:
    """The mount on `device`, or on the only hand control plugged in. `options` as for Mount."""
    if device is None:
        found = find_mount()
        if not found:
            raise MountError("no hand control found: check the USB cable in its mini-USB port")
        if len(found) > 1:
            raise MountError("more than one possible mount: " + ", ".join(found))
        device = found[0]
    try:
        endpoint = links.detect_mode(device, options.get("log"))
    except OSError as e:
        raise MountError(f"cannot open {device}: {e}; close other mount programs") from e
    return Mount(endpoint, **options)
