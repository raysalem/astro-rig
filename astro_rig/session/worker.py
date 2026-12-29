"""One owner thread per device. Everything a device does goes through its queue, except a mount stop."""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from concurrent.futures import Future
from typing import Any, Callable

log = logging.getLogger("astro_rig.session")


class SessionError(Exception):
    """A refusal or failure whose text can be shown to the user as it is."""


class NotThisTarget(SessionError):
    """The object cannot be had now, while the mount and the camera are fine: another one may work."""


class Cancelled(SessionError):
    """The work was stopped before it finished."""


class PartOfShot(SessionError):
    """A photo came without one of its files, or with too many. `files`, (name, bytes) each, are to be saved."""

    def __init__(self, text: str, files):
        super().__init__(text)
        self.files = files


def plain(exc: BaseException, device: str) -> str:
    """The text for the screen. Our parts and the OS write readable messages; anything else is a bug."""
    text = str(exc).strip()
    ours = isinstance(exc, (SessionError, OSError)) or type(exc).__module__.startswith("astro_rig.")
    if ours and text:
        text = text[0].upper() + text[1:]
        return text if text[-1] in ".!?" else text + "."
    log.error("unexpected %s problem", device, exc_info=exc)
    return f"Unexpected {device} problem: {text or type(exc).__name__}. The program's log has the details."


class DeviceWorker:
    """Opens, uses and closes one device on a single thread (the camera's COM objects need that).

    `poll(port)` runs whenever the queue is empty and its time has come; it returns the seconds until
    the next poll. `opened(port)` runs before the state becomes "ready": after opening, and when a lost
    device answers again by itself. A failed poll may recover like that; after lose() only a new
    connection helps.
    """

    def __init__(self, name: str, opener: Callable[[], Any],
                 opened: Callable[[Any], None], poll: Callable[[Any], float]):
        self.name = name
        self.state = "off"                      # off, connecting, ready, lost
        self.port: Any = None
        self._opener, self._opened, self._poll = opener, opened, poll
        self._link_error = self._command_error = ""
        self._queue: deque[tuple[Future, Callable[[Any], Any]]] = deque()
        self._cond = threading.Condition()
        self._closing = self._over = False
        self._next_poll = 0.0
        self._thread = threading.Thread(target=self._run, name=f"{name}-owner", daemon=True)
        self._thread.start()

    @property
    def error(self) -> str:
        return self._link_error or self._command_error

    def connect(self, first: Callable[[], None] = lambda: None) -> Future:
        """Open the device; after a loss, close it and open it again. `first` runs in between, when no
        poll can bring the old connection back any more."""
        with self._cond:
            if self.state in ("connecting", "ready"):
                done: Future = Future()
                done.set_result(None)
                return done
            self.state = "connecting"
        try:
            first()
        finally:
            with self._cond:
                fut = self._put(lambda _port: self._open())
        return fut

    def lose(self, why: str) -> None:
        """This connection is over for good. Any thread."""
        with self._cond:
            if self._over or self.state == "connecting":
                return
            self._over, self.state, self._link_error = True, "lost", why
            waiting = list(self._queue)
            self._queue.clear()
        for fut, _ in waiting:                   # outside the lock: the callbacks take others
            if fut.set_running_or_notify_cancel():
                fut.set_exception(SessionError(why))

    def submit(self, fn: Callable[[Any], Any]) -> Future:
        """Queue fn(port). The future fails with SessionError when the device is not usable."""
        with self._cond:
            if self.state != "ready":
                failed: Future = Future()
                failed.set_exception(SessionError(f"The {self.name} is not connected."))
                return failed
            return self._put(fn)

    def wake(self) -> None:
        """Poll now instead of at the next planned time."""
        with self._cond:
            self._next_poll = 0.0
            self._cond.notify_all()

    def close(self, timeout: float = 5.0) -> None:
        with self._cond:
            self._closing = True
            self._cond.notify_all()
        self._thread.join(timeout)

    # -- owner thread ---------------------------------------------------------------------------

    def _put(self, fn) -> Future:
        fut: Future = Future()
        if self._closing:
            fut.set_exception(SessionError("The program is closing."))
        else:
            self._queue.append((fut, fn))
            self._cond.notify_all()
        return fut

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._closing:
                    wait = None if self.port is None else self._next_poll - time.monotonic()
                    if wait is not None and wait <= 0:
                        break
                    self._cond.wait(wait)
                if self._closing:
                    break
                job = self._queue.popleft() if self._queue else None
            if job:
                self._do(*job)
                job = None       # else the last result, a photo of 75 MB, lives until the next job
            else:
                self._do_poll()
        for fut, _ in self._queue:
            if fut.set_running_or_notify_cancel():
                fut.set_exception(SessionError("The program is closing."))
        self._shut()
        self.state = "off"

    def _do(self, fut: Future, fn) -> None:
        if not fut.set_running_or_notify_cancel():
            return
        try:
            result = fn(self.port)
        except Cancelled as exc:
            fut.set_exception(exc)
        except Exception as exc:
            text = plain(exc, self.name)
            self._command_error = text
            fut.set_exception(exc if isinstance(exc, SessionError) else SessionError(text))
        else:
            self._command_error = ""
            fut.set_result(result)

    def _open(self) -> None:
        self._shut()
        self._over = False
        self._link_error = self._command_error = ""      # an old reason must not hide a new one
        try:
            port = self._opener()
            self.port = port
            self._opened(port)
        except Exception:
            self._shut()
            self.state = "off"
            raise
        self._next_poll = 0.0
        self.state = "ready"

    def _shut(self) -> None:
        port, self.port = self.port, None
        if port is not None:
            try:
                port.close()
            except Exception as exc:
                log.warning("closing the %s failed: %s", self.name, exc)

    def _do_poll(self) -> None:
        wait = 1.0
        try:
            if not self._over:
                wait = self._poll(self.port)
                if self.state == "lost" and not self._over:
                    self._opened(self.port)
        except Exception as exc:
            text = plain(exc, self.name)
            with self._cond:
                if not self._over:
                    self._link_error = text
                    if self.state == "ready":
                        self.state = "lost"
        else:
            with self._cond:
                if not self._over:
                    self._link_error = ""
                    if self.state == "lost":
                        self.state = "ready"
        self._next_poll = time.monotonic() + wait
