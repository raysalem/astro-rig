"""Mount: position, hold-to-move, GoTo and stop, safe to use from several threads.

One command is on the wire at a time. Whoever holds the line (`_line`, `_stop`) is `_owner`; a stop
waits for the command in flight only, and everybody else waits for the stop. `_gen` counts stops: a
motion command carries the count from when it was asked for and is not sent if a stop came since.
While `_motion` is set, a missing reply to any command stops the mount before the line is released.
"""
from __future__ import annotations

import atexit
import contextlib
import math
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
AXES = {"az": Dev.AZM, "alt": Dev.ALT}

KEEP_ALIVE_S = 0.6
JOG_MAX_S = 30.0
WATCH_POLL_S = 0.05
LIMIT_POLL_S = 0.1
LIMIT_STALE_S = 1.5                # a jog whose position was not read for this long is stopped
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

SWITCH_OFF = "the stop was not confirmed: switch the mount off"


class MountStopped(MountError):
    """The move ended because somebody asked for it (stop or cancel), not because of a fault."""


@dataclass(frozen=True)
class MountStatus:
    az_deg: float
    alt_deg: float
    moving: bool                   # a move started here is running
    link: str
    firmware: Mapping[str, str]
    stop_unconfirmed: bool = False # True: tell the user to switch the mount off
    note: str = ""                 # why the last move was stopped


@dataclass
class _Motion:
    gen: int
    alt_low: float                 # measured altitude must stay inside these
    alt_high: float
    jog: tuple[str, int, str] | None = None            # axis, direction, speed; None = GoTo
    started: float = field(default_factory=time.monotonic)
    alive: float = field(default_factory=time.monotonic)
    checked: float = field(default_factory=time.monotonic)


class _NoLog:
    def write(self, text: str) -> None: ...
    def flush(self) -> None: ...


def _signed(deg: float) -> float:
    return (deg + 180.0) % 360.0 - 180.0


