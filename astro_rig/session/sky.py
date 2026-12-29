"""What needs stars, a site and a clock: solving, planning, the Sun, and finding objects."""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Callable, Sequence

from .place import Place
from .ports import Shot
from .runs import Position, SolvedPoint
from .targets import OwnObjects
from .worker import SessionError, plain

ALIGN_LOW, ALIGN_HIGH = 30.0, 75.0     # heights of the alignment photos when the Sun forbids going up and around
ALIGN_UP = 78.0                        # "straight up": the mount stops at 80
OBJECT_LOW = 10.0                      # lower than this is trees, houses and haze
MOUNT_LOW, MOUNT_HIGH = -5.0, 80.0     # the limits mount.Mount has by default
CABLE_LIMIT_DEG = 270.0
SUN_DOWN_ALT_DEG = -1.0                # as in pointing: the whole disc is gone
SUN_MARGIN_DEG = 1.0                   # on top of the 20 degrees, once aligned
SKY_DEG_S = 15.041 / 3600
CORNER_PX, SMEAR_PX = 5711, 3.0        # half the diagonal of 61 million pixels; 7 were plain to see in the first night's corners
LONGEST_S = 30.0
LABEL_WIDTH = 640                      # about as wide as the page shows it: the names keep their size, so they can be read
UP_TEXT = "With the camera pointing up the mount moves only while the Sun is down."
WEDGE_TEXT = "On the wedge the mount moves by itself only while the Sun is down."
NIGHT_TEXT = "Before it is aligned the mount moves by itself only while the Sun is down: nobody knows yet where the camera looks."
UNDER_TEXT = ("Not moved: on the wedge the short way there would turn the camera under the horizon. "
              "Turn it back to the meridian with the arrows first.")
SET_TEXT = "It is below the horizon."
WEDGE_TILT_DEG = 15.0                  # an axis leaning more than this stands on a wedge
UP_HIGH = 88.0                         # straight up, for a camera that looks up when the mount says 0
SUN_TEXT = "Not moved: the way there may come too close to the Sun."


@dataclass(frozen=True)
class FittedModel:
    """pointing.AlignmentModel as the session sees it."""
    model: object
    error_deg: float
    notes: tuple[str, ...]

    @property
    def stood(self) -> dict:
        """How the mount stands: the side its base leans to, and how high the camera looks when the mount says 0."""
        north, east = self.model.rotation[0][2], self.model.rotation[1][2]
        return {"lean_deg": self.model.tilt_deg, "lean_az": math.degrees(math.atan2(east, north)) % 360.0,
                "camera_deg": self.model.alt_offset_deg}


@dataclass(frozen=True)
class Follow:
    """runs.Follow"""
    path: object
    sharp_s: Callable[[], float]


