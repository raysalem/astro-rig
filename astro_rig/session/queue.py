"""The target queue: go to each object in turn and take photos of it for a set time."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .runs import Centring, Fitted, _Run
from .sequence import PhotoSequence
from .worker import Cancelled, SessionError

log = logging.getLogger("astro_rig.session")

MAX_MINUTES, MAX_TARGETS = 600.0, 50
ENDED = ("done", "failed", "skipped")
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
    """Uses the same centring and photo runs as the page, one after the other.

    `begin(start)` runs start(alignment) unless a stop came first or the rig cannot be used; it raises then.
    `page_open` is clear while no page is connected: the mount does not set off when nobody could press STOP.
    """

    def __init__(self, centring: Centring, sequence: PhotoSequence, begin: Callable[[Callable[[Fitted], None]], None],
                 page_open: threading.Event, file: Path):
        super().__init__(centring.rig, centring.photos)
        self._centring, self._sequence, self._begin, self._page_open = centring, sequence, begin, page_open
        self._file = file
        self._edit = threading.RLock()
        self._skip: int | None = None            # id of the target to leave
        self._shooting_since: float | None = None
        self.targets: list[Target] = []
        self._load()

    # -- the list; any thread ---------------------------------------------------------------------

    def add(self, name: str, minutes: float, shutter: str | None) -> None:
        if not 0 < minutes <= MAX_MINUTES:       # also refuses "not a number"
            raise SessionError(f"The time is more than 0 and at most {MAX_MINUTES:.0f} minutes.")
        with self._edit:
            if len(self.targets) >= MAX_TARGETS:
                raise SessionError(f"The queue holds at most {MAX_TARGETS} targets.")
            self.targets.append(Target(max((t.id for t in self.targets), default=0) + 1, name, minutes, shutter))
            self._save()

    def remove(self, tid: int) -> None:
        with self._edit:
            t = self._find(tid)
            if t.state in ("moving", "photos"):
                raise SessionError("This target is being worked on. Skip it instead.")
            self.targets.remove(t)
            self._save()

    def move(self, tid: int, by: int) -> None:
        """One place up (-1) or down (+1) among the targets that wait."""
        with self._edit:
            t = self._find(tid)
            waiting = [x for x in self.targets if x.state == "waiting"]
            if t not in waiting:
                raise SessionError(CHANGED)
            to = waiting.index(t) + by
            if 0 <= to < len(waiting):
                a, b = self.targets.index(t), self.targets.index(waiting[to])
                self.targets[a], self.targets[b] = self.targets[b], self.targets[a]
                self._save()

    def again(self, tid: int) -> None:
        """An ended target waits once more, from the start."""
        with self._edit:
            t = self._find(tid)
            if t.state not in ENDED:
                raise SessionError("This target has not ended yet.")
            t.state, t.reason, t.spent_s, t.taken = "waiting", "", 0.0, 0
            self._save()

    def clear_ended(self) -> None:
        with self._edit:
            self.targets = [t for t in self.targets if t.state not in ENDED]
            self._save()

    @property
    def waiting(self) -> bool:
        return any(t.state == "waiting" for t in list(self.targets))

    def _find(self, tid: int) -> Target:
        for t in self.targets:
            if t.id == tid:
                return t
        raise SessionError("That target is not in the queue any more.")

    def _load(self) -> None:
        try:
            saved = json.loads(self._file.read_text(encoding="utf-8"))
            self.targets = [Target(n, str(t["name"]), min(float(t["minutes"]), MAX_MINUTES), t.get("shutter"),
                                   spent_s=float(t.get("spent_s", 0)), taken=int(t.get("taken", 0)))
                            for n, t in enumerate(saved, 1) if float(t["minutes"]) > 0]
        except FileNotFoundError:
            pass
        except Exception as exc:
            log.warning("the saved queue could not be read: %s", exc)

    def _save(self) -> None:
        """What still has to be done, for the next start of the program. Never a reason to stop."""
        keep = [{"name": t.name, "minutes": t.minutes, "shutter": t.shutter, "spent_s": t.spent_s, "taken": t.taken}
                for t in self.targets if t.state not in ENDED]
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            fresh = self._file.with_suffix(".new")
            fresh.write_text(json.dumps(keep, indent=1), encoding="utf-8")
            fresh.replace(self._file)
        except OSError as exc:
            log.warning("the queue could not be saved: %s", exc)

    # -- the run ----------------------------------------------------------------------------------

    def start(self) -> None:
        self._skip = None
        self._launch()

    def skip(self) -> None:
        """Leave the current target and go on with the next one."""
        with self._edit:
            t = next((t for t in self.targets if t.state in ("moving", "photos")), None)
            if not self.running or t is None:
                raise SessionError("No target is being worked on.")
            self._skip = t.id
        self._centring.cancel()
        self._sequence.cancel()

    def view(self) -> dict:
        since = self._shooting_since
        now_s = time.monotonic() - since if since is not None else 0.0
        rows = []
        for t in list(self.targets):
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
                t.state, t.reason = "moving", ""
            state, reason = "waiting", ""        # after a stop it waits, and goes on from where it was
            try:
                self._go(t)
                self._shoot(t)
                state = "done"
            except _Skipped:
                state = "skipped"
            except (Cancelled, QueueStopped):
                raise
            except SessionError as exc:
                state, reason = "failed", str(exc)
            finally:
                with self._edit:
                    t.state, t.reason = state, reason
                    self._save()
            ended[state] += 1
        return "done", ", ".join(f"{n} {what}" for what, n in ended.items() if n)

    def _go(self, t: Target) -> None:
        while True:
            while not self._page_open.wait(0.1):
                self._check(t)
            self._check(t)
            self._begin(lambda fitted: self._centring.start(t.name, fitted))
            self._follow(self._centring, t)
            if self._centring.state == "done":
                return
            if self._centring.state == "failed":
                raise SessionError(self._centring.message)
            # Cancelled, but not by a stop or a skip: the page was closed or loaded again. Once more, then.

    def _shoot(self, t: Target) -> None:
        def start(_fitted: Fitted) -> None:
            self._sequence.start(t.shutter, 0, seconds=t.minutes * 60 - t.spent_s, into=folder_name(t.name))
            self._shooting_since = time.monotonic()
            t.state = "photos"
        self._begin(start)
        try:
            self._follow(self._sequence, t)
        finally:
            with self._edit:
                t.spent_s += time.monotonic() - self._shooting_since
                t.taken += self._sequence.taken
                self._shooting_since, t.state = None, "moving"
        if self._sequence.state != "done":
            raise SessionError(self._sequence.message)

    def _follow(self, run: _Run, t: Target) -> None:
        """Wait until the run has ended and put the camera back. A stop or a skip has cancelled it already."""
        while run.running:
            run.join(0.05)
        self._check(t)

    def _check(self, t: Target) -> None:
        if self.cancel_event.is_set():
            raise Cancelled("Stopped.")
        if self._skip == t.id:
            self._skip = None
            raise _Skipped


def folder_name(name: str) -> str:
    return re.sub(r"[^\w\-]+", "_", name).strip("_") or "target"
