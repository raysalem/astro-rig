"""What the session needs from each part. The parts do not import this file: they only have to fit it.

Angles are degrees. Azimuth is 0..360, clockwise from north seen from above; altitude is -90..90.
"Mount" angles are what the motors count from power-on; "sky" angles are true. Only `pointing`
converts between them.
"""
from __future__ import annotations

from pathlib import Path
from threading import Event
from typing import Callable, Mapping, Protocol, Sequence


class MountStatus(Protocol):
    az_deg: float                  # mount angles
    alt_deg: float
    cable_travel_deg: float        # signed azimuth degrees turned since the connection was made
    moving: bool
    link: str                      # e.g. "COM5, hand control"
    firmware: Mapping[str, str]
    activity: str                  # "idle", "jog", "goto", "track" or "stopping"
    stop_unconfirmed: bool         # True: tell the person to switch the mount off
    note: str                      # why the last move ended, in plain words; "" if as asked
    needs_reconnect: bool          # True: the position jumped (power cycle); motion is refused until a new
                                   # connection is made, whatever happens to `note`
    off_deg: float | None          # by the motors' counters: from the path now, or from the last GoTo's target
    off_kind: str                  # "track", "goto" or ""


class MountPort(Protocol):
    """mount.Mount and sim.mount.SimMount. Any thread; one command at a time, stop() goes first.

    A jog or goto refused or ended by stop() or cancel raises MountStopped (a MountError); one ended
    by a fault, a watchdog or a limit raises a plain MountError with the reason."""

    def status(self) -> MountStatus: ...
    def jog(self, az: int, alt: int, speed: str) -> str:
        """Start moving: `az` and `alt` are -1, 0 or +1, not both 0 (both set = diagonal, both motors
        at once), speed "slow"/"medium"/"fast". Whatever ends the move stops both axes. The same move
        again takes it over, a different one stops first. Returns the press: the caller must keep
        calling keep_alive(press); without it for 0.6 s the mount stops itself. While a GoTo runs or is
        being stopped: MountError "A GoTo is running. Press STOP first.", the GoTo goes on."""
    def keep_alive(self, press: str | None = None) -> None:
        """Extends only the jog that returned `press`; an older press, or none, extends nothing."""
    def goto(self, az_deg: float, alt_deg: float, cancel: Event) -> None:
        """Move both axes and return when settled. Refuses below the altitude floor or above the
        ceiling and while an arrow move runs, stops on cancel or timeout, raises MountError.
        Azimuth goes the short way (exactly 180: the negative way), unless cable_travel_deg would
        then pass 270 either side: then it goes the other way round."""
    def track(self, path: Callable[[float], tuple[float, float]], cancel: Event) -> None:
        """Follow `path(seconds from now)` -> mount az, alt, which starts where the mount is. Never returns by
        itself: MountStopped after stop() or cancel, MountError after a limit or fault. Refuses other motion
        meanwhile."""
    def stop(self) -> bool:
        """Any thread, any time, goes before everything else. True only if every stop was acknowledged
        and both axes stand still. False: motion is refused until a later stop() returns True."""
    def close(self) -> None: ...


class Shot(Protocol):
    """The files of one shot."""
    jpeg: bytes
    name: str
    lens: str | None               # from the photo's own data
    focal_mm: float | None
    fnumber: float | None
    exposure_s: float | None
    iso: int | None
    taken_at: str | None           # camera clock, ISO 8601
    raw: bytes | None              # the RAW file, about 61 MB: do not keep it once it is saved
    raw_name: str | None


class CameraPort(Protocol):
    """camera.SonyCamera and sim.SimCamera. Blocking; called from one thread."""

    def status(self) -> Mapping[str, object]:
        """model, mode, battery_pct (None if unknown), focus, busy"""
    def settings(self) -> Mapping[str, str]:
        """Text as a person writes it: shutter "1/250" or "2", iso "1600"/"auto", fnumber "2.8",
        wb "auto"/"daylight"/"tungsten", focus "mf"/"af-s"/"af-c"/"af-a", size "L"/"M"/"S",
        format "raw"/"raw+jpeg"/"jpeg", quality "extra fine"/"fine"/"standard" (of the JPEG)."""
    def choices(self) -> Mapping[str, Sequence[str]]:
        """The values the camera offers now, per setting."""
    def apply(self, changes: Mapping[str, str]) -> Mapping[str, str]:
        """Set and read back; returns settings(). Raises CameraError naming the setting that failed."""
    def live_frame(self) -> bytes | None:
        """One JPEG, or None if there is no new frame."""
    def shoot(self) -> Shot:
        """There is always a JPEG: with format "raw" this refuses before the shutter opens. When files are missing or
        too many, the error has them as `files`, (name, bytes) each: they exist nowhere else."""
    def close(self) -> None: ...


class Solved(Protocol):
    ok: bool
    reason: str                    # why not, in plain words; "" when ok
    ra_deg: float | None           # J2000, frame centre
    dec_deg: float | None
    rotation_deg: float | None
    width_deg: float | None


class SolverPort(Protocol):
    def solve(self, jpeg: bytes, shot: Shot) -> Solved: ...


class Verdict(Protocol):
    used: bool
    reason: str                    # plain words; "" when there is nothing to say
    quality: Mapping[str, object] | None
    usable: bool                   # False: no choice can bring it in (unreadable, another size, cannot be lined up)


class DustFound(Protocol):
    """dust.Dust"""
    text: str                      # for the screen
    spots: Sequence[object]
    unsure: Sequence[object]       # places near trees or a roof that dust or leaves could explain; circled with "?"


class StackPort(Protocol):
    """stacking.PhotoStack: one stack. Slow; every call comes from one thread."""

    reference: int | None          # the photo whose framing the picture has
    reference_solution: object | None            # where picture() looked, as Solved.solution
    note: str                      # after finish(): why satellites and planes are still in the picture, else ""

    def add(self, key: int, path: Path, cancel: Event) -> None:
        """Judge, align and add one photo, a JPEG or a RAW file but not both kinds in one stack. A bad photo gets a verdict and never raises. It asks the `solve` it
        was made with only when it must: that takes many seconds. `cancel` ends it early."""
    def solution(self, key: int) -> object | None:
        """Where that photo looked, if it is known already."""
    def choose(self, key: int, use: bool | None, cancel: Event) -> None:
        """The person's choice for one photo; None = automatic. May read, solve and line it up again."""
    def verdicts(self) -> Mapping[int, Verdict]:
        """Of every photo so far. An older one may change when others arrive."""
    def finish(self, cancel: Event) -> None:
        """The last pass, which removes satellites and planes. Again after a later choose(), or after `cancel`
        ended it."""
    def picture(self) -> bytes | None:
        """The stack now as a JPEG for the screen."""
    def save(self, folder: Path, stem: str) -> list[Path]:
        """Write it, never over an existing file."""