class Sky:
    """Everything the session asks about the sky. Raises ImportError if a package is missing."""

    def __init__(self, place: Place, own: OwnObjects | None = None, camera_up: Callable[[], bool] = lambda: False,
                 photos: Callable[[], int] = lambda: 5,
                 toward: Callable[[], float | None] = lambda: None, wedge: Callable[[], bool] = lambda: False,
                 south: Callable[[], float | None] = lambda: None):
        from astro_rig import annotate, pointing
        from astro_rig.solving import Solver
        self._place, self._pointing, self._annotate, self._solver = place, pointing, annotate, Solver()
        self._own, self._camera_up, self._photos = own or OwnObjects(), camera_up, photos
        self._toward, self._wedge, self._south = toward, wedge, south
        self._target = ""                # what "Go there" goes to

    def parts(self) -> dict:
        """As keyword arguments for session.Parts."""
        return {"solve": self.solve, "plan": self.plan, "sun_check": self.sun_check,
                "fit_model": self.fit_model, "label": self.label, "objects": self, "follow": self.follow}

    def _site(self):
        site = self._place.site
        if site is None:
            raise SessionError("Enter the site first.")
        return self._pointing.Site(site.lat_deg, site.lon_deg, site.height_m)

    # -- alignment --------------------------------------------------------------------------------

    def solve(self, jpeg: bytes, shot: Shot, cancel: threading.Event, limit_s: float | None = None):
        return self._solver.solve(jpeg, shot, cancel=cancel, limit_s=limit_s)

    def solve_target(self, jpeg: bytes, shot: Shot, cancel: threading.Event, limit_s: float | None = None):
        """The photo right after "Go there": the search starts at the target, which saves some seconds of about 20. For no
        other photo: a guess that is 30 degrees off made solving slower, not faster (measured on real photos)."""
        try:
            hint = tuple(self._find(self._target).position(self._site(), self._place.clock()))
        except SessionError:
            hint = None
        return self._solver.solve(jpeg, shot, hint=hint, cancel=cancel, limit_s=limit_s)

    def plan(self, now: Position, low_deg: float) -> list[tuple[float, float]]:
        sun, toward = self._pointing.sun_position(self._site(), self._place.clock()), self._toward()
        if sun.alt_deg >= SUN_DOWN_ALT_DEG and not self._camera_up() and not self._wedge():
            raise SessionError(NIGHT_TEXT)
        if self._wedge():
            if sun.alt_deg >= SUN_DOWN_ALT_DEG:
                raise SessionError(WEDGE_TEXT)
            south = self._south()
            if south is None:
                raise SessionError("Turn the mount to the meridian and confirm it first.")
            try:
                found = self._pointing.around(self._pointing.nominal(self._site().lat_deg, south), south, low_deg, MOUNT_LOW, MOUNT_HIGH,
                                              current_az_deg=now.az_deg, current_travel_deg=now.travel_deg,
                                              count=self._photos(), toward_deg=toward)
            except self._pointing.PlanError as exc:
                raise SessionError(plain(exc, "alignment")) from exc
            return [(p.mount_az, p.mount_alt) for p in found]
        if self._camera_up():            # the same places in the sky: the camera is 90 - mount altitude up, on the far side
            if sun.alt_deg >= SUN_DOWN_ALT_DEG:
                raise SessionError(UP_TEXT)
            try:
                found = self._pointing.up_and_around(*sun, low_deg, UP_HIGH, current_az_deg=now.az_deg,
                                                     current_alt_deg=90.0 - self._pointing.wrap180(now.alt_deg),
                                                     current_travel_deg=now.travel_deg, count=self._photos(),
                                                     toward_deg=None if toward is None else toward + 180.0)
            except self._pointing.PlanError as exc:
                raise SessionError(plain(exc, "alignment")) from exc
            return [(p.mount_az, 90.0 - p.mount_alt) for p in found]
        here = dict(current_az_deg=now.az_deg, current_alt_deg=now.alt_deg, current_travel_deg=now.travel_deg)
        try:
            try:
                found = self._pointing.up_and_around(*sun, low_deg, ALIGN_UP, **here, count=self._photos(), toward_deg=toward)
            except self._pointing.PlanError:
                if toward is not None:
                    raise                        # not somewhere else than the person asked for
                found = self._pointing.choose_points(*sun, ALIGN_LOW, ALIGN_HIGH, **here)
        except self._pointing.PlanError as exc:
            raise SessionError(plain(exc, "alignment")) from exc
        return [(p.mount_az, p.mount_alt) for p in found]

    def fit_model(self, points: Sequence[SolvedPoint]) -> FittedModel:
        try:
            model = self._pointing.fit([self._pointing.Point(p.az_deg, p.alt_deg, *self._looked_at(p)) for p in points])
        except self._pointing.FitError as exc:
            raise SessionError(plain(exc, "alignment")) from exc
        return FittedModel(model, model.rms_deg, tuple(plain(SessionError(n), "alignment") for n in model.notes))

    def _looked_at(self, p: SolvedPoint) -> tuple[float, float]:
        return self._pointing.radec_to_altaz(p.solved.ra_deg, p.solved.dec_deg, self._site(), p.when)

    def label(self, p: SolvedPoint) -> bytes:
        """Works without a site too; then nothing is checked against the horizon."""
        site = self._place.site
        found = self._annotate.annotate(p.solved.solution, p.when,
                                        site and self._annotate.Site(site.lat_deg, site.lon_deg, site.height_m),
                                        jpeg=p.shot.jpeg, clock_confirmed=self._place.time_ok)
        return self._annotate.draw(p.shot.jpeg, found, width=LABEL_WIDTH, legend=[])

    def sun_check(self, now: Position, to_az: float, to_alt: float, fitted: FittedModel | None) -> str:
        """ "" or why the slew is not allowed."""
        pointing = self._pointing
        sun = pointing.sun_position(self._site(), self._place.clock())
        if self._wedge() or fitted is not None and fitted.model.tilt_deg > WEDGE_TILT_DEG:
            if sun.alt_deg >= SUN_DOWN_ALT_DEG:
                return WEDGE_TEXT
            high = self._height(fitted)
            if high and high(to_az, to_alt) < 0.0 and high(to_az, to_alt) <= high(now.az_deg, now.alt_deg):
                return SET_TEXT
            return UNDER_TEXT if self._goes_under(now, to_az, to_alt, fitted) else ""
        if self._camera_up() or fitted is not None and fitted.model.looks_up:
            return "" if sun.alt_deg < SUN_DOWN_ALT_DEG else UP_TEXT
        if sun.alt_deg < SUN_DOWN_ALT_DEG:
            return ""
        if fitted is None:
            return NIGHT_TEXT
        # In the mount's own frame, where both axes move along the grid that slew_sun_safe checks.
        model = fitted.model
        there, up = model.sky_to_mount(*sun, near_az=now.az_deg), model.alt_offset_deg
        margin = SUN_MARGIN_DEG + model.tilt_deg + abs(model.cone_deg) + fitted.error_deg
        for way in self._ways(now, to_az):
            if not pointing.slew_sun_safe(now.az_deg, now.alt_deg + up, to_az, to_alt + up,
                                          there.az_deg, max(there.alt_deg + up, 0.0), az_travel_deg=way,
                                          az_uncertainty_deg=margin, alt_uncertainty_deg=margin):
                return SUN_TEXT
        return ""

    def _goes_under(self, now: Position, to_az: float, to_alt: float, fitted: FittedModel | None) -> bool:
        """On a wedge the short way between two places in the sky can lead under the horizon, into the tripod."""
        high = self._height(fitted)
        if high is None:
            return False
        lowest = min(high(now.az_deg, now.alt_deg), high(to_az, to_alt), 0.0) - 1.0        # not lower than the ends are anyway
        return any(high(now.az_deg + way * k / 24, alt) < lowest
                   for way in self._ways(now, to_az) for k in range(25) for alt in (now.alt_deg, to_alt))

    def _height(self, fitted: FittedModel | None):
        """On a wedge: how high in the sky the camera looks at mount angles. None while nobody knows."""
        if fitted is None and self._south() is None:
            return None
        model = fitted.model if fitted else self._pointing.nominal(self._site().lat_deg, self._south())
        return lambda az, alt: model.mount_to_sky(az, alt)[1]

    def _ways(self, now: Position, to_az: float) -> list[float]:
        """The azimuth moves the mount may choose: the short way, or the other at the cable limit; both when close."""
        short = self._pointing.wrap180(to_az - now.az_deg)
        other = short - 360.0 if short > 0 else short + 360.0
        turned = abs(now.travel_deg + short)
        if turned > CABLE_LIMIT_DEG + 1:
            return [other]
        return [short] if turned < CABLE_LIMIT_DEG - 1 and abs(short) < 179 else [short, other]

    # -- following --------------------------------------------------------------------------------

    def follow(self, now: Position, fitted: FittedModel) -> Follow:
        """Mount angles that keep the point of the sky in the middle that is there now."""
        pointing, site, model = self._pointing, self._site(), fitted.model
        start, began = self._place.clock(), time.monotonic()       # a clock set later must not move the mount
        az, alt = model.mount_to_sky(now.az_deg, now.alt_deg)
        there = pointing.altaz_to_radec(az, alt, site, start)
        near = now.az_deg

        def path(ahead_s: float) -> tuple[float, float]:
            nonlocal near
            when = start + timedelta(seconds=time.monotonic() - began + ahead_s)
            to = model.sky_to_mount(*pointing.radec_to_altaz(*there, site, when), near_az=near)
            near = to.az_deg
            return to.az_deg, to.alt_deg

        def sharp_s() -> float:
            az, alt = pointing.radec_to_altaz(*there, site, start + timedelta(seconds=time.monotonic() - began))
            turn = pointing.turning_deg_s(model, site.lat_deg, az, alt, SKY_DEG_S)
            smear = math.radians(turn) * CORNER_PX                 # px per second in the corners
            return min(LONGEST_S, SMEAR_PX / max(smear, 1e-6))
        return Follow(path, sharp_s)

    # -- objects ----------------------------------------------------------------------------------

    def listing(self, text: str, fitted: FittedModel | None) -> list[dict]:
        """What the text finds, or what is well placed now when it is empty."""
        pointing, site, now = self._pointing, self._site(), self._place.clock()
        if text.strip():
            soon, placed = now + timedelta(minutes=1), []
            for o in pointing.search(text, extra=self._extra()):
                here, later = (pointing.radec_to_altaz(*o.position(site, t), site, t) for t in (now, soon))
                placed.append(pointing.Placed(o, *here, later.alt_deg > here.alt_deg))
            if not placed:                       # "open cluster", "galaxy"
                placed = [p for p in pointing.well_placed(site, now, limit=len(pointing.CATALOGUE)) if text.strip().lower() in p.obj.kind]
        else:
            placed = pointing.well_placed(site, now, limit=len(pointing.CATALOGUE))
        sun = pointing.sun_position(site, now)
        return [{"name": p.obj.name, "common": p.obj.common, "kind": p.obj.kind, "magnitude": pointing.USUAL_MAGNITUDE.get(p.obj.name, p.obj.magnitude), "about": p.obj.name in pointing.USUAL_MAGNITUDE,
                 "alt_deg": p.alt_deg, "rising": p.rising,
                 "why": self._out_of_reach(p.az_deg, p.alt_deg, sun, fitted)} for p in placed]

    def _out_of_reach(self, az: float, alt: float, sun, fitted: FittedModel | None) -> str:
        if alt < 0:
            return "Below the horizon now."
        mount_alt = fitted.model.sky_to_mount(az, alt).alt_deg if fitted else alt
        if fitted and fitted.model.tilt_deg > WEDGE_TILT_DEG and alt >= OBJECT_LOW and not MOUNT_LOW <= mount_alt <= MOUNT_HIGH:
            return "Out of reach on the wedge: " + ("too near the pole of the sky." if mount_alt > MOUNT_HIGH else
                                                    f"the tube would have to go {-mount_alt:.0f}° below its level place, and the mount stops at {-MOUNT_LOW:.0f}°.")
        if alt < OBJECT_LOW or mount_alt < MOUNT_LOW:
            return f"Too low now: {alt:.0f}° up."
        if mount_alt > MOUNT_HIGH and fitted and fitted.model.looks_up:
            return f"Too low now: {alt:.0f}° up, and the camera cannot look that low."
        if mount_alt > MOUNT_HIGH:
            return f"Too high now: {alt:.0f}° up, and the mount stops at {MOUNT_HIGH:.0f}°."
        if not self._pointing.sun_safe(az, alt, *sun):
            return "Too near the Sun."
        return ""

    def _extra(self) -> list:
        return [self._pointing.SkyObject(o.name, "", "your own", o.ra_deg, o.dec_deg, None, None) for o in self._own.known]

    def named(self, text: str) -> str | None:
        found = self._pointing.exact(text, self._extra())
        return found and found.name

    def own(self) -> str:
        return self._own.text

    def set_own(self, text: str) -> int:
        return self._own.save(text, lambda name: self._pointing.exact(name) is not None)

    def _find(self, name: str):
        for o in (*self._pointing.PLANET_OBJECTS, *self._pointing.CATALOGUE, *self._extra()):
            if o.name == name:
                return o
        raise SessionError("That object is not in the list.")

    def aim(self, name: str, fitted: FittedModel, now: Position, seen: SolvedPoint | None) -> tuple[float, float]:
        """Mount angles that centre the object now. `seen`, the last photo, corrects the model near there."""
        site, when, model = self._site(), self._place.clock(), fitted.model
        self._target = name
        az, alt = self._pointing.radec_to_altaz(*self._find(name).position(site, when), site, when)
        why = self._out_of_reach(az, alt, self._pointing.sun_position(site, when), fitted)
        if why:
            raise SessionError(why)
        to = model.sky_to_mount(az, alt, near_az=now.az_deg)
        to_az, to_alt = to.az_deg, to.alt_deg
        if seen:
            thought = model.sky_to_mount(*self._looked_at(seen), near_az=seen.az_deg)
            to_az += self._pointing.wrap180(seen.az_deg - thought.az_deg)
            to_alt += self._pointing.wrap180(seen.alt_deg - thought.alt_deg)
        return self._pointing.wrap360(to_az), to_alt

    def off_centre(self, name: str, seen: SolvedPoint) -> float:
        """Degrees between the object and the middle of the photo."""
        ra, dec = self._find(name).position(self._site(), seen.when)
        return self._pointing.separation_deg(ra, dec, seen.solved.ra_deg, seen.solved.dec_deg)