class Mount:
    """Fits session.ports.MountPort. All methods may be called from any thread.

    on_stop_unconfirmed() runs on its own thread as soon as a first round of stops went
    unanswered, while retries go on. Until a stop is confirmed, stop_unconfirmed stays True, every
    motion is refused and stop() may be called again. Azimuth travel counts from the position at
    connection time.
    """

    def __init__(self, endpoint: Endpoint, *, alt_floor: float = -5.0, alt_ceiling: float = 80.0,
                 az_travel: float = 270.0, on_stop_unconfirmed: Callable[[], None] | None = None,
                 log=None):
        if not -90 <= alt_floor < alt_ceiling <= 90 or not 180 <= az_travel <= 360:
            raise ValueError("need -90 <= alt_floor < alt_ceiling <= 90 and 180 <= az_travel <= 360")
        self.alt_floor, self.alt_ceiling, self.az_travel = alt_floor, alt_ceiling, az_travel
        self.on_stop_unconfirmed = on_stop_unconfirmed
        self._endpoint, self._log = endpoint, log or _NoLog()
        self._cv = threading.Condition()       # guards the fields below; never held during I/O
        self._owner: int | None = None         # thread that may use the link
        self._stops_waiting = 0
        self._stopping = False
        self._stops_done = 0
        self._gen = 0
        self._motion: _Motion | None = None
        self._unconfirmed = False
        self._closed = False
        self._note = ""
        self._link: Link | None = None         # line owner only, like the next two
        self._steps: dict[int, int] = {}
        self._travel = 0.0                     # signed azimuth degrees since connection
        self.firmware: dict[str, str] = {}
        try:
            self._read_firmware()
            self._read_position()
        except BaseException:
            self._drop_link()
            raise
        self._wake = Event()                   # set by close()
        for watch in (self._watch_time, self._watch_limits):
            threading.Thread(target=self._run_watch, args=(watch,), name=watch.__name__, daemon=True).start()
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
            idle = not (self._motion or self._stop_pending() or self._unconfirmed)
        if idle:
            with contextlib.suppress(MountStopped):
                self._read_position()
        with self._cv:
            return MountStatus(aux.steps_to_deg(self._steps[Dev.AZM]), self._alt(),
                               self._motion is not None or self._stopping, self._endpoint.label,
                               dict(self.firmware), self._unconfirmed, self._note)

    def jog(self, axis: str, direction: int, speed: str) -> None:
        """Start a move and return once the mount has acknowledged it. The same jog again counts as
        keep_alive(); a different one first stops the running one."""
        if axis not in AXES or direction not in (1, -1) or speed not in SPEEDS:
            raise ValueError(f"no such move: {axis!r} {direction!r} {speed!r}")
        wanted = (axis, direction, speed)
        with self._cv:
            running = self._motion
            gen = self._gen
        if running and running.jog is None:
            raise MountError("a GoTo is running")
        if running and running.jog == wanted:
            return self.keep_alive()
        if running:
            if not self._stop("another direction", gen):
                raise MountError(SWITCH_OFF)
        gen = self._begin()
        self._read_position(gen)
        why = self._limit_ahead(axis, direction)
        if why:
            raise MountError(f"cannot move: {why}")
        alt = self._alt()
        motion = _Motion(gen, min(self.alt_floor, alt) - 0.1, max(self.alt_ceiling, alt) + 0.1, wanted)
        with self._stop_on_error(gen):
            self._set_motion(motion)
            self._ask(aux.move(AXES[axis], direction * SPEEDS[speed]), gen=gen)
            self._check_gen(gen)

    def keep_alive(self) -> None:
        with self._cv:
            if self._unconfirmed:
                raise MountError(SWITCH_OFF)
            m, now = self._motion, time.monotonic()
            if m and now - m.alive <= KEEP_ALIVE_S:    # too late is too late
                m.alive = now

    def goto(self, az_deg: float, alt_deg: float, cancel: Event) -> None:
        if not (math.isfinite(az_deg) and math.isfinite(alt_deg)):
            raise ValueError("azimuth and altitude must be numbers")
        if not self.alt_floor <= alt_deg <= self.alt_ceiling:
            raise MountError(f"altitude {alt_deg:.1f} is outside {self.alt_floor:g} to {self.alt_ceiling:g} degrees")
        with self._cv:
            if self._motion:
                raise MountError("the mount is already moving")
        gen = self._begin()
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
        with self._stop_on_error(gen):
            self._set_motion(motion)
            for n in range(1, legs + 1):
                self._slew(motion, az0 + start + (end - start) * n / legs, alt_deg, True, until, cancel)
            self._slew(motion, az_deg, alt_deg, False, until, cancel)
            with self._cv:
                self._check_gen(gen)
                self._motion = None
                self._note = ""

    def stop(self) -> bool:
        return self._stop("stopped")

    def close(self) -> None:
        """Stop, then give the port back. Raises MountError if the stop was not confirmed."""
        with self._cv:
            if self._closed:
                return
        ok = self._stop("closed", closing=True)
        self._wake.set()
        atexit.unregister(self._at_exit)
        if not ok:
            raise MountError(SWITCH_OFF)

    # ---- the line: one command at a time, stops first ----

    def _stop_pending(self) -> bool:
        return self._stopping or self._stops_waiting > 0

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
            if self._motion is not None and not self._run_stop(why):
                raise MountError(f"{why}; {SWITCH_OFF}")
            raise MountError(why)

    def _remember(self, axis: int, steps: int) -> None:
        with self._cv:
            if axis == Dev.AZM and axis in self._steps:
                self._travel += aux.delta_deg(self._steps[axis], steps)
            self._steps[axis] = steps

    def _drop_link(self) -> None:
        link, self._link = self._link, None
        if link is not None:
            with contextlib.suppress(Exception):
                link.close()

    def _check_gen(self, gen: int | None) -> None:
        if gen is not None and gen != self._gen:
            raise MountStopped(self._note or "stopped")

    def _begin(self) -> int:
        """The stop count a new motion belongs to; refuses while motion is not allowed."""
        with self._cv:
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
                raise MountError("the mount is already moving")
            self._motion = motion

    # ---- stopping ----

    def _stop(self, why: str, gen: int | None = None, closing: bool = False) -> bool:
        """Confirmed stop of both axes. A stop that runs or ends meanwhile counts for this one, as no
        motion command can have been sent after it. With `gen`: nothing to do if one came since."""
        me = threading.get_ident()
        try:
            with self._cv:
                if gen is not None and gen != self._gen and not self._stop_pending():
                    return not self._unconfirmed
                self._gen += 1                 # from here on no queued motion command is sent
                done = self._stops_done
                self._stops_waiting += 1
                try:
                    while self._owner is not None and (closing or self._stops_done == done):
                        self._cv.wait()
                    if self._stops_done != done and not closing:
                        return not self._unconfirmed
                    self._owner = me
                finally:
                    self._stops_waiting -= 1
                    self._cv.notify_all()
            return self._run_stop(why, closing)
        finally:
            self._release(me)

    def _run_stop(self, why: str, closing: bool = False) -> bool:
        """The caller owns the line."""
        ok = False
        with self._cv:
            self._gen += 1
            self._stopping = True
            self._note = why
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
                self._closed = self._closed or closing
                self._cv.notify_all()
        if pressed:
            raise KeyboardInterrupt
        return ok

    def _stop_failed(self) -> None:
        with self._cv:
            if self._unconfirmed:
                return
            self._unconfirmed = True
        if self.on_stop_unconfirmed:           # own thread: it must not delay the retries
            threading.Thread(target=self.on_stop_unconfirmed, name="stop-unconfirmed", daemon=True).start()

    @contextlib.contextmanager
    def _stop_on_error(self, gen: int):
        try:
            yield
        except BaseException as e:
            ok = self._stop(str(e) or type(e).__name__, gen)
            if not ok and isinstance(e, Exception) and SWITCH_OFF not in str(e):
                raise MountError(f"{e}; {SWITCH_OFF}") from e
            raise

    def _at_exit(self) -> None:
        with contextlib.suppress(MountError):
            self.close()

    # ---- watching a jog ----

    def _run_watch(self, watch: Callable[[_Motion], str | None]) -> None:
        pause = WATCH_POLL_S if watch == self._watch_time else LIMIT_POLL_S
        while not self._wake.wait(pause):
            m = self._motion
            if m is None or m.jog is None:
                continue
            try:
                why = watch(m)
            except MountStopped:
                continue
            except Exception as e:             # whatever it is, the jog is no longer watched
                why = str(e) or type(e).__name__
            if why:
                self._stop(why, m.gen)

    def _watch_time(self, m: _Motion) -> str | None:
        now = time.monotonic()
        if now - m.alive > KEEP_ALIVE_S:
            return "nobody holds the button any more"
        if now - m.started > JOG_MAX_S:
            return f"moved for {JOG_MAX_S:g} s without a pause"
        if now - m.checked > LIMIT_STALE_S:
            return "the position could not be checked"
        return None

    def _watch_limits(self, m: _Motion) -> str | None:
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

    def _limit_ahead(self, axis: str, direction: int) -> str | None:
        if axis == "alt" and direction < 0 and self._alt() <= self.alt_floor:
            return f"altitude floor {self.alt_floor:g} degrees"
        if axis == "alt" and direction > 0 and self._alt() >= self.alt_ceiling:
            return f"altitude ceiling {self.alt_ceiling:g} degrees"
        if axis == "az" and self._travel * direction >= self.az_travel:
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

    def _slew(self, m: _Motion, az: float, alt: float, fast: bool, until: float, cancel: Event) -> None:
        targets = {Dev.AZM: aux.deg_to_steps(az), Dev.ALT: aux.deg_to_steps(alt)}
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
            why = self._outside(m, self._alt(), self._travel)
            if why is None and abs(self._travel) > az_limit:
                why = f"cable limit, {self.az_travel:g} degrees from the start"
            if why:
                raise MountError(f"stopped at the {why}")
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
            self.firmware[axis.name] = self._ask(aux.get_version(axis), aux.parse_version)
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
        endpoint = links.detect_mode(device, options.get("log") or _NoLog())
    except OSError as e:
        raise MountError(f"cannot open {device}: {e}; close other mount programs") from e
    return Mount(endpoint, **options)
