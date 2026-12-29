"""The session: owns both devices, stops the mount, and says what is possible right now."""
from __future__ import annotations

import logging
import math
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping

from astro_rig.mount import MountError, MountStopped

from .calibration import FOLLOW_LIMIT_DEG, GOTO_LIMIT_DEG, Calibration
from .defaults import Defaults
from .place import Place, Site
from .ports import CameraPort, MountPort, Shot, StackPort
from .queue import QueueStopped, TargetQueue, exposure_s
from .runs import (LOW_MAX, LOW_MIN, Alignment, Centring, CheckDust, Fitted, FitModel, Following, Label, MarkDust, Objects,
                   Path as MountPath, Plan, Position, Solve, StartFollow, lowest_for)
from .sequence import PhotoSequence
from .stacking import SolveFile, Stacking
from .storage import PhotoStore, SetupFiles, Setups
from .targets import parse_list
from .worker import Cancelled, DeviceWorker, NotThisTarget, PartOfShot, SessionError, plain

log = logging.getLogger("astro_rig.session")

HOLD_TIMEOUT_S = 0.6        # an arrow counts as released after this long without "held"
STOP_ANSWER_S = 4.0         # a stop without an answer for this long counts as not confirmed; 1.5 s is usual
POLL_MOUNT_S = 0.4          # reading both axes takes about 0.16 s through the hand control
CLOSE_WAIT_S = 80           # the longest exposure is 30 s, the same again for noise reduction; then download and put the settings back
SUN_DOWN_ALT_DEG = -1.0     # the whole disc is below the horizon
SPEEDS = ("slow", "medium", "fast")
QUEUE_RUNS = "The queue is running: press STOP to take over."
GOTO_RUNS = "GoTo running: press STOP to take over."
FOLLOWS = "The mount is following the sky. Press STOP first."
NO_WATCHDOG = "The safety watch of this program has ended. Restart the program."
NOT_CALIBRATED = "Calibrate the mount first."
CAMERA_THERE = ("With the camera on, the mount is calibrated only while the Sun is down: enter the site and confirm the time. "
                "Or unplug the camera's USB cable and take it off the mount.")
SUN_AGAIN_S = 60.0          # following looks at the Sun this often
POLL_AGAIN_S = 0.3          # a lost reply is asked for again before the mount counts as lost
CAMERA_OFF = "Attach the camera, then confirm it on this page."
NOT_SOUTH = "Turn the mount with the arrows until the camera faces due {}, then confirm it."
UP_ON_WEDGE = "On the wedge the camera has to point forward, like the tube. Turn it and change that setting."
NOT_LEVEL = "First confirm how the mount stood when it was switched on."
RAW_ONLY = "The camera saves RAW only. Set the file type to RAW + JPEG or JPEG."
JPEG_PHOTO_S, RAW_PHOTO_S = 2.0, 4.0     # from one photo to the next at least, besides the exposure
PIXEL_UM = 3.76             # full-frame sensor with 61 million pixels
SETTINGS = ("shutter", "iso", "fnumber", "wb", "focus", "format", "quality", "size")


@dataclass(frozen=True)
class Parts:
    """The real or simulated parts. None = not in this build. Openers run on the device's own thread.

    open_mount gets a callback to run when a stop the mount made itself was not confirmed.
    """
    open_mount: Callable[[Callable[[], None]], MountPort] | None = None
    open_camera: Callable[[], CameraPort] | None = None
    solve: Solve | None = None
    fit_model: FitModel | None = None
    plan: Plan | None = None
    label: Label | None = None
    # (now, to az, to alt) in mount angles and the model, if aligned -> "" or why the Sun forbids it.
    # Asked before every GoTo.
    sun_check: Callable[[Position, float, float, Fitted | None], str] | None = None
    objects: Objects | None = None
    follow: StartFollow | None = None
    solve_target: Solve | None = None              # the same for the photo after "Go there", when it knows better
    sun_alt: Callable[[Site, datetime], float] | None = None     # the Sun's true altitude
    place: Place | None = None     # None: the site saved in the data folder and the PC clock
    defaults: Defaults | None = None                             # None: kept in the data folder
    calibrate: bool = False        # the mount has to pass Calibration after every connection, before it aligns
    align_blocked: str = ""        # a reason to keep alignment and objects off although their parts are there
    setups: SetupFiles | None = None
    new_stack: Callable[[SolveFile], StackPort] | None = None
    check_dust: CheckDust | None = None
    mark_dust: MarkDust | None = None
    simulated: bool = False
    settle_s: float = 1.0


@dataclass
class _Hold:
    client: object
    press: int                 # the page numbers its presses; a heartbeat of an older one is ignored
    az: int                    # -1, 0 or +1 for each motor
    alt: int
    beat: float
    started: bool = False      # the mount took the jog
    token: str = ""            # the press as the mount calls it


def sharp_stars_s(focal_mm: float | None, fnumber: float | None) -> float | None:
    """Longest exposure on a mount that stands still before stars become visible trails.

    The "NPF rule" (35 x f-number + 30 x pixel size in micrometres) / focal length, for a star on the
    celestial equator, where they move fastest.
    """
    return (35 * fnumber + 30 * PIXEL_UM) / focal_mm if focal_mm and fnumber else None


