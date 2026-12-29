"""The one place that chooses which parts a session runs with."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .defaults import Defaults
from .place import Clock, Place, Site
from .session import Parts, Session
from .sky import Sky
from .targets import OwnObjects
from .worker import SessionError

NO_CATALOGUE = ("The star catalogue is not on this computer, so the simulated stars are random "
                "and cannot be solved.")
OWN_OBJECTS = "objects.txt"
SIM_SITE = Site(40.0, 0.0)                                   # nobody's home
SIM_START = datetime(2026, 3, 20, 22, tzinfo=timezone.utc)   # a dark evening; the clock runs on from here
SIM_BODIES = {"moon": -10.0, "venus": -4.0, "jupiter": -2.2, "mars": 1.0, "saturn": 0.8, "mercury": 0.0}   # magnitude


def build_session(parts: Parts, data_dir: Path) -> Session:
    return Session(parts, data_dir)


def installed_parts(simulated: bool, data_dir: Path) -> Parts:
    """The parts of this build. Nothing is opened here: the openers run when the user presses Connect.

    Each part is imported when it is needed, so a missing driver becomes a message on the page and not
    a server that does not start.
    """
    return simulated_parts(data_dir) if simulated else _real_parts(data_dir)


def _real_parts(data_dir: Path) -> Parts:
    def open_mount(on_stop_unconfirmed):
        try:
            from astro_rig.mount import connect
        except ImportError as exc:
            raise SessionError(f"The mount part cannot be loaded: {exc}") from exc
        return connect(on_stop_unconfirmed=on_stop_unconfirmed)

    def open_camera():
        try:
            from astro_rig.camera import SonyCamera
        except ImportError as exc:
            raise SessionError(f"The camera part cannot be loaded: {exc}") from exc
        return SonyCamera()
    place, defaults = Place(data_dir / "site.json"), Defaults(data_dir / "defaults.json")
    sky = _SkyLater(place, data_dir / OWN_OBJECTS, lambda: defaults.camera_up, lambda: defaults.photos,
                    lambda: defaults.toward, lambda: defaults.wedge, lambda: defaults.south)
    return Parts(open_mount, open_camera, solve=sky.solve, solve_target=sky.solve_target, label=sky.label, plan=sky.plan, sun_check=sky.sun_check,
                 fit_model=sky.fit_model, objects=sky, follow=sky.follow, new_stack=_new_stack, place=place, defaults=defaults,
                 check_dust=_check_dust, mark_dust=_mark_dust, setups=_setups(data_dir), sun_alt=_sun_alt, calibrate=True)


class _SkyLater:
    """Sky, loaded when something first asks for it: loading takes long, and arrows must work without it."""

    def __init__(self, place: Place, own: Path, *how):
        self._place, self._own, self._sky, self._once = place, own, None, threading.Lock()
        self._how = how

    def _loaded(self) -> Sky:
        with self._once:
            if self._sky is None:
                try:
                    self._sky = Sky(self._place, OwnObjects(self._own), *self._how)
                except ImportError as exc:
                    raise SessionError(f"Star solving cannot be loaded: {exc}") from exc
            return self._sky


def _pass_on(name: str):
    return lambda self, *args, **kw: getattr(self._loaded(), name)(*args, **kw)


for _name in ("solve", "solve_target", "label", "plan", "sun_check", "fit_model", "follow", "listing", "aim", "off_centre", "named", "own", "set_own"):
    setattr(_SkyLater, _name, _pass_on(_name))


def _new_stack(solve):
    try:
        from astro_rig.stacking import new_stack
    except ImportError as exc:
        raise SessionError(f"The stack part cannot be loaded: {exc}") from exc
    return new_stack(solve)


def _dust():
    try:
        from astro_rig import dust
    except ImportError as exc:
        raise SessionError(f"The dust part cannot be loaded: {exc}") from exc
    return dust


def _check_dust(jpegs, stop):
    return _dust().check(jpegs, stop)


def _mark_dust(jpeg, found):
    return _dust().mark(jpeg, found)


def _sun_alt(site: Site, when: datetime) -> float:
    from astro_rig import pointing
    return pointing.sun_position(pointing.Site(site.lat_deg, site.lon_deg, site.height_m), when).alt_deg


def _setups(data_dir: Path):
    try:
        from astro_rig.camera import SetupStore
    except ImportError:
        return None
    return SetupStore(data_dir / "setups")


def simulated_parts(data_dir: Path, **mount_options) -> Parts:
    """A mount that is set up a little wrong under a real sky, at a made-up site and time."""
    began = time.monotonic()
    opened: list = []                                        # the simulated mount, once it is connected

    def clock() -> datetime:
        return SIM_START + timedelta(seconds=time.monotonic() - began)

    def open_mount(on_stop_unconfirmed):
        from astro_rig.sim.mount import SimMount
        mount = SimMount(on_stop_unconfirmed=on_stop_unconfirmed, **mount_options)
        opened[:] = [mount]
        return mount

    def open_camera():
        from astro_rig.sim.camera import SimCamera
        sky = None if blocked else _simulated_sky(clock, lambda: opened[0].port.angles() if opened else (0.0, 0.0), lambda: defaults.wedge)
        return SimCamera(sky=sky, clock=clock)

    place, defaults = Place(site=SIM_SITE, clock=clock), Defaults()
    blocked, solving = "", {}
    try:
        from astro_rig.solving import HIPPARCOS, missing
        if missing([HIPPARCOS]):
            blocked = NO_CATALOGUE
        else:
            solving = {**Sky(place, OwnObjects(data_dir / OWN_OBJECTS), lambda: defaults.camera_up, lambda: defaults.photos,
                    lambda: defaults.toward, lambda: defaults.wedge, lambda: defaults.south).parts(), "new_stack": _new_stack}
    except ImportError as exc:
        blocked = f"Star solving cannot be loaded: {exc}"
    return Parts(open_mount, open_camera, **solving, sun_alt=_sun_alt, place=place, defaults=defaults, align_blocked=blocked, calibrate=True,
                 check_dust=_check_dust, mark_dust=_mark_dust, setups=_setups(data_dir), simulated=True)


WEDGE_STANDS = 180.0 + 23.0, 0.8, 90.0 - SIM_SITE.lat_deg + 1.6, 2.5      # a wedge set a little wrong; mount azimuth 337 is due south


def _simulated_sky(clock: Clock, angles, wedge=lambda: False):
    """The star catalogue on this computer (never in the repo), the Moon and planets, seen from the simulated site."""
    import numpy as np

    from astro_rig import pointing
    from astro_rig.sim.sky import Misalignment, SimSky
    from astro_rig.solving._astro_id import data            # the one guarded, offline way to the catalogue

    site = pointing.Site(SIM_SITE.lat_deg, SIM_SITE.lon_deg)
    cat = data.hipparcos()
    ra, dec = cat.at_epoch(SIM_START.year + SIM_START.timetuple().tm_yday / 365.25)
    bodies = [pointing.body_radec(name, site, clock()) for name in SIM_BODIES]
    known: list = [None, None]                               # when, matrix

    def horizon():
        now = clock()
        if known[0] is None or now - known[0] > timedelta(seconds=1):      # the sky turns 15" in a second
            eq = np.radians([pointing.altaz_to_radec(az, alt, site, now) for az, alt in ((0, 0), (90, 0), (0, 90))])
            r, d = eq[:, 0], eq[:, 1]
            known[:] = [now, np.stack([np.cos(d) * np.cos(r), np.cos(d) * np.sin(r), np.sin(d)])]
        return known[1]
    return SimSky(np.r_[ra, [b.ra_deg for b in bodies]], np.r_[dec, [b.dec_deg for b in bodies]],
                  np.r_[cat.vmag, list(SIM_BODIES.values())], horizon, angles,
                  lambda: Misalignment(*WEDGE_STANDS) if wedge() else Misalignment())
