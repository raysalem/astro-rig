"""The photo stack: judges and adds the photos of a sequence on a thread of its own.

Taking photos never waits for this thread, and nothing that goes wrong here reaches the photo sequence: the photos are
on disk before they come here.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from .ports import StackPort
from .runs import Label, Solve, SolvedPoint, name_later
from .storage import PhotoStore
from .worker import Cancelled, SessionError, plain

log = logging.getLogger("astro_rig.session")

PREVIEW_S = 5.0           # while photos wait, a new picture of the stack at most this often
CLOSE_S = 30.0            # adding one photo and writing the files can take this long
MIN_USED = 2              # fewer is no stack
SOLVE_S = 60.0            # nobody waits beside the mount for these, unlike alignment
# Solved.code of a photo that will not solve next time either. After anything else, such as a timeout, it is tried again.
NOT_RECOGNISED = {"cloud", "too_few_stars", "too_small", "no_focal", "no_match", "weak", "bad_photo"}

SolveFile = Callable[[Path, threading.Event], object | None]       # a photo's file -> Solved.solution or None


@dataclass
class Photo:
    """One photo of a sequence. The sequence makes it, the stack fills in the rest."""
    n: int
    id: int                       # in the PhotoStore
    path: Path
    when: datetime                # when the shutter opened
    shot: SimpleNamespace         # what the photo's own data says, without the picture
    raw: Path | None = None       # its RAW file; `path` is the JPEG, for looking, solving and naming
    state: str = ""               # "", waiting, working, used, left_out
    reason: str = ""
    usable: bool = True           # False: no choice can bring it in
    choice: bool | None = None    # the person's: use it, leave it out, or automatic
    labelled: int | None = None
    solution: object | None = field(default=None, repr=False)      # Solved.solution, once somebody needed it
    unsolved: str = ""            # why there is none, after trying

    def view(self) -> dict:
        return {"n": self.n, "id": self.id, "name": self.path.name, "raw": self.raw is not None, "labelled": self.labelled,
                "state": self.state, "reason": self.reason, "usable": self.usable, "choice": self.choice}


def without_picture(shot) -> SimpleNamespace:
    return SimpleNamespace(**{k: getattr(shot, k, None) for k in
                              ("name", "lens", "focal_mm", "fnumber", "exposure_s", "iso", "taken_at")})


@dataclass
class _Stack:
    total: int
    state: str = "running"        # running, finishing, done, failed
    message: str = ""
    problem: str = ""             # what did not work, although the stack goes on: solving,
    unclean: str = ""             # the last pass,
    unsaved: str = ""             # writing the files
    photos: dict[int, Photo] = field(default_factory=dict)
    from_raw: bool | None = None  # the engine takes RAW or JPEG, never both: the first photo decides
    port: StackPort | None = None
    jobs: deque[Callable[[], None]] = field(default_factory=deque)
    ended: bool = False           # no more photos will come
    unfinished: bool = False      # wants a last pass once its jobs are done
    dirty: bool = False           # holds something the files do not
    done: int = 0                 # looked at
    used: int = 0
    left_out: int = 0
    pictures: list[int] = field(default_factory=list)     # PhotoStore ids; the last one counts
    labelled: int | None = None
    files: list[Path] = field(default_factory=list)
    shown_at: float = 0.0

    @property
    def wanted(self) -> bool:
        return self.total >= MIN_USED


class Stacking:
    def __init__(self, photos: PhotoStore, new_stack: Callable[[SolveFile], StackPort] | None, solve: Solve | None,
                 label: Label | None, busy: Callable[[], bool]):
        """`busy`: something more urgent needs the solver, so this waits."""
        self._store, self._new, self._solve, self._label, self._busy = photos, new_stack, solve, label, busy
        self.revision = 0                        # goes up with every change to the photos or the stack
        self._now: _Stack | None = None          # the newest; older ones are only finished
        self._open: list[_Stack] = []            # those that are not released, oldest first
        self._stop_pass = threading.Event()      # ends the last pass that is running
        self._cond = threading.Condition()
        self._closing = threading.Event()
        self._solving = threading.Lock()         # solving uses the whole computer: one at a time
        self._thread = threading.Thread(target=self._run, name="stacking", daemon=True)
        self._thread.start()

    # -- any thread, never slow -------------------------------------------------------------------

    def changed(self) -> None:
        with self._cond:
            self.revision += 1

    def begin(self, total: int) -> _Stack:
        fresh = _Stack(total)
        with self._cond:
            self._now = fresh
            self._open.append(fresh)
            self.revision += 1
            self._stop_pass.set()                # the new photos go first; that pass comes again later
        return fresh

    def add(self, stack: _Stack, photo: Photo) -> None:
        if self._label and self._solve:
            photo.labelled = name_later(self._store, self._label, lambda: self._photo_point(photo))
        with self._cond:
            stack.photos[photo.n] = photo
            if stack.from_raw is None:
                stack.from_raw = photo.raw is not None
            if self._stacks(stack):
                photo.state = "waiting"
                self._put(stack, lambda: self._take(stack, photo))

    def end(self, stack: _Stack) -> None:
        with self._cond:
            stack.ended, stack.unfinished = True, stack.state != "failed"
            self._cond.notify_all()

    def choose(self, n: int, use: bool | None) -> None:
        with self._cond:
            stack = self._now
            if stack is None or not self._stacks(stack):
                raise SessionError("There is no stack to change.")
            photo = stack.photos.get(n)
            if photo is None:
                raise SessionError("That photo is not in this stack.")
            if use and not photo.usable:
                raise SessionError(f"This photo cannot be used: {photo.reason}")
            photo.choice = use
            if stack.state == "done":
                stack.state = "finishing"
            self.revision += 1
            self._put(stack, lambda: self._apply(stack, photo, use))
            self._stop_pass.set()                # it would be out of date

    def _stacks(self, stack: _Stack) -> bool:
        return self._new is not None and stack.wanted and stack.state != "failed"

    def _put(self, stack: _Stack, job: Callable[[], None]) -> None:
        stack.jobs.append(job)
        self._cond.notify_all()

    def view(self) -> dict:
        s = self._now
        if s is None or not s.wanted or self._new is None:
            return {"state": "idle", "message": "", "name": "", "total": 0, "done": 0, "used": 0, "left_out": 0,
                    "photo": None, "labelled": None, "files": [], "raw": False, "revision": self.revision}
        first = next(iter(s.photos.values()), None) if s.photos else None
        older = [o for o in list(self._open) if o is not s]
        waits = any(o.jobs or o.unfinished or not o.ended for o in older)
        message = " ".join(filter(None, [
            s.message, s.problem, s.unclean, s.unsaved, waits and "The stack before this one is finished after it.",
            *(f"The stack before this one: {o.unsaved}" for o in older if o.unsaved)]))
        return {"state": s.state, "message": message, "name": first.path.stem if first else "", "total": s.total,
                "done": s.done, "used": s.used, "left_out": s.left_out, "photo": s.pictures[-1] if s.pictures else None,
                "labelled": s.labelled, "files": [f.name for f in s.files], "raw": bool(s.from_raw),
                "revision": self.revision}

    def cancel(self) -> None:
        """The program is closing: end the solver, start nothing new."""
        self._closing.set()
        with self._cond:
            self._stop_pass.set()
            self._cond.notify_all()

    def close(self, timeout: float = CLOSE_S) -> None:
        self.cancel()
        self._thread.join(timeout)
        if self._thread.is_alive():
            log.warning("The photo stack was not finished. The photos themselves are saved.")

    # -- stacking thread --------------------------------------------------------------------------

    def _run(self) -> None:
        while True:
            with self._cond:
                if self._closing.is_set():
                    break
                busy = self._busy()
                stack, job = (None, None) if busy else self._next()
                if job is None:
                    self._cond.wait(0.5 if busy else None)
                    continue
            try:
                job()
            except Exception as exc:
                self._fail(stack, plain(exc, "stack"))
            self.changed()
        for stack in list(self._open):           # what there is, without the last pass
            if stack.dirty:
                self._try_save(stack)

    def _next(self) -> tuple[_Stack | None, Callable[[], None] | None]:
        """The newest stack goes first and older ones fill the gaps. A last pass takes minutes, so an older stack's
        waits until no more photos are coming."""
        now, older = self._now, [s for s in self._open if s is not self._now]
        for s in filter(None, [now, *older]):
            if s.jobs:
                return s, s.jobs.popleft()
            if s.unfinished and now.ended:
                s.unfinished, self._stop_pass = False, threading.Event()
                stop = self._stop_pass
                return s, lambda: self._finish(s, stop)
            if s is not now and s.ended and not s.unfinished and not s.dirty:
                self._open.remove(s)
                return s, lambda: self._release(s)
        return None, None

    def _fail(self, stack: _Stack, why: str) -> None:
        """The engine is not to be trusted any more: keep what it had, and stop."""
        log.warning("the stack stopped: %s", why)
        if stack.files:
            why += " The stack saved before that is kept."
        elif stack.port is not None and stack.used >= MIN_USED:
            self._try_save(stack)
            why += f" {stack.unsaved}" if stack.unsaved else " What was combined until then is saved."
        with self._cond:
            stack.jobs.clear()
            stack.unfinished = stack.dirty = False
            stack.state, stack.message, stack.unsaved, stack.port = "failed", why, "", None
            for p in stack.photos.values():
                if not stack.files or p.state in ("waiting", "working"):
                    p.state = p.reason = ""

    def _release(self, stack: _Stack) -> None:
        """It holds hundreds of megabytes, and nobody can change it any more."""
        stack.port = None
        self._keep_pictures(stack, 0)
        self._store.drop(stack.labelled)
        for p in stack.photos.values():
            self._store.drop(p.id)
            self._store.drop(p.labelled)

    def _take(self, stack: _Stack, photo: Photo) -> None:
        photo.state, stack.dirty = "working", True
        self.changed()
        if stack.port is None:
            stack.port = self._new(lambda path, cancel: self._solve_file(stack, path, cancel))
        # a photo without the RAW that the others have goes as a JPEG, and the engine leaves it out with a reason
        stack.port.add(photo.n, photo.raw if stack.from_raw and photo.raw else photo.path, self._closing)
        self._judge(stack)
        if not stack.jobs or time.monotonic() - stack.shown_at > PREVIEW_S:
            self._show(stack)

    def _solve_file(self, stack: _Stack, path: Path, cancel: threading.Event | None) -> object | None:
        """For the engine, on the stacking thread. `path` is what it was given; the JPEG is what is solved."""
        photo = next(p for p in list(stack.photos.values()) if path in (p.path, p.raw))
        try:
            return self._solved(photo, cancel or self._closing)[0]
        except Cancelled:
            return None
        except Exception as exc:
            log.warning("photo %s was not solved: %s", path.name, exc)
            stack.problem = plain(exc, "star solving")
            return None

    # -- solving and naming: the stacking thread, or whoever looks at a picture with names --------

    def _solved(self, photo: Photo, cancel: threading.Event) -> tuple[object | None, str]:
        """(where the photo looked, or None; why not). Whoever asks first lets it be solved."""
        with self._solving:
            if photo.solution is not None or photo.unsolved or not self._solve:
                return photo.solution, photo.unsolved
            photo.solution, why, for_good = self._ask(photo.path.read_bytes(), photo.shot, cancel)
            if for_good:
                photo.unsolved = why
            return photo.solution, why

    def _ask(self, jpeg: bytes, shot: SimpleNamespace, cancel: threading.Event) -> tuple[object | None, str, bool]:
        """(solution, why there is none, whether that stays so)."""
        found = self._solve(jpeg, shot, cancel, limit_s=SOLVE_S)
        if found.ok:
            return found.solution, "", True
        if cancel.is_set():
            raise Cancelled("Solving was stopped.")
        return None, found.reason or "No reason given.", found.code in NOT_RECOGNISED

    @staticmethod
    def _point(photo: Photo, jpeg: bytes, solution: object) -> SolvedPoint:
        """For naming, which does not look at the mount angles."""
        return SolvedPoint(0.0, 0.0, photo.when, SimpleNamespace(**{**vars(photo.shot), "jpeg": jpeg}),
                           SimpleNamespace(ok=True, reason="", solution=solution))

    def _photo_point(self, photo: Photo) -> SolvedPoint:
        solution, why = (photo.solution, "") if photo.solution else self._solved(photo, self._closing)
        if solution is None:
            raise SessionError(f"The stars in this photo were not recognised: {why}")
        return self._point(photo, photo.path.read_bytes(), solution)

    def _finished_point(self, first: Photo, picture: bytes, known: object | None) -> SolvedPoint:
        """The stack shows fainter stars than one photo, so its own solution names more."""
        solution = None
        if self._solve:
            try:
                with self._solving:
                    solution, *_ = self._ask(picture, first.shot, self._closing)
            except Cancelled:
                raise
            except Exception as exc:
                log.warning("the stack was not solved: %s", exc)
        solution = solution or known
        if solution is None:
            raise SessionError("The stars in the stack were not recognised.")
        return self._point(first, picture, solution)

    # -- stacking thread --------------------------------------------------------------------------

    def _judge(self, stack: _Stack) -> None:
        verdicts = stack.port.verdicts()
        for n, v in verdicts.items():
            p = stack.photos[n]
            p.state, p.reason = "used" if v.used else "left_out", v.reason
            p.usable = v.usable
            p.solution = p.solution or stack.port.solution(n)
        stack.done, stack.used = len(verdicts), sum(v.used for v in verdicts.values())
        stack.left_out = stack.done - stack.used

    def _apply(self, stack: _Stack, photo: Photo, use: bool | None) -> None:
        stack.dirty = True
        stack.port.choose(photo.n, use, self._closing)
        self._judge(stack)
        if not stack.jobs:
            self._show(stack)
        stack.unfinished = stack.ended

    def _show(self, stack: _Stack, finished: bool = False) -> None:
        picture, known = stack.port.picture(), stack.port.reference_solution
        first = stack.photos.get(stack.port.reference)
        self._store.drop(stack.labelled)
        stack.labelled = None
        if picture is None or first is None:
            self._keep_pictures(stack, 0)
            return
        stack.pictures.append(self._store.add(picture))
        if self._label and finished:
            stack.labelled = name_later(self._store, self._label, lambda: self._finished_point(first, picture, known))
        elif self._label and known is not None:
            stack.labelled = name_later(self._store, self._label, lambda: self._point(first, picture, known))
        stack.shown_at = time.monotonic()
        self._keep_pictures(stack, 2)            # the page may just be loading the one before

    def _keep_pictures(self, stack: _Stack, count: int) -> None:
        while len(stack.pictures) > count:
            self._store.drop(stack.pictures.pop(0))

    def _finish(self, stack: _Stack, stop: threading.Event) -> None:
        if stack.port is not None:
            stack.state, stack.unclean = "finishing", ""
            self.changed()
            try:
                stack.port.finish(stop)
            except Exception as exc:             # hours of photos: what is there is still shown and saved
                log.warning("the last pass failed", exc_info=exc)
                stack.unclean = f"Satellites and planes were not removed. {plain(exc, 'stack')}"
            if stop.is_set():
                stack.unfinished, stack.unclean = True, ""
                return
            self._judge(stack)
            self._show(stack, finished=True)
            self._try_save(stack)
        stack.message = "" if stack.used >= MIN_USED else (
            "None of the photos could be used." if not stack.used else "Only one photo could be used.")
        with self._cond:
            stack.state = "finishing" if stack.jobs else "done"

    def _try_save(self, stack: _Stack) -> None:
        """A full disk is no reason to lose the stack: the next choice, or closing, tries again."""
        try:
            self._save(stack)
            stack.unsaved, stack.dirty = "", False
        except Exception as exc:
            log.warning("the stack was not saved", exc_info=exc)
            stack.unsaved = f"It could not be saved. {plain(exc, 'stack')}"

    def _save(self, stack: _Stack) -> None:
        """Beside the photos. A changed stack replaces its own older files."""
        old, first = stack.files, next(iter(stack.photos.values()), None)
        if stack.port is None or first is None:
            return
        stack.files = stack.port.save(first.path.parent, f"{first.path.stem}-stack") if stack.used >= MIN_USED else []
        for f in old:
            try:
                f.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("an older stack file stays: %s", exc)
