"""The target queue: go to each object in turn and take photos of it for a set time."""
from __future__ import annotations

import contextlib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Callable

from .runs import Centring, Fitted, Following, _Run
from .sequence import PhotoSequence
from .worker import Cancelled, NotThisTarget, SessionError

log = logging.getLogger("astro_rig.session")

MAX_MINUTES, MAX_TARGETS = 600.0, 50
ENDED = ("done", "failed", "skipped")
REOPEN_S = 2.0            # after a page was closed or opened again, before the mount sets off once more
STILL_S = 10.0            # a stop takes about 1.5 s
CHANGED = "That target is not waiting any more."


class QueueStopped(SessionError):
    """Nothing later in the queue can work either."""


class _Skipped(Exception):
    pass


@dataclass
class Target:
    id: int
    name: str
    minutes: float
    shutter: str | None = None    # None: as the camera is set
    state: str = "waiting"        # waiting, moving, photos, done, failed, skipped
    reason: str = ""
    spent_s: float = 0.0          # photo time so far; a stopped target goes on from here
    taken: int = 0


class TargetQueue(_Run):
    """Uses the same runs as the page: centring, then photos while the mount follows the sky. Following ends with the
    target, so nothing turns while the queue waits.

    `begin(start, moves)` runs start(alignment) under the lock of STOP. It raises when a stop came first or the rig
    cannot be used, and gives False when a move has to wait: no page is open, so nobody could press STOP.
    `room(seconds, shutter)` raises when the photos of that time may not fit on the disk.
    `page_stops` counts the stops that only a closed or a second page caused.
    """

    def __init__(self, centring: Centring, following: Following, sequence: PhotoSequence,
                 begin: Callable[[Callable[[Fitted], None], bool], bool], room: Callable[[float, str | None], None],
                 page_open: threading.Event, page_stops: Callable[[], int], file: Path):
        super().__init__(centring.rig, centring.photos)
        self._centring, self._following, self._sequence = centring, following, sequence
        self._begin, self._room, self._page_open = begin, room, page_open
        self._page_stops, self._file = page_stops, file
        self._last_id = 0
        self._edit = threading.Lock()            # never held while a file is written: STOP may wait for it
        self._writing, self._text = threading.Lock(), ""
        self._skip: int | None = None            # id of the target to leave
        self._shooting_since: float | None = None
        self.targets: list[Target] = []
        self._load()

    # -- the list; any thread ---------------------------------------------------------------------

    def add(self, name: str, minutes: float, shutter: str | None) -> None:
        self.add_all([(name, minutes)], shutter)

    def add_all(self, wanted: list[tuple[str, float]], shutter: str | None) -> None:
        """(name, minutes) each. All of them or, when one is refused, none."""
        for name, minutes in wanted:
            if not 0 < minutes <= MAX_MINUTES:   # also refuses "not a number"
                raise SessionError(f"{name}: the time is more than 0 and at most {MAX_MINUTES:.0f} minutes.")
        with self._editing():
            if len(self.targets) + len(wanted) > MAX_TARGETS:
                raise SessionError(f"The queue holds at most {MAX_TARGETS} targets.")
            self.targets += [Target(self._new_id(), name, minutes, shutter) for name, minutes in wanted]

    def remove(self, tid: int) -> None:
        with self._editing():
            t = self._find(tid)
            if t.state in ("moving", "photos"):
                raise SessionError("This target is being worked on. Skip it instead.")
            self.targets.remove(t)

    def move(self, tid: int, by: int) -> None:
        """One place up (-1) or down (+1) among the targets that wait."""
        with self._editing():
            t = self._find(tid)
            waiting = [x for x in self.targets if x.state == "waiting"]
            if t not in waiting:
                raise SessionError(CHANGED)
            to = waiting.index(t) + by
            if 0 <= to < len(waiting):
                a, b = self.targets.index(t), self.targets.index(waiting[to])
                self.targets[a], self.targets[b] = self.targets[b], self.targets[a]

    def again(self, tid: int) -> None:
        """An ended target waits once more, from the start."""
        with self._editing():
            t = self._find(tid)
            if t.state not in ENDED:
                raise SessionError("This target has not ended yet.")
            t.state, t.reason, t.spent_s, t.taken = "waiting", "", 0.0, 0

    def clear_ended(self) -> None:
        with self._editing():
            self.targets = [t for t in self.targets if t.state not in ENDED]

    @property
    def waiting(self) -> bool:
        return any(t.state == "waiting" for t in list(self.targets))

    def _new_id(self) -> int:
        self._last_id += 1                       # never used twice: the page keeps its rows by it
        return self._last_id

    def _find(self, tid: int) -> Target:
        for t in self.targets:
            if t.id == tid:
                return t
        raise SessionError("That target is not in the queue any more.")

    def _load(self) -> None:
        try:
            saved = json.loads(self._file.read_text(encoding="utf-8"))
            self.targets = [Target(self._new_id(), str(t["name"]), min(float(t["minutes"]), MAX_MINUTES), t.get("shutter"),
                                   spent_s=float(t.get("spent_s", 0)), taken=int(t.get("taken", 0)))
                            for t in saved if float(t["minutes"]) > 0]
        except FileNotFoundError:
            pass
        except Exception as exc:
            log.warning("the saved queue could not be read: %s", exc)

    @contextlib.contextmanager
    def _editing(self):
        """Change the list, then save what still has to be done for the next start of the program."""
        with self._edit:
            yield
            self._text = self._left()
        self._write()

    def _left(self) -> str:
        keep = [{"name": t.name, "minutes": t.minutes, "shutter": t.shutter, "spent_s": t.spent_s, "taken": t.taken}
                for t in self.targets if t.state not in ENDED]
        return json.dumps(keep, indent=1)

    def _write(self) -> None:
        """Never a reason to stop."""
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            fresh = self._file.with_suffix(".new")
            with self._writing:                  # whoever comes last writes the newest text
                fresh.write_text(self._text, encoding="utf-8")
                fresh.replace(self._file)
        except OSError as exc:
            log.warning("the queue could not be saved: %s", exc)

    # -- the run ----------------------------------------------------------------------------------

    def start(self) -> None:
        self._launch()

    def skip(self) -> None:
        """Leave the current target and go on with the next one. Under the lock of `begin`."""
        with self._edit:
            t = next((t for t in self.targets if t.state in ("moving", "photos")), None)
            if not self.running or t is None:
                raise SessionError("No target is being worked on.")
            self._skip = t.id
        self._centring.cancel()
        self._sequence.cancel()

    def view(self) -> dict:
        with self._edit:
            return self._view()

    def _view(self) -> dict:
        since = self._shooting_since
        now_s = time.monotonic() - since if since is not None else 0.0
        rows = []
        for t in self.targets:
            here = t.state == "photos"
            spent = min(t.spent_s + (now_s if here else 0.0), t.minutes * 60)
            rows.append({"id": t.id, "name": t.name, "minutes": t.minutes, "shutter": t.shutter, "state": t.state,
                         "reason": t.reason, "spent_s": int(spent),
                         "taken": t.taken + (self._sequence.taken if here else 0)})
        return {"state": self.state, "message": self.message, "targets": rows,
                "waits_for_page": self.running and not self._page_open.is_set()}

    def _work(self, original):
        ended = {"done": 0, "failed": 0, "skipped": 0}
        while True:
            with self._edit:
                if self.cancel_event.is_set():
                    raise Cancelled("Stopped.")
                t = next((t for t in self.targets if t.state == "waiting"), None)
                if t is None:
                    break
                t.state, t.reason, self._skip = "moving", "", None
            state, reason = "waiting", ""        # after a stop it waits, and goes on from where it was
            try:
                self._room(t.minutes * 60 - t.spent_s, t.shutter)
                self._go(t)
                try:
                    self._follow_sky(t)
                    self._shoot(t)
                finally:
                    self._end_following()
                state = "done"
            except _Skipped:
                state = "skipped"
            except NotThisTarget as exc:         # anything else ends the queue, and every target keeps waiting
                state, reason = "failed", str(exc)
            finally:
                with self._editing():
                    t.state, t.reason = state, reason
            ended[state] += 1
        return "done", ", ".join(f"{n} {what}" for what, n in ended.items() if n)

    def _go(self, t: Target) -> None:
        while True:
            while not self._page_open.wait(0.1):
                self._check(t)
            stops = self._page_stops()

            def start(fitted: Fitted) -> None:
                self._check(t)
                self._centring.start(t.name, fitted)
            if not self._begin(start, True):
                continue
            self._wait(self._centring, t)
            if self._centring.state == "done":
                return
            if self._centring.state == "failed":
                self._begin(lambda _fitted: None, False)         # raises when the rig itself is gone
                raise (NotThisTarget if self._centring.only_this_target else QueueStopped)(self._centring.message)
            if self._page_stops() == stops:
                raise QueueStopped(f"The mount stopped on the way to {t.name}.")
            self.cancel_event.wait(REOPEN_S)     # a page was closed or opened again: once more, then

    def _follow_sky(self, t: Target) -> None:
        """Back when the mount follows. No page is needed: it is as slow as the sky and keeps to every limit."""
        if self._following.missing():
            return

        def start(fitted: Fitted) -> None:
            self._check(t)
            self._following.start(t.name, fitted)
        self._begin(start, False)
        while self._following.running and self.rig.off_path() is None:
            time.sleep(0.05)
            self._check(t)
        self._check(t)
        self._check_following()

    def _check_following(self) -> None:
        if self._following.missing() or self._following.running:
            return
        why = self._following.message
        if not self._following.only_this_target:
            raise QueueStopped("Following ended." if why == "Stopped." else why)
        self._begin(lambda _fitted: None, False)                 # raises when the rig itself is gone
        raise NotThisTarget(why)

    def _end_following(self) -> None:
        """Back when the motors stand still. A mount that cannot say so is found by the next look at the rig."""
        if self._following.missing():
            return
        self._following.cancel()
        while self._following.running:
            self._following.join(0.05)
        with contextlib.suppress(Exception):
            self.rig.position().result(STILL_S)  # waits in line behind the move that is being stopped

    def _shoot(self, t: Target) -> None:
        def start(_fitted: Fitted) -> None:
            self._check(t)
            self._sequence.start(t.shutter, 0, seconds=t.minutes * 60 - t.spent_s, into=folder_name(t.name))
            self._shooting_since = time.monotonic()
            t.state = "photos"
        self._begin(start, False)
        try:
            while self._sequence.running:
                self._sequence.join(0.05)
                if not (self._following.missing() or self._following.running):
                    self._sequence.cancel()                      # the stars would be trails
            self._check(t)
            self._check_following()              # also when the last photo was good: the mount must be fit to go on
        finally:
            with self._edit:
                t.spent_s += time.monotonic() - self._shooting_since
                t.taken += self._sequence.taken
                self._shooting_since, t.state = None, "moving"
        if self._sequence.state != "done":
            raise QueueStopped(self._sequence.message)           # camera or disk: this target and the rest wait

    def _wait(self, run: _Run, t: Target) -> None:
        """Wait until the run has ended and put the camera back. A stop or a skip has cancelled it already."""
        while run.running:
            run.join(0.05)
        self._check(t)

    def _check(self, t: Target) -> None:
        if self.cancel_event.is_set():
            raise Cancelled("Stopped.")
        if self._skip == t.id:
            raise _Skipped


def exposure_s(shutter: str | None) -> float:
    try:
        return float(Fraction(shutter or ""))    # "1/250", "0.5", "30"
    except (ValueError, ZeroDivisionError):
        return 0.0


def folder_name(name: str) -> str:
    clean = re.sub(r"[^\w\-]+", "_", name).strip("_") or "target"
    return f"{clean}_" if re.fullmatch(r"con|prn|aux|nul|com\d|lpt\d", clean, re.IGNORECASE) else clean     # no names on Windows
