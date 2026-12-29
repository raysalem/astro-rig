"""Alignment and centring. Both work through the few calls of `Rig`, never with a device."""
from __future__ import annotations

import logging
import math
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Callable, Mapping, NamedTuple, Protocol, Sequence

from .awake import awake
from .place import Clock
from .ports import DustFound, Shot, Solved
from .storage import PhotoStore
from .worker import Cancelled, NotThisTarget, SessionError, plain

log = logging.getLogger("astro_rig.session")

MIN_SOLVED = 3
CENTRED_DEG, CENTRE_TRIES = 0.1, 3
NEAR_DEG = 0.5            # seen this close before the last correction: a check photo that cannot be solved ends the run well
ALIGN_LIMIT_DEG = 0.3     # rms of the alignment photos; 0.1 on the first real night
SHARP_EVERY_S = 60.0      # the longest sharp exposure changes while the sky turns
LOST_DEG = 5.0            # farther off than this is no pointing error: the mount was turned
FOLLOW_AGAIN_S = 60.0      # a lost reply after this long of following is no reason to lose the night: start again
# What the mount says when it can follow this object no longer, although nothing is wrong with it.
ONLY_HERE = ("altitude floor", "altitude ceiling", "cable limit", "overhead")
LOST_REPLY = ("did not answer", "connection to the mount", "unexpected reply")
# Solved.code of a photo that will not solve next time either. After anything else, such as a timeout, it is tried again.
NOT_RECOGNISED = {"cloud", "too_few_stars", "too_small", "no_focal", "no_match", "weak", "bad_photo"}
LOW_MIN, LOW_MAX, LOW_UNKNOWN = 30.0, 65.0, 50.0       # degrees up: the lowest alignment photo
ALIGN_SIZE = "S"          # 4752x3168 solves as well as 61 MP and downloads in 0.2 s


def lowest_for(focal_mm: float | None) -> float:
    """How high the lowest alignment photo should be: the frame of an upright camera starts 10 degrees up."""
    if not focal_mm or focal_mm <= 0:
        return LOW_UNKNOWN
    return float(round(min(LOW_MAX, max(LOW_MIN, 10.0 + math.degrees(math.atan(18.0 / focal_mm))))))


class Position(NamedTuple):
    """Mount angles, and how far the cable is turned (signed azimuth degrees since connecting)."""
    az_deg: float
    alt_deg: float
    travel_deg: float


Path = Callable[[float], tuple[float, float]]    # seconds from now -> mount angles


class Rig(Protocol):
    # bare: no camera is on the mount, so the Sun does not matter
    def goto(self, az_deg: float, alt_deg: float, cancel: threading.Event, bare: bool = False) -> Future: ...
    def track(self, path: Path, cancel: threading.Event, bare: bool = False) -> Future: ...    # ends only by a stop or fault
    def distrust(self, why: str) -> None: ...              # the motors did not do what they were told
    def off_path(self) -> float | None: ...                # degrees, while track() runs
    def position(self) -> Future: ...                      # Position
    def shoot(self) -> Future: ...                         # Shot
    def read_settings(self) -> Future: ...
    def apply_settings(self, changes: Mapping[str, str]) -> Future: ...


@dataclass(frozen=True)
class SolvedPoint:
    """What the pointing model is fitted from."""
    az_deg: float             # mount angles, read after the mount settled
    alt_deg: float
    when: datetime            # when the shutter opened, with its time zone
    shot: Shot
    solved: Solved | None     # None: not solved yet


class Fitted(Protocol):
    error_deg: float          # typical distance between the model and the photos it was fitted from
    notes: Sequence[str]      # plain words for the screen


Solve = Callable[[bytes, Shot, threading.Event], Solved]        # the event cancels
FitModel = Callable[[Sequence[SolvedPoint]], Fitted]
CheckDust = Callable[[Sequence[bytes | Sequence[bytes]], threading.Event], DustFound]  # one item per place in the sky
                                                                # (its photo or photos); slow; the event set = no longer
                                                                # wanted, asked before each photo
MarkDust = Callable[[bytes, DustFound], bytes]                  # one of them with the spots circled
Label = Callable[[SolvedPoint], bytes]                          # the photo with names drawn in
Plan = Callable[[Position, float], Sequence[tuple[float, float]]]   # mount angles now, the lowest height -> where to take the photos


class Follow(Protocol):
    """How to hold what is in the middle now, from session.sky.Sky.follow."""
    path: Path
    sharp_s: Callable[[], float]     # now; the picture turns while the mount follows: longer exposures smear its corners