class Session:
    def __init__(self, parts: Parts, data_dir: Path):
        self.parts = parts
        self.photos = PhotoStore()
        self.setups = Setups(parts.setups)
        self._lock = threading.Condition(threading.RLock())
        self._closed = False
        # stop bookkeeping: every stop gets a number; a motion belongs to the epoch it was asked in
        self._epoch = 0
        self._stop_no = self._confirmed_no = self._failed_no = 0
        self._stops_running: dict[int, float] = {}
        self._stop_reason = ""
        self._hold: _Hold | None = None
        self._keep_alive_queued = False
        self._going = False
        self._gotos = 0            # asked for and not finished
        self._after_goto = False   # until the mount reports idle after the last one
        self._level_ok = False      # the user confirmed how the mount stood when it was switched on
        self._camera_on = False     # the user attached the camera after the calibration
        self._mount_view: dict = {}
        self._camera_view: dict = {}
        self._settings: dict[str, str] = {}
        self._choices: dict[str, list[str]] = {}
        self._lens: dict | None = None
        self._shooting = 0
        self._live_on = False
        self._live: tuple[int, bytes] | None = None
        self._live_no = 0
        self._live_error = ""
        self._next_camera_read = 0.0
        open_mount = parts.open_mount and (lambda: parts.open_mount(self.mount_unconfirmed))
        self.mount = DeviceWorker("mount", self._opener(open_mount, "mount"),
                                  self._mount_opened, self._poll_mount)
        self.camera = DeviceWorker("camera", self._opener(parts.open_camera, "camera"),
                                   self._camera_opened, self._poll_camera)
        self.place = parts.place or Place(data_dir / "site.json")
        self.defaults = parts.defaults or Defaults(data_dir / "defaults.json")
        self.alignment = Alignment(self, self.photos, parts.solve, parts.fit_model, parts.label, parts.plan,
                                   self.place.clock, parts.align_blocked, parts.settle_s,
                                   parts.check_dust, parts.mark_dust,
                                   aligned=lambda m: self.defaults.remember_stood(getattr(m, "stood", None)))
        self.centring = Centring(self, self.photos, parts.solve_target or parts.solve, parts.label, self.place.clock, parts.objects,
                                 parts.settle_s)
        self.calibration = Calibration(self, self.photos)
        self.following = Following(self, self.photos, parts.follow)
        self.stacking = Stacking(self.photos, parts.new_stack, parts.solve, parts.label,
                                 lambda: self.alignment.running or self.centring.running)
        self.sequence = PhotoSequence(self, self.photos, data_dir / "photos", self.place.clock, self.stacking)
        self._page_stops = 0
        self._setup_used = True                  # False: the default camera setup is still to be applied
        self._page_open = threading.Event()
        self._page_open.set()                    # cleared when the page closes
        self.queue = TargetQueue(self.centring, self.following, self.sequence, self._begin_for_queue, self._room_for,
                                 self._page_open, lambda: self._page_stops, data_dir / "queue.json")
        self._watchdog = threading.Thread(target=self._watch_hold, name="hold-watchdog", daemon=True)
        self._watchdog.start()
        self.sun = "unknown"        # "up", "down"
        self._sun_by_clock = "unknown"           # the same, also before the user confirmed the time
        self._look_at_sun = threading.Event()
        if parts.sun_alt:
            threading.Thread(target=self._watch_sun, name="sun", daemon=True).start()

    @staticmethod
    def _opener(opener, name):
        def missing():
            raise SessionError(f"The {name} part is not in this build yet.")
        return opener or missing

    # -- connect and close ------------------------------------------------------------------------

    def connect(self, device: str) -> Future:
        worker = {"mount": self.mount, "camera": self.camera}[device]
        if worker is self.camera and self.calibration.running:
            raise SessionError("The mount is being calibrated. Attach the camera afterwards.")
        if worker is self.camera or worker.port is None:
            return worker.connect()

        def stop_first() -> None:                # never drop a link in motion
            try:
                self.stop("Connecting again").result(STOP_ANSWER_S)
            except TimeoutError:
                pass                             # stays "not confirmed"; opening tries once more
        return worker.connect(stop_first)

    def close(self) -> None:
        """Stop the mount, let a photo in progress end and put the camera's settings back, then let go.

        Safe to call twice.
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._look_at_sun.set()
        self.alignment.stop_dust()
        self.stacking.cancel()
        try:
            if self.stop("The program is closing").result(5) is False:
                log.error("THE MOUNT DID NOT CONFIRM THE STOP. Switch the mount off now.")
        except TimeoutError:
            log.error("THE MOUNT DID NOT ANSWER THE STOP. Switch the mount off now.")
        runs = (self.queue, self.calibration, self.alignment, self.centring, self.following, self.sequence)
        for run in runs:
            run.join(1)
        if any(run.busy for run in runs):
            log.warning("Waiting up to %d s for the photo to end and the camera settings to be put back.", CLOSE_WAIT_S)
        until = time.monotonic() + CLOSE_WAIT_S
        for run in runs:
            run.join(max(0.0, until - time.monotonic()))
            left = run.settings_error or (run.busy and run.changed and
                                          f"The camera was not set back to {run.changed}.")
            if left:
                log.error("%s", left)
        self.camera.close()
        self.mount.close()
        self.stacking.close()

    # -- stop -------------------------------------------------------------------------------------

    def stop(self, reason: str = "", photos: bool = True) -> Future:
        """Stop the mount, alignment, centring, following and (unless photos=False) the photo sequence and the queue.

        Never waits for the queue and may be called from any thread.

        The bookkeeping happens before this returns, so no motion asked for earlier can still start.
        The future gives True (confirmed), False (not confirmed) or None (no mount connected).
        """
        with self._lock:
            self._epoch += 1
            self._hold = None
            self._stop_reason = reason
            port = self.mount.port
            number = self._begin_stop() if port is not None else 0
            unconfirmed = self._failed_no > 0
            if photos:
                self.queue.cancel()              # under the lock: it cannot start another run after this
            else:
                self._page_stops += 1
        self.calibration.cancel()
        self.alignment.cancel()
        self.centring.cancel()
        self.following.cancel()
        if photos:
            self.sequence.cancel()
        fut: Future = Future()
        if port is None:
            fut.set_result(False if unconfirmed else None)
        else:
            threading.Thread(target=lambda: fut.set_result(self._finish_stop(port, number)),
                             name="stop", daemon=True).start()
        return fut

    def page_gone(self, reason: str = "") -> None:
        """No page is connected any more. What a hand or a GoTo moves stops; following goes on, as the photos do: it is
        as slow as the sky, keeps to every limit, and a page that is loaded again must not cost the night."""
        with self._lock:
            if self.following.running and not self._hold:
                return
            self.stop(reason, photos=False)

    def _begin_stop(self) -> int:
        with self._lock:
            self._stop_no += 1
            self._stops_running[self._stop_no] = time.monotonic()
            return self._stop_no

    def _finish_stop(self, port: MountPort, number: int) -> bool:
        try:
            ok = port.stop() is True
        except Exception as exc:
            log.error("stop failed: %s", exc)
            ok = False
        with self._lock:
            self._stops_running.pop(number, None)
            if ok:
                # A confirmed stop also settles older ones that never answered.
                self._stops_running = {n: t for n, t in self._stops_running.items() if n > number}
                self._confirmed_no = max(self._confirmed_no, number)
                if number > self._failed_no:
                    self._failed_no = 0
            elif number > self._confirmed_no:
                self._failed_no = max(self._failed_no, number)
            self._lock.notify_all()
        self.mount.wake()
        return ok

    def mount_unconfirmed(self) -> None:
        """The mount stopped by itself (limit, lost heartbeat) and got no answer: say so and try again."""
        with self._lock:
            self._stop_no += 1
            self._failed_no = self._stop_no
        self.stop("The mount did not confirm a stop.")

    def _stop_inline(self, port: MountPort) -> bool:
        return self._finish_stop(port, self._begin_stop())

    @property
    def stop_unconfirmed(self) -> bool:
        with self._lock:
            late = time.monotonic() - STOP_ANSWER_S
            return self._failed_no > 0 or any(t < late for t in self._stops_running.values())

    # -- motion -----------------------------------------------------------------------------------

    def _move(self, action: Callable[[MountPort], None],
              check: Callable[[MountPort], None] = lambda _port: None) -> Future:
        """Queue a motion that a later stop() always beats, even when both reach the mount together."""
        with self._lock:
            epoch = self._epoch

        def job(port: MountPort) -> None:
            with self._lock:
                self._lock.wait_for(lambda: not self._stops_running, STOP_ANSWER_S)
                if epoch != self._epoch:
                    raise Cancelled("Stopped.")
                if self.stop_unconfirmed:
                    raise SessionError("The last stop was not confirmed. Press STOP again.")
                if not self._watchdog.is_alive():
                    raise SessionError(NO_WATCHDOG)
                if not self._level_ok:
                    raise SessionError(NOT_LEVEL)
            check(port)
            try:
                action(port)
            except Exception as exc:
                self._stop_inline(port)          # it may have started before it failed
                if epoch != self._epoch or isinstance(exc, MountStopped):
                    raise Cancelled("Stopped.") from None
                raise
            if epoch != self._epoch:             # the stop came while the motion was being started
                self._stop_inline(port)
                raise Cancelled("Stopped.")
        return self.mount.submit(job)

    def hold(self, client: object, press: int, az: int, alt: int, speed: str) -> None:
        """Start moving while `client` keeps calling held(). Both motors at once is a diagonal.

        A move asked for while the last one is still stopping starts after that stop is confirmed.
        """
        numbers = all(type(n) is int for n in (press, az, alt))      # True and 1.0 are not directions
        if not numbers or {az, alt} - {-1, 0, 1} or az == alt == 0 or speed not in SPEEDS:
            raise SessionError("Unknown direction or speed.")
        with self._lock:
            if self._hold:
                self.stop("Another arrow was pressed")
            why = self.reasons()["jog"]
            if why:
                raise SessionError(why)
            hold = self._hold = _Hold(client, press, az, alt, time.monotonic())
            self._stop_reason = ""

            def jog(port: MountPort) -> None:
                hold.token = port.jog(az, alt, speed)
            fut = self._move(jog)

        def started(f: Future) -> None:
            with self._lock:
                if f.cancelled() or f.exception():
                    if self._hold is hold:
                        self._hold = None
                else:
                    hold.started = True
        fut.add_done_callback(started)

    def held(self, client: object, press: int) -> None:
        with self._lock:
            hold = self._hold
            if not hold or hold.client is not client or hold.press != press:
                return
            hold.beat = time.monotonic()
            if self._keep_alive_queued:
                return
            self._keep_alive_queued = True

        def job(port: MountPort) -> None:
            with self._lock:
                self._keep_alive_queued = False
                if self._hold is not hold or time.monotonic() - hold.beat > HOLD_TIMEOUT_S:
                    return
            port.keep_alive(hold.token)

        def done(f: Future) -> None:
            with self._lock:
                self._keep_alive_queued = False
        self.mount.submit(job).add_done_callback(done)

    def release(self, client: object, reason: str = "") -> Future | None:
        with self._lock:
            if self._hold and self._hold.client is client:
                return self.stop(reason)
        return None

    def _watch_hold(self) -> None:
        """Ends holds without a heartbeat. Nothing may end this thread, so it survives every error."""
        looked = 0.0
        while not self._closed:
            time.sleep(0.05)
            try:
                with self._lock:
                    if self._hold and time.monotonic() - self._hold.beat > HOLD_TIMEOUT_S:
                        self.stop("The page went quiet, so the mount was stopped.")
                port = self.mount.port
                if self._going and port and time.monotonic() - looked > POLL_MOUNT_S:
                    looked = time.monotonic()    # the owner thread is inside goto(); status() may be read here
                    self._read_mount(port)
            except (MountError, SessionError):
                pass                             # goto() or the next poll reports it
            except Exception:
                log.exception("the hold watchdog goes on after")

    def _watch_sun(self) -> None:
        """On its own thread: the first look loads a lot, and nothing may delay the hold watchdog."""
        while not self._closed:
            self._look_at_sun.clear()
            self._sun_by_clock = self._sun_now()
            self.sun = "unknown" if self.place.missing() else self._sun_by_clock
            self._look_at_sun.wait(30)

    def _sun_now(self) -> str:
        """By the computer's clock, also before the user confirmed the time."""
        place = self.place
        if self.parts.sun_alt and place.site:
            try:
                return "up" if self.parts.sun_alt(place.site, place.clock()) > SUN_DOWN_ALT_DEG else "down"
            except Exception:
                log.exception("the Sun's height could not be found")
        return "unknown"

    def goto(self, az_deg: float, alt_deg: float, cancel: threading.Event, bare: bool = False) -> Future:
        def check(port: MountPort) -> None:
            if bare:
                self._still_bare()
                return
            if self.parts.sun_check is None:
                raise SessionError("The site is not known, so the way cannot be checked against the Sun.")
            why = self.parts.sun_check(self._position(port), az_deg, alt_deg, self.alignment.model)
            if why:
                raise NotThisTarget(why)

        def action(port: MountPort) -> None:
            if cancel.is_set():
                raise Cancelled("Stopped.")
            self._mount_view = {**self._mount_view, "moving": True}
            self._going = True
            try:
                port.goto(az_deg, alt_deg, cancel)
            finally:
                self._going = False

        def done(_f: Future) -> None:
            with self._lock:
                self._gotos -= 1
            self.mount.wake()
        with self._lock:
            if self._hold:                       # the person is steering: never take over from them
                refused: Future = Future()
                refused.set_exception(SessionError("Release the arrow first."))
                return refused
            self._gotos += 1
            self._after_goto = True
            fut = self._move(action, check)
        fut.add_done_callback(done)
        return fut

    def _still_bare(self) -> None:
        """The user said the camera is off. One that answers again by day may be on the mount after all."""
        if self.camera.state == "ready" and not self._sun_is_down():
            raise SessionError(CAMERA_THERE)

    def off_path(self) -> float | None:
        view = self._mount_view
        return view.get("off_deg") if self._going and view.get("off_kind") == "track" else None

    def track(self, path: MountPath, cancel: threading.Event, bare: bool = False) -> Future:
        def check(port: MountPort) -> None:
            if bare:
                self._still_bare()
                return
            if self.parts.sun_check is None:
                raise SessionError("The site is not known, so the Sun cannot be avoided.")
            here = self._position(port)
            why = self.parts.sun_check(here, here.az_deg, here.alt_deg, self.alignment.model)
            if why:
                raise NotThisTarget(why)

        def action(port: MountPort) -> None:
            if cancel.is_set():
                raise Cancelled("Stopped.")
            self._going = True
            next_look = time.monotonic() + SUN_AGAIN_S

            def watched(ahead_s: float) -> tuple[float, float]:
                nonlocal next_look
                az, alt = path(ahead_s)
                if not bare and time.monotonic() > next_look:      # it may have come up since
                    next_look = time.monotonic() + SUN_AGAIN_S
                    here = Position(az, alt, self._mount_view["travel_deg"])
                    why = self.parts.sun_check(here, az, alt, self.alignment.model)
                    if why:
                        raise NotThisTarget(why)
                return az, alt
            try:
                port.track(watched, cancel)
            finally:
                self._going = False
        fut = self._move(action, check)
        fut.add_done_callback(lambda _f: self.mount.wake())
        return fut

    def position(self) -> Future:
        return self.mount.submit(self._position)

    def _position(self, port: MountPort) -> Position:
        view = self._read_mount(port)
        return Position(view["az_deg"], view["alt_deg"], view["travel_deg"])

    def _read_mount(self, port: MountPort) -> dict:
        s = port.status()
        self._mount_view = {"az_deg": s.az_deg, "alt_deg": s.alt_deg, "moving": s.moving,
                            "travel_deg": s.cable_travel_deg,
                            "link": s.link, "firmware": dict(s.firmware),
                            "note": s.note, "off_deg": s.off_deg, "off_kind": s.off_kind,
                            "off_limit_deg": FOLLOW_LIMIT_DEG if s.off_kind == "track" else GOTO_LIMIT_DEG}
        with self._lock:
            if s.activity == "idle" and not self._gotos and not self._stops_running:
                self._after_goto = False
        if s.stop_unconfirmed and not self.stop_unconfirmed:
            self.mount_unconfirmed()
        if s.needs_reconnect:
            self._new_zero()
            why = plain(SessionError(s.note or "The position jumped. Connect again."), "mount")
            self.mount.lose(why)
            raise SessionError(why)
        return self._mount_view

    def _new_zero(self) -> None:
        """The mount may have been switched off and on: its angles and limits count from there."""
        self._level_ok = self._camera_on = False
        self.defaults.south = None
        for run in (self.calibration, self.following, self.centring, self.alignment):
            run.forget("The connection to the mount was new or lost, so it needs a new alignment.")

    def distrust(self, why: str) -> None:
        """The motors did not do what they were told, so nothing that was measured with them counts."""
        self._camera_on = False
        for run in (self.calibration, self.centring, self.alignment):
            run.forget(why)

    def confirm_level(self) -> None:
        """The user says the tube was level when the mount was switched on; motion is allowed from here."""
        if self.mount.state != "ready":
            raise SessionError("Connect the mount first.")
        self.defaults.toward = self.defaults.south = None    # the mount counts from here now
        self._level_ok = True

    def start_setup(self) -> None:
        """One answer for all: the tube stood as it should, the time is right, the camera sits tight and nothing is in the
        way. The mount is calibrated with the camera on and then aligned."""
        with self._lock:
            self._refuse("setup")
            if not self._level_ok:
                self.confirm_level()
            self.confirm_time()
            stops = self._epoch
            self.start_calibration(then=lambda: self._go_on_to_align(stops))

    def _go_on_to_align(self, stops: int) -> None:
        with self._lock:
            if self._epoch != stops or self._closed or not self._page_open.is_set() or self.reasons()["align"]:
                return                           # stopped, nobody watches, or something is left to do: the page says what
            try:
                self.start_alignment()
            except SessionError as exc:
                log.info("the alignment did not follow the calibration: %s", exc)

    def start_calibration(self, then: Callable[[], None] = lambda: None) -> None:
        """With a connected camera it stays on the mount; without one the user says that it is off."""
        with self._lock:
            self._refuse("calibrate")
            self._stop_reason = ""
            self._camera_on = self.camera.state == "ready"
            for run in (self.following, self.centring, self.alignment):
                run.forget("The mount was calibrated again, so it needs a new alignment.")
            self.calibration.start(bare=not self._camera_on, then=then)

    def confirm_camera(self) -> None:
        """The user says the camera is on the mount again and nothing was turned."""
        with self._lock:
            if self.calibration.state != "done":
                raise SessionError(NOT_CALIBRATED)
            self._camera_on = True

    def _mount_opened(self, port: MountPort) -> None:
        self._read_mount(port)
        motors = getattr(port.status(), "firmware", None) or {}
        self.defaults.found(mount="Simulated mount" if self.parts.simulated else f"Mount {motors.get('AZM', '')}".strip())
        self._new_zero()
        if self.stop_unconfirmed:
            self._stop_inline(port)

    def _read_patiently(self, port: MountPort) -> None:
        """One lost reply must not cost the calibration and the alignment. After one the driver accepts only the same
        position, so a mount that was switched off meanwhile is still found."""
        for left in (2, 1, 0):
            try:
                self._read_mount(port)
                return
            except SessionError:                 # the position jumped
                raise
            except Exception:
                if not left or self._hold:
                    raise
            time.sleep(POLL_AGAIN_S)

    def _poll_mount(self, port: MountPort) -> float:
        try:
            self._read_patiently(port)
        except Exception:
            with self._lock:
                if self._hold:
                    self.stop("The mount stopped answering.")
            self._new_zero()
            raise
        with self._lock:
            if self._hold and self._hold.started and not self._mount_view["moving"]:
                note = self._mount_view["note"]       # a limit, or the mount's own time-out
                self.stop(f"The mount stopped{': ' + note if note else ''}.")
        return POLL_MOUNT_S

    # -- camera -----------------------------------------------------------------------------------

    def _camera_opened(self, port: CameraPort) -> None:
        self._live = None
        self._live_error = ""
        self._read_camera(port)
        self.defaults.found(camera=str(self._camera_view.get("model") or "Camera"))
        self._setup_used = False
        self._use_default_setup(port)
        self._read_choices(port)

    def _use_default_setup(self, port: CameraPort) -> None:
        """Once after the camera was connected, as soon as both devices are known: the defaults belong to the two."""
        if self._setup_used or not self.defaults.mount:
            return
        self._setup_used = True
        setup = self.setups.known.get(self.defaults.values["setup"])
        if setup:
            try:
                port.apply(dict(setup))
                self._read_camera(port)
            except Exception as exc:             # the camera works without it
                self.defaults.problem = f"The default camera setup could not be used: {exc or type(exc).__name__}"

    def _read_camera(self, port: CameraPort) -> None:
        self._camera_view = dict(port.status())
        self._settings = dict(port.settings())
        self._next_camera_read = time.monotonic() + 3.0

    def _read_choices(self, port: CameraPort) -> None:
        self._choices = {k: list(v) for k, v in port.choices().items()}

    def _poll_camera(self, port: CameraPort) -> float:
        self._use_default_setup(port)
        if time.monotonic() >= self._next_camera_read:
            mode = self._camera_view.get("mode")
            self._read_camera(port)
            if self._camera_view.get("mode") != mode:
                self._read_choices(port)
        if not self._live_on or self._shooting:
            return max(0.0, self._next_camera_read - time.monotonic())
        try:
            frame = port.live_frame()
        except Exception as exc:
            self._live_error = f"No live view: {exc or type(exc).__name__}"
            return 1.0
        self._live_error = ""
        if frame:
            self._live_no += 1
            self._live = (self._live_no, frame)
        return 0.04

    def set_live(self, on: bool) -> None:
        self._live_on = on
        self.camera.wake()

    def live_frame(self) -> tuple[int, bytes] | None:
        return self._live

    def shoot(self) -> Future:
        with self._lock:
            self._shooting += 1                  # live view pauses from here on

        def job(port: CameraPort) -> Shot:
            try:
                shot = port.shoot()
            except Exception as exc:
                if files := getattr(exc, "files", None):
                    raise PartOfShot(plain(exc, "camera"), files) from None
                raise
            self._lens = {"lens": shot.lens, "focal_mm": shot.focal_mm, "fnumber": shot.fnumber}
            self.defaults.remember_focal(shot.focal_mm)
            return shot

        def done(_f: Future) -> None:
            with self._lock:
                self._shooting -= 1
            self.camera.wake()
        fut = self.camera.submit(job)
        fut.add_done_callback(done)
        return fut

    def read_settings(self) -> Future:
        return self.camera.submit(lambda port: dict(port.settings()))

    def apply_settings(self, changes: Mapping[str, str]) -> Future:
        """Used by the runs too, so it does not look at reasons(); change_settings() does."""
        self._setup_used = True                  # what somebody chose since then counts
        def job(port: CameraPort) -> dict[str, str]:
            try:
                self._settings = dict(port.apply(dict(changes)))
            except Exception:
                self._settings = dict(port.settings())       # part of it may have been set
                raise
            self._read_choices(port)
            return self._settings
        return self.camera.submit(job)

    def change_settings(self, changes: Mapping[str, str]) -> Future:
        self._refuse("settings")
        unknown = set(changes) - set(SETTINGS)
        if unknown or not changes:
            raise SessionError(f"Unknown camera setting: {', '.join(sorted(unknown)) or 'none given'}.")
        return self.apply_settings(changes)

    def apply_setup(self, name: str) -> Future:
        return self.change_settings(self.setups.load(name))

    def save_setup(self, name: str, replace: bool) -> str:
        if not self._settings:
            raise SessionError("Connect the camera first.")
        return self.setups.save(name, self._settings, replace)

    # -- site, time and objects -------------------------------------------------------------------

    def set_site(self, site: Site) -> None:
        if self.queue.running:
            raise SessionError(QUEUE_RUNS)
        if self.alignment.running or self.centring.running:
            raise SessionError(GOTO_RUNS)
        if self.following.running:
            raise SessionError(FOLLOWS)
        changed = site != self.place.site
        self.place.change(site)                  # writes a file, so not under the lock that STOP needs
        if changed:
            for run in (self.following, self.centring, self.alignment):
                run.forget("The site was changed, so the mount needs a new alignment.")
            self.sun = self._sun_by_clock = "unknown"
            self._look_at_sun.set()

    def confirm_time(self) -> None:
        self.place.time_ok = True
        self.sun = self._sun_by_clock
        self._look_at_sun.set()

    def list_objects(self, text: str) -> list[dict]:
        if self.parts.objects is None:
            raise SessionError(self.reasons()["object"])
        return self.parts.objects.listing(text, self.alignment.model)

    def own_objects(self) -> str:
        if self.parts.objects is None:
            raise SessionError(self.reasons()["object"])
        return self.parts.objects.own()

    def set_own_objects(self, text: str) -> int:
        if self.parts.objects is None:
            raise SessionError(self.reasons()["object"])
        if self.queue.running or self.centring.running:      # the mount may be on its way to one of them
            raise SessionError(QUEUE_RUNS if self.queue.running else GOTO_RUNS)
        return self.parts.objects.set_own(text)

    def start_centring(self, name: str) -> None:
        self._refuse("object")
        now, fitted = self._mount_view, self.alignment.model
        if fitted is None:
            raise SessionError("Align first.")
        here = Position(now["az_deg"], now["alt_deg"], now["travel_deg"])
        self.parts.objects.aim(name, fitted, here, None)                  # says at once what is out of reach
        with self._lock:
            self._refuse("object")
            fitted = self.alignment.model
            if fitted is None:                   # forgotten just now
                raise SessionError("Align first.")
            self._stop_reason = ""
            epoch = self._epoch
            self.centring.start(name, fitted, lambda: self._follow_on(name, epoch))

    def _follow_on(self, name: str, epoch: int) -> None:
        """The object is in the middle: keep it there, unless somebody pressed STOP meanwhile."""
        with self._lock:
            if epoch == self._epoch and self.alignment.model and not self.following.missing() and not self._hold:
                self.following.start(name, self.alignment.model)

    def start_following(self) -> None:
        with self._lock:
            self._refuse("follow")
            self._stop_reason = ""
            self.following.start("", self.alignment.model)

    # -- runs -------------------------------------------------------------------------------------

    def _lowest(self) -> float:
        """The user's default, or what suits the lens of the last photo."""
        kept = self.defaults.values
        return kept["lowest_deg"] or lowest_for(self._lens and self._lens["focal_mm"] or kept["focal_mm"])

    def save_defaults(self, changes: dict) -> None:
        """For the mount and the camera that are connected now."""
        if self.alignment.running or self.centring.running or self.calibration.running or self.queue.running or self.following.running:
            raise SessionError("Wait until the mount has finished, or press STOP.")
        if changes.get("setup") and changes["setup"] not in self.setups.known:
            raise SessionError("There is no saved camera setup with that name.")
        was, stood = self.defaults.camera_up, self.defaults.wedge
        self.defaults.save(changes)              # writes a file, so not under the lock that STOP needs
        if self.defaults.camera_up != was:
            self.alignment.forget("The camera points another way now, so the mount needs a new alignment.")
        if self.defaults.wedge != stood:         # the tripod head was tilted: ask again how the tube stood
            self._level_ok, self.defaults.south, self.defaults.toward = False, None, None
            self.alignment.forget("The mount stands another way now, so it needs a new alignment.")

    def confirm_south(self) -> None:
        """On the wedge: the user turned the camera to the meridian. From here the program knows roughly where the sky is."""
        with self._lock:
            why = self._mount_not_ready() or ("" if self.defaults.wedge else "Only needed on the wedge.") \
                or ("Wait until the mount stands still." if self._hold or self._going or self._mount_view.get("moving") else "")
            if why:
                raise SessionError(why)
            self.defaults.south = self._mount_view["az_deg"]
            self.alignment.forget("The direction was confirmed again, so the mount needs a new alignment.")

    def _wedge_steps(self) -> str:
        if not self.defaults.wedge:
            return ""
        if self.defaults.camera_up:
            return UP_ON_WEDGE
        site = self.place.site
        return NOT_SOUTH.format("north" if site and site.lat_deg < 0 else "south") if self.defaults.south is None else ""

    def set_toward(self, az_deg: float | None) -> None:
        """The mount azimuth where the sky is open; the side photos of the next alignment stay there. None = all around."""
        if az_deg is not None:
            if not math.isfinite(az_deg):
                raise SessionError("The direction is 0 to 360 degrees.")
            if not self._level_ok:
                raise SessionError(NOT_LEVEL)
            az_deg %= 360.0
        if self.alignment.running:
            raise SessionError("Alignment is running.")
        self.defaults.toward = az_deg

    def start_alignment(self, low_deg: float | None = None) -> None:
        """low_deg: how high the lowest photo is; None = what suits the lens."""
        if low_deg is not None and not LOW_MIN <= low_deg <= LOW_MAX:
            raise SessionError(f"The lowest photo can be {LOW_MIN:g} to {LOW_MAX:g} degrees up.")
        with self._lock:
            self._refuse("align")
            self._stop_reason = ""
            self.alignment.start(self._lowest() if low_deg is None else low_deg)

    def start_photos(self, shutter: str | None, count: int) -> None:
        self._refuse("shoot")
        if 1 <= count <= 999:                    # asks the disk, so not under the lock that STOP needs
            self.sequence.check_room(count, raw=self._settings.get("format") == "raw+jpeg")
        with self._lock:
            self._refuse("shoot")
            if not 1 <= count <= 999:
                raise SessionError("The number of photos is 1 to 999.")
            if shutter and shutter not in self._choices.get("shutter", ()):
                raise SessionError(f"The camera does not offer the exposure {shutter} now.")
            self._stop_reason = ""
            self.sequence.start(shutter or None, count)

    # -- queue ------------------------------------------------------------------------------------

    def set_page_open(self, is_open: bool) -> None:
        """Without a page nobody can press STOP: the queue goes on taking photos, but does not move the mount."""
        with self._lock:
            (self._page_open.set if is_open else self._page_open.clear)()

    def add_target(self, name: str, minutes: float, shutter: str | None) -> None:
        if self.parts.objects is None:
            raise SessionError(self.reasons()["object"])
        if not any(o["name"] == name for o in self.parts.objects.listing(name, None)):
            raise SessionError("That object is not in the list.")
        self.queue.add(name, minutes, shutter or None)

    def add_targets(self, text: str, minutes: float, shutter: str | None) -> int:
        """A pasted list; how many targets it added."""
        if self.parts.objects is None:
            raise SessionError(self.reasons()["object"])
        wanted = parse_list(text, self.parts.objects.named, minutes)
        self.queue.add_all(wanted, shutter or None)
        return len(wanted)

    def start_queue(self) -> None:
        with self._lock:
            self._refuse("queue")
            offered = self._choices.get("shutter", ())
            for t in self.queue.targets:
                if t.state == "waiting" and t.shutter and t.shutter not in offered:
                    raise SessionError(f"The camera does not offer the exposure {t.shutter} now ({t.name}).")
            self._stop_reason = ""
            self.queue.start()

    def cancel_photos(self) -> None:
        if self.queue.running:                   # nothing called "stop" may send the mount to the next target
            self.stop("The queue was stopped.")
        else:
            self.sequence.cancel()

    def stop_following(self) -> None:
        self.stop("The queue was stopped." if self.queue.running else "Following was stopped.", photos=self.queue.running)

    def _room_for(self, seconds: float, shutter: str | None) -> None:
        """Refuse a target that would fill the disk. The number of photos is an estimate, rather too high."""
        settings = self._settings
        raw = settings.get("format") == "raw+jpeg"
        each = exposure_s(shutter or settings.get("shutter")) + (RAW_PHOTO_S if raw else JPEG_PHOTO_S)
        self.sequence.check_room(math.ceil(seconds / each), raw)

    def skip_target(self) -> None:
        with self._lock:
            self.queue.skip()

    def _begin_for_queue(self, start: Callable[[Fitted], None], moves: bool) -> bool:
        with self._lock:
            if self.queue.cancel_event.is_set():
                raise Cancelled("Stopped.")
            fitted = self.alignment.model
            why = self._not_ready() or self._setup_steps() or self._raw_only() or ("" if fitted else "The alignment was lost. Align again.")
            if why:
                raise QueueStopped(why)
            if moves and not self._page_open.is_set():
                return False
            start(fitted)
            return True

    # -- what the page shows ----------------------------------------------------------------------

    def _refuse(self, action: str) -> None:
        why = self.reasons()[action]
        if why:
            raise SessionError(why)

    def _mount_not_ready(self) -> str:
        mount = "" if self.mount.state == "ready" else "Connect the mount first."
        if not mount and not self._watchdog.is_alive():
            mount = NO_WATCHDOG
        if not mount and self.stop_unconfirmed:
            mount = "The last stop was not confirmed. Press STOP again."
        if not mount and not self._level_ok:
            mount = NOT_LEVEL
        return mount

    def _setup_steps(self) -> str:
        """What is left to do after a connection, before the mount may align."""
        if not self.parts.calibrate:
            return ""
        return NOT_CALIBRATED if self.calibration.state != "done" else "" if self._camera_on else CAMERA_OFF

    def _sun_is_down(self) -> bool:
        return self.sun == "down" and not self.place.missing()

    def _raw_only(self) -> str:
        return RAW_ONLY if self._settings.get("format") == "raw" else ""

    def _not_ready(self) -> str:
        return self._mount_not_ready() or ("" if self.camera.state == "ready" else "Connect the camera first.")

    def reasons(self) -> dict[str, str]:
        """Per action: why it cannot be done now, or "" when it can."""
        mount = self._mount_not_ready()
        camera = "" if self.camera.state == "ready" else "Connect the camera first."
        steering = GOTO_RUNS if self.alignment.running or self.centring.running or self._after_goto else ""
        busy = (QUEUE_RUNS if self.queue.running else "The mount is being calibrated." if self.calibration.running else
                "Alignment is running." if self.alignment.running else
                f"Going to {self.centring.name}." if self.centring.running else
                "Photos are being taken." if self.sequence.running else "")
        held = "Release the arrow first." if self._hold else ""
        following = FOLLOWS if self.following.running else ""
        moving = mount or camera or busy or steering or held or following
        steps = self._setup_steps()
        never = self.alignment.missing() or self.place.missing()
        aligned = "" if self.alignment.state == "done" else "Align first."
        link = "" if mount == NOT_LEVEL else mount             # the answer says that it was level
        night = {"up": "The Sun is up. With the camera on, the mount moves by itself only after sunset.",
                 "unknown": "The Sun's height is not known, so the mount does not move by itself."}.get(self._sun_by_clock, "")        # worked out on its own thread: STOP waits for this lock
        no_objects = "" if self.parts.objects else "Choosing an object is not in this build yet."
        target = never or mount or steps or no_objects or aligned or moving
        return {"jog": mount or (QUEUE_RUNS if self.queue.running else following or steering or busy),
                "settings": camera or busy,
                "shoot": camera or busy or held or self._raw_only(),
                "setup": self.alignment.missing() or link or camera or ("" if self.place.site else "Enter the site first.") or night
                or following or steering or busy or held,
                "calibrate": mount or following or steering or busy or held
                or ("The camera is connecting." if self.camera.state == "connecting" else
                    CAMERA_THERE if self.camera.state == "ready" and not self._sun_is_down() else ""),
                "align": never or mount or steps or moving or self._wedge_steps(),
                "object": never or no_objects or aligned or moving,
                "queue": target or self._raw_only() or ("" if self.queue.waiting else "Add a target first."),
                "follow": never or self.following.missing() or (mount or steps) or aligned
                or (QUEUE_RUNS if self.queue.running else following or steering or held)}

    def snapshot(self) -> dict:
        """Everything the page shows. Any thread; never touches a device."""
        with self._lock:
            hold = self._hold
            live = self._live
            stop = {"unconfirmed": self.stop_unconfirmed, "running": bool(self._stops_running),
                    "confirmed": self._confirmed_no, "reason": self._stop_reason}
            mount = {"state": self.mount.state, "error": self.mount.error, **self._mount_view,
                     "level_ok": self._level_ok, "camera_on": self._camera_on,
                     "calibrate": self.parts.calibrate,
                     "held": {"az": hold.az, "alt": hold.alt} if hold else None}
            settings = dict(self._settings)
            lens = self._lens and {**self._lens,
                                   "sharp_s": self.following.sharp_s if self.following.running else
                                   sharp_stars_s(self._lens["focal_mm"], self._lens["fnumber"])}
            camera = {**self._camera_view, "state": self.camera.state, "error": self.camera.error,
                      "settings": settings, "choices": self._choices, "lens": lens,
                      "live": {"on": self._live_on, "paused": self._shooting > 0,
                               "frame": live[0] if live else None, "error": self._live_error}}
            return {"simulated": self.parts.simulated, "stop": stop, "mount": mount, "camera": camera,
                    "alignment": {**self.alignment.view(), "lowest_deg": self._lowest()}, "centring": self.centring.view(),
                    "following": self.following.view(), "calibration": self.calibration.view(),
                    "place": self.place.view(), "defaults": self.defaults.view(), "sun": self.sun, "sequence": self.sequence.view(),
                    "queue": self.queue.view(),
                    "stack": self.stacking.view(),
                    "setups": {"names": sorted(self.setups.known, key=str.lower), "problems": self.setups.problems,
                               "current": self.setups.matching(settings) if settings else None},
                    "reasons": self.reasons()}
