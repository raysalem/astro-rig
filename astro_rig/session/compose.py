"""The one place that chooses which parts a session runs with."""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .runs import Clock, SolvedPoint
from .session import Parts, Session
from .worker import SessionError, plain

NOT_CHECKED = "Not checked on the real mount yet."
NO_CATALOGUE = ("The star catalogue is not on this computer, so the simulated stars are random "
                "and cannot be solved.")
ALIGN_LOW, ALIGN_HIGH = 30.0, 75.0     # heights of the alignment photos: a wide lens must not look at the ground
SIM_SITE = (40.0, 0.0)                                       # latitude, longitude: nobody's home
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
    return Parts(open_mount, open_camera, setups=_setups(data_dir), align_blocked=NOT_CHECKED)


def _setups(data_dir: Path):
    try:
        from astro_rig.camera import SetupStore
    except ImportError:
        return None
    return SetupStore(data_dir / "setups")


@dataclass(frozen=True)
class FittedModel:
    """pointing.AlignmentModel as the session sees it."""
    model: object
    error_deg: float
    notes: tuple[str, ...]


def solving_parts(site: tuple[float, float], clock: Clock, clock_confirmed: bool) -> dict:
    """The Parts that need stars, a site (latitude, longitude) and a clock. ImportError if a package is missing."""
    from astro_rig import annotate, pointing
    from astro_rig.solving import Solver
    solver, here = Solver(), pointing.Site(*site)

    def plan(az: float, alt: float) -> list[tuple[float, float]]:
        sun = pointing.sun_position(here, clock())
        try:
            found = pointing.choose_points(*sun, ALIGN_LOW, ALIGN_HIGH, current_az_deg=az, current_alt_deg=alt)
        except pointing.PlanError as exc:
            raise SessionError(plain(exc, "alignment")) from exc
        return [(p.mount_az, p.mount_alt) for p in found]

    def sun_check(from_az: float, from_alt: float, to_az: float, to_alt: float) -> str:
        # Until an aligned GoTo exists, nobody knows which way the mount's zero points: 180 = any direction.
        if pointing.slew_sun_safe(from_az, from_alt, to_az, to_alt, *pointing.sun_position(here, clock()),
                                  az_uncertainty_deg=180.0):
            return ""
        return "Not moved: the way there may come too close to the Sun."

    def fit_model(points: list[SolvedPoint]) -> FittedModel:
        seen = []
        for p in points:
            sky = pointing.radec_to_altaz(p.solved.ra_deg, p.solved.dec_deg, here, p.when)
            seen.append(pointing.Point(p.az_deg, p.alt_deg, sky.az_deg, sky.alt_deg))
        try:
            model = pointing.fit(seen)
        except pointing.FitError as exc:
            raise SessionError(plain(exc, "alignment")) from exc
        return FittedModel(model, model.rms_deg, tuple(plain(SessionError(n), "alignment") for n in model.notes))

    def label(p: SolvedPoint) -> bytes:
        found = annotate.annotate(p.solved.solution, p.when, annotate.Site(*site), jpeg=p.shot.jpeg,
                                  clock_confirmed=clock_confirmed)
        return annotate.draw(p.shot.jpeg, found, width=1600)
    return {"solve": lambda jpeg, shot, cancel: solver.solve(jpeg, shot, cancel=cancel),
            "plan": plan, "sun_check": sun_check, "fit_model": fit_model, "label": label}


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
        sky = None if blocked else _simulated_sky(clock, lambda: opened[0].port.angles() if opened else (0.0, 0.0))
        return SimCamera(sky=sky, clock=clock)

    blocked, solving = "", {}
    try:
        from astro_rig.solving import HIPPARCOS, missing
        if missing([HIPPARCOS]):
            blocked = NO_CATALOGUE
        else:
            solving = solving_parts(SIM_SITE, clock, clock_confirmed=True)
    except ImportError as exc:
        blocked = f"Star solving cannot be loaded: {exc}"
    return Parts(open_mount, open_camera, **solving, clock=clock, align_blocked=blocked,
                 setups=_setups(data_dir), simulated=True)


def _simulated_sky(clock: Clock, angles):
    """The star catalogue on this computer (never in the repo), the Moon and planets, seen from the simulated site."""
    import numpy as np

    from astro_rig import pointing
    from astro_rig.sim.sky import SimSky
    from astro_rig.solving._astro_id import data            # the one guarded, offline way to the catalogue

    site = pointing.Site(*SIM_SITE)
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
                  np.r_[cat.vmag, list(SIM_BODIES.values())], horizon, angles)