StartFollow = Callable[[Position, Fitted], Follow]


class Objects(Protocol):
    """session.sky.Sky: what to point at. All raise SessionError with a reason for the screen."""
    def listing(self, text: str, fitted: Fitted | None) -> list[dict]: ...
    def aim(self, name: str, fitted: Fitted, now: Position, seen: SolvedPoint | None) -> tuple[float, float]: ...
    def off_centre(self, name: str, seen: SolvedPoint) -> float: ...
    def named(self, text: str) -> str | None: ...          # its name in the list, from a name as a person writes it
    def own(self) -> str: ...                              # the user's own objects, as targets.OwnObjects reads them
    def set_own(self, text: str) -> int: ...               # how many there are now


_naming = threading.Lock()                      # one at a time: it is heavy work next to a moving mount


def name_later(photos: PhotoStore, label: Label, point: Callable[[], SolvedPoint]) -> int:
    """The id of the photo with names. They are drawn when somebody looks at it."""
    def draw() -> bytes:
        where = point()                          # may have to solve first, which must not hold up other names
        with _naming:
            return label(where)
    return photos.add_lazy(draw)


def wait_for(fut: Future, cancel: threading.Event) -> Any:
    """The future's result, or Cancelled as soon as cancel is set. Work already running is left to end."""
    while True:
        try:
            return fut.result(0.05)
        except TimeoutError:
            if fut.done():
                return fut.result()         # it ended just now, or failed with a TimeoutError of its own
            if cancel.is_set():
                fut.cancel()
                raise Cancelled("Stopped.") from None


class _Run:
    """A background job with one cancel event; put_back() returns camera settings it changed."""

    def __init__(self, rig: Rig, photos: PhotoStore):
        self.rig, self.photos = rig, photos
        self.state = "idle"       # idle, running, waiting (for the user), done, cancelled, failed
        self.message = ""
        self.settings_error = ""
        self.changed: dict[str, str] = {}        # the user's camera settings that must be put back
        self._forgotten = ""                     # why this run no longer counts, however it ends
        self._end = threading.Lock()             # a run ends or is forgotten, never both at once
        self.cancel_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self.state in ("running", "waiting")

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _launch(self) -> None:
        self.changed = {}
        self.cancel_event = threading.Event()
        with self._end:
            self.message = self.settings_error = self._forgotten = ""
            self.state = "running"
        self._thread = threading.Thread(target=self._awake, name=type(self).__name__, daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        if self.running:
            self.cancel_event.set()

    def forget(self, why: str) -> None:
        """What was measured no longer counts, for example because the mount has a new zero.

        A running one is cancelled. It may be past the last look at the cancel event and only be putting
        camera settings back, so its end looks at `_forgotten` too.
        """
        with self._end:
            running = self.running
            if running:
                self._forgotten = why
            elif self.state != "idle":
                self._drop()
                self.message, self.state = why, "idle"
        if running:
            self.cancel()

    def _drop(self) -> None:
        """Throw the results away."""

    def join(self, timeout: float) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _awake(self) -> None:
        with awake():
            self._guard()

    def _guard(self) -> None:
        """Run, put the settings back, and only then leave the running state."""
        original = self.changed
        try:
            end, message = self._work(original)
        except Cancelled:
            end, message = "cancelled", "Stopped."
        except SessionError as exc:
            end, message = "failed", str(exc)
        except Exception as exc:
            log.exception("%s failed", type(self).__name__)
            end, message = "failed", f"Unexpected problem: {exc or type(exc).__name__}"
        if original:
            try:
                self.rig.apply_settings(original).result(120)
            except Exception as exc:
                values = ", ".join(f"{k} {v}" for k, v in original.items())
                self.settings_error = f"The camera could not be set back to {values}: {exc or 'no answer'}"
        with self._end:
            if self._forgotten:
                self._drop()
                end, message = "cancelled", self._forgotten
            self.message, self.state = message, end

    def _change(self, original: dict[str, str], key: str, value: str, must: bool) -> None:
        """Set one camera setting and note the user's value first, so an error still puts it back.

        A value the camera cannot put into text cannot be put back: it is only overwritten when it must.
        """
        now = wait_for(self.rig.read_settings(), self.cancel_event).get(key)
        if now != value and (now is not None or must):
            if now is not None:
                original[key] = now
            wait_for(self.rig.apply_settings({key: value}), self.cancel_event)

    def _work(self, original: dict[str, str]) -> tuple[str, str]:
        raise NotImplementedError


@dataclass
class _Point:
    n: int
    az_deg: float
    alt_deg: float
    state: str = "waiting"    # waiting, moving, settling, photo, solving, solved, failed, skipped
    reason: str = ""
    photo: int | None = None
    labelled: int | None = None        # the same photo with names
    off_deg: float | None = None       # object to the middle of the photo
    result: SolvedPoint | None = field(default=None, repr=False)

    def view(self) -> dict:
        return {"n": self.n, "az_deg": self.az_deg, "alt_deg": self.alt_deg,
                "state": self.state, "reason": self.reason, "photo": self.photo,
                "labelled": self.labelled, "off_deg": self.off_deg}


class _SkyRun(_Run):
    """A run that goes somewhere, takes a photo and finds out where it looked."""

    def __init__(self, rig: Rig, photos: PhotoStore, solve: Solve | None, label: Label | None, clock: Clock,
                 settle_s: float):
        super().__init__(rig, photos)
        self._solve, self._label, self._clock, self._settle_s = solve, label, clock, settle_s
        self.points: list[_Point] = []

    def _small_jpeg(self, original: dict[str, str]) -> None:
        """No RAW here: it takes seconds more and nobody looks at it. First, because a body set to RAW may lock the size."""
        self._change(original, "format", "jpeg", must=False)
        self._change(original, "size", ALIGN_SIZE, must=False)

    def _drop(self) -> None:
        for p in self.points:
            self._drop_photo(p)
        self.points = []

    def _drop_photo(self, p: _Point) -> None:
        self.photos.drop(p.photo)
        self.photos.drop(p.labelled)

    def _observe(self, p: _Point) -> SolvedPoint:
        """Go, settle, photo, solve. Raises SessionError; the point then says what went wrong."""
        return self._solved(p, self._take(p))

    def _take(self, p: _Point) -> tuple[SolvedPoint, Future]:
        """Go, settle, photo, and start solving: the photo, not solved yet, and the answer to wait for."""
        cancel = self.cancel_event
        self._drop_photo(p)
        p.reason, p.photo, p.labelled, p.result = "", None, None, None
        try:
            p.state = "moving"
            wait_for(self.rig.goto(p.az_deg, p.alt_deg, cancel), cancel)
            p.state = "settling"
            if cancel.wait(self._settle_s):
                raise Cancelled("Stopped.")
            az, alt, _ = wait_for(self.rig.position(), cancel)
            p.state = "photo"
            when = self._clock()
            shot = wait_for(self.rig.shoot(), cancel)
            p.photo = self.photos.add(shot.jpeg)
            p.state = "solving"
            return SolvedPoint(az, alt, when, shot, None), self._solve_aside(shot, cancel)
        except Exception as exc:
            raise self._went_wrong(p, exc) from exc

    def _solved(self, p: _Point, taken: tuple[SolvedPoint, Future]) -> SolvedPoint:
        photo, answer = taken
        try:
            solved = wait_for(answer, self.cancel_event)
            if not solved.ok:
                kind = NotThisTarget if solved.code in NOT_RECOGNISED - {"no_focal"} else SessionError    # else the solver or the lens data
                raise kind(solved.reason or "The photo could not be solved.")
        except Exception as exc:
            raise self._went_wrong(p, exc) from exc
        p.result = replace(photo, solved=solved)
        p.state = "solved"
        return p.result

    def _went_wrong(self, p: _Point, exc: Exception) -> Exception:
        """Note it at the point; what to raise."""
        if isinstance(exc, Cancelled):
            p.state, p.reason = "failed", "Stopped."
            return exc
        if not isinstance(exc, SessionError):
            log.error("%s point %d", type(self).__name__, p.n, exc_info=exc)
        p.state, p.reason = "failed", str(exc) or type(exc).__name__
        return (NotThisTarget if isinstance(exc, NotThisTarget) else SessionError)(p.reason)

    def _name_things(self, p: _Point) -> None:
        result = p.result
        if self._label:
            p.labelled = name_later(self.photos, self._label, lambda: result)

    def _solve_aside(self, shot: Shot, cancel: threading.Event, solve: Solve | None = None) -> Future:
        """Solve on its own thread, so a slow solver never delays a cancel."""
        fut: Future = Future()
        solve = solve or self._solve

        def work():
            if not fut.set_running_or_notify_cancel():
                return
            try:
                fut.set_result(solve(shot.jpeg, shot, cancel))
            except Exception as exc:
                fut.set_exception(exc)
        threading.Thread(target=work, name="solve", daemon=True).start()
        return fut


@dataclass
class _Dust:
    """What the dust check says about one alignment."""
    state: str = "running"    # running, done, failed
    text: str = ""
    photo: int | None = None  # with the spots circled
    stop: threading.Event = field(default_factory=threading.Event)   # set when this alignment is forgotten


SOLVE_S = 12.0             # about, until the first photo was solved
POINT_S = 28.0             # about, until the first point was timed


class Alignment(_SkyRun):
    def __init__(self, rig: Rig, photos: PhotoStore, solve: Solve | None, fit_model: FitModel | None,
                 label: Label | None, plan: Plan, clock: Clock, blocked: str, settle_s: float,
                 check_dust: CheckDust | None = None, mark_dust: MarkDust | None = None,
                 aligned: Callable[[Fitted], None] = lambda _model: None):
        super().__init__(rig, photos, solve, label, clock, settle_s)
        self._fit, self._plan, self._blocked = fit_model, plan, blocked
        self._low = LOW_UNKNOWN
        self._one_solve = threading.Lock()       # one at a time: solving is heavy work next to a moving mount
        self._choice: str | None = None
        self._times: list[float] = []            # seconds of each finished try
        self._solve_times: list[float] = []
        self._solve_since = 0.0                  # 0: no photo is being solved
        self._since = 0.0                        # start of the current one
        self._cond = threading.Condition()
        self.model: Fitted | None = None
        self._check_dust, self._mark_dust, self._aligned = check_dust, mark_dust, aligned
        self._dust: _Dust | None = None
        self._one_dust = threading.Lock()        # one dust check at a time: a new one waits for the old to stop

    def missing(self) -> str:
        """Why alignment cannot work in this build, or ""."""
        if self._blocked:
            return self._blocked
        if self._solve is None:
            return "Star solving is not in this build yet."
        if self._fit is None:
            return "The pointing model is not in this build yet."
        return ""

    def start(self, low_deg: float = LOW_UNKNOWN) -> None:
        with self._end:
            self._drop()
        self._choice, self._low = None, low_deg
        self._launch()

    def _drop(self) -> None:
        super()._drop()
        self.model = None
        if self._dust:
            self._dust.stop.set()                # one still being worked out stops before its next photo
            self.photos.drop(self._dust.photo)
        self._dust = None

    def stop_dust(self) -> None:
        """The program is closing: a dust check still being worked out stops before its next photo."""
        dust = self._dust
        if dust:
            dust.stop.set()

    def _guard(self) -> None:
        super()._guard()
        model = self.model
        if self.state == "done" and model:
            self._aligned(model)
        if self._check_dust is None:
            return
        with self._end:
            jpegs = [p.result.shot.jpeg for p in self.points if p.result]   # one per point: each after a slew
            if self.state != "done" or len(jpegs) < MIN_SOLVED:
                return                           # or forgotten, or started again meanwhile
            dust = self._dust = _Dust()
        threading.Thread(target=self._look_for_dust, args=(dust, jpegs), name="dust", daemon=True).start()

    def _look_for_dust(self, dust: _Dust, jpegs: list[bytes]) -> None:
        """Beside everything else: nothing waits for it, and the alignment is what it is without it."""
        photo = None
        with self._one_dust:
            if dust.stop.is_set():
                return                           # forgotten while the older one was stopping
            try:
                found = self._check_dust([[jpeg] for jpeg in jpegs], dust.stop)   # each point is a view of its own
                if (found.spots or found.unsure) and self._mark_dust and not dust.stop.is_set():
                    photo = self.photos.add(self._mark_dust(jpegs[0], found))
                state, text = "done", found.text
            except Exception as exc:
                log.warning("the dust check did not work: %s", exc)
                state, text = "failed", f"Dust check did not work: {plain(exc, 'dust check')}"
        with self._end:
            if self._dust is dust:
                dust.text, dust.photo, dust.state = text, photo, state
            else:
                self.photos.drop(photo)

    def answer(self, choice: str) -> None:
        with self._cond:
            if self.state != "waiting":
                raise SessionError("No point is waiting for an answer.")
            self._choice, self.state = choice, "running"
            self._cond.notify_all()

    def cancel(self) -> None:
        super().cancel()
        with self._cond:
            self._cond.notify_all()

    def _left_s(self) -> int:
        """About; from the points so far. Not while it waits for an answer."""
        times, points = list(self._times), list(self.points)
        each = sum(times) / len(times) if times else POINT_S
        left = sum(p.state in ("waiting", "moving", "settling", "photo") for p in points)     # solving goes on beside
        moves = max(0, left - 1) * each + (max(0.0, each - (time.monotonic() - self._since)) if left else 0)
        took, since = list(self._solve_times), self._solve_since
        one = sum(took) / len(took) if took else SOLVE_S
        solves = sum(p.state in ("waiting", "moving", "settling", "photo", "solving") for p in points) * one
        if since:
            solves -= min(one, time.monotonic() - since)
        return round(max(moves + (one if left else 0.0), solves))       # the last photo is solved after the last move

    def view(self) -> dict:
        dust = self._dust
        return {"state": self.state, "message": self.message, "settings_error": self.settings_error,
                "dust": dust and {"state": dust.state, "text": dust.text, "photo": dust.photo},
                "points": [p.view() for p in list(self.points)],
                "error_deg": self.model.error_deg if self.model else None,
                "left_s": self._left_s() if self.state == "running" and self.points else None,
                "notes": list(self.model.notes) if self.model else []}

    def _work(self, original):
        now = wait_for(self.rig.position(), self.cancel_event)
        self._times, self._solve_times, self._since = [], [], time.monotonic()
        self.points = [_Point(i, *target) for i, target in enumerate(self._plan(now, self._low), 1)]
        self._small_jpeg(original)
        solving: list[tuple[_Point, tuple[SolvedPoint, Future]]] = []
        try:
            for point in self.points:            # the mount moves on while the photos before are solved
                while not (taken := self._photo(point)):
                    if self._ask() == "skip":
                        point.state = "skipped"
                        break
                if taken:
                    solving.append((point, taken))
                while solving and solving[0][1][1].done():
                    self._finish(*solving.pop(0))
            while solving:
                self._finish(*solving[0])
                solving.pop(0)
        except Cancelled:
            for point, _ in solving:
                point.state, point.reason = "failed", "Stopped."
            raise
        good = [p.result for p in self.points if p.result]
        if len(good) < MIN_SOLVED:
            return "failed", f"{len(good)} of {len(self.points)} points solved; {MIN_SOLVED} are needed."
        model = self._fit(good)
        if self.cancel_event.is_set():
            raise Cancelled("Stopped.")
        if not model.error_deg <= ALIGN_LIMIT_DEG:
            return "failed", (f"The photos agree only to {model.error_deg:.2f}\u00b0, and the limit is {ALIGN_LIMIT_DEG:g}\u00b0. "
                              "Check that the camera sits tight and nothing pulls on it, then align again.")
        self.model = model
        return "done", ""

    def _ask(self) -> str:
        with self._cond:
            self._choice = None
            if not self.cancel_event.is_set():
                self.state = "waiting"
            self._cond.wait_for(lambda: self._choice or self.cancel_event.is_set())
            self.state = "running"
            if self.cancel_event.is_set():
                raise Cancelled("Stopped.")
            return self._choice

    def _photo(self, p: _Point) -> tuple[SolvedPoint, Future] | None:
        self._since = time.monotonic()
        try:
            return self._take(p)
        except Cancelled:
            raise
        except SessionError:
            return None                          # the point says why
        finally:
            self._times = [*self._times, time.monotonic() - self._since]

    def _finish(self, p: _Point, taken: tuple[SolvedPoint, Future]) -> None:
        """A photo that was not solved is left out; the point says why."""
        try:
            self._solved(p, taken)
        except Cancelled:
            raise
        except SessionError:
            return
        self._name_things(p)

    def _solve_aside(self, shot: Shot, cancel: threading.Event) -> Future:
        solve = self._solve

        def in_turn(jpeg, shot, cancel):
            with self._one_solve:
                if cancel.is_set():
                    raise Cancelled("Stopped.")
                began = self._solve_since = time.monotonic()
                try:
                    return solve(jpeg, shot, cancel)
                finally:
                    self._solve_since = 0.0
                    self._solve_times = [*self._solve_times, time.monotonic() - began]
        return super()._solve_aside(shot, cancel, in_turn)


class Centring(_SkyRun):
    """Go to an object, look where the mount really points, and correct until it is in the middle."""

    def __init__(self, rig: Rig, photos: PhotoStore, solve: Solve | None, label: Label | None, clock: Clock,
                 objects: Objects | None, settle_s: float):
        super().__init__(rig, photos, solve, label, clock, settle_s)
        self._objects = objects
        self.name = ""
        self.only_this_target = False            # why it failed says nothing about the next target
        self._fitted: Fitted | None = None
        self._then: Callable[[], None] = lambda: None

    def start(self, name: str, fitted: Fitted, then: Callable[[], None] = lambda: None) -> None:
        """`then` runs once the object was reached."""
        self._drop()
        self.name, self._fitted, self._then, self.only_this_target = name, fitted, then, False
        self._launch()

    def _guard(self) -> None:
        then = self._then
        super()._guard()
        if self.state == "done":
            then()

    def view(self) -> dict:
        off = self.points[-1].off_deg if self.points else None
        return {"state": self.state, "message": self.message, "settings_error": self.settings_error,
                "name": self.name, "points": [p.view() for p in list(self.points)], "off_deg": off,
                "centred": off is not None and off <= CENTRED_DEG}

    def _work(self, original):
        try:
            return self._centre(original)
        except NotThisTarget:
            self.only_this_target = True
            raise

    def _aim(self, now: Position, seen: SolvedPoint | None) -> tuple[float, float]:
        try:
            return self._objects.aim(self.name, self._fitted, now, seen)
        except SessionError as exc:
            raise NotThisTarget(str(exc)) from exc

    def _centre(self, original):
        self._small_jpeg(original)
        seen, off = None, None
        for n in range(1, CENTRE_TRIES + 1):
            now = wait_for(self.rig.position(), self.cancel_event)
            p = _Point(n, *self._aim(now, seen))
            self.points = [*self.points, p]
            taken = self._take(p)
            try:
                seen = self._solved(p, taken)
            except Cancelled:
                raise
            except SessionError as exc:
                if off is None or off > NEAR_DEG:
                    raise
                log.info("the last check photo was not solved (%s); the one before was near", exc)
                return "done", (f"{self.name} was {off:.2f}\u00b0 off and was corrected. "
                                "The photo to check that could not be solved.")
            p.off_deg = off = self._objects.off_centre(self.name, seen)
            if p.off_deg > LOST_DEG:
                raise SessionError(f"The mount looks {p.off_deg:.0f}\u00b0 away from {self.name}. "
                                   "Was it turned by hand? Align again.")
            if p.off_deg <= CENTRED_DEG:
                break
        self._name_things(p)
        return "done", ""


class Following(_Run):
    """Keeps in the middle what is there when it starts, until STOP. Photos are taken meanwhile."""

    def __init__(self, rig: Rig, photos: PhotoStore, follow: StartFollow | None):
        super().__init__(rig, photos)
        self._follow = follow
        self.name = ""
        self._fitted: Fitted | None = None
        self.sharp_s: float | None = None
        self.only_this_target = False            # why it failed says nothing about another part of the sky

    def missing(self) -> str:
        return "" if self._follow else "Following the sky is not in this build yet."

    def start(self, name: str, fitted: Fitted) -> None:
        self.name, self._fitted, self.sharp_s, self.only_this_target = name, fitted, None, False
        self._launch()

    def _drop(self) -> None:
        self.sharp_s = None

    def view(self) -> dict:
        return {"state": self.state, "message": self.message, "name": self.name, "sharp_s": self.sharp_s}

    def _work(self, original):
        cancel = self.cancel_event
        follow = self._follow(wait_for(self.rig.position(), cancel), self._fitted)
        self.sharp_s = follow.sharp_s()
        next_look = time.monotonic() + SHARP_EVERY_S

        def path(ahead_s: float) -> tuple[float, float]:
            nonlocal next_look
            if time.monotonic() > next_look:
                self.sharp_s, next_look = follow.sharp_s(), time.monotonic() + SHARP_EVERY_S
            return follow.path(ahead_s)
        while True:
            began = time.monotonic()
            try:
                wait_for(self.rig.track(path, cancel), cancel)
            except Cancelled:
                raise
            except SessionError as exc:          # the mount has stopped, and said so
                self.only_this_target = isinstance(exc, NotThisTarget) or any(t in str(exc) for t in ONLY_HERE)
                if "from where it should be" in str(exc):
                    self.rig.distrust("The mount was not where it should be, so it needs a new calibration and alignment.")
                if time.monotonic() - began < FOLLOW_AGAIN_S or not any(t in str(exc) for t in LOST_REPLY):
                    raise
                log.warning("following starts again after: %s", exc)
