"""The mount model: what the motors count -> where the optic really points.

    sky = R . optic(mount_az, mount_alt + alt_offset, cone)

R is a proper rotation (det +1): it covers an unknown azimuth zero and a base that is not level.
alt_offset is the altitude index error (the mount's altitude zero is not level); cone is the
optic (camera) not square to the altitude axis. Not modelled: non-perpendicular axes, flexure,
backlash, gear error; they show up in the point errors.

Assumes both mount angles count the same way round as the sky's (azimuth clockwise seen from
above, altitude up). A mirrored axis is reported, not corrected.

Which terms are fitted:
  rotation    always; needs MIN_POINTS (3)
  alt_offset  from OFFSET_MIN_POINTS (3) points: the power-on altitude zero is often degrees off
  cone        from CONE_MIN_POINTS (5) points
and each extra term only if the points' geometry pins it down: its uncertainty may be at most
MAX_AMPLIFICATION times the error of a single point.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence

import numpy as np

from .sky import Site, radec_to_altaz, wrap180, wrap360

MIN_POINTS = 3
OFFSET_MIN_POINTS = 3
CONE_MIN_POINTS = 5
MAX_AMPLIFICATION = 3.0
MIN_SEPARATION_DEG = 30.0        # the two farthest points
MIN_OFF_CIRCLE_DEG = 1.0         # rms distance of the points from one great circle
OUTLIER_FLOOR_DEG = 1.0          # a point is never thrown out for less than this
MAX_RMS_DEG = 1.0                # a worse fit is not used for pointing
ZENITH_DEG = 0.01                # this close to the mount's pole its azimuth means nothing


class FitError(ValueError):
    """The points cannot give a model. str() is the reason, in words for the screen."""


@dataclass(frozen=True)
class Point:
    mount_az: float
    mount_alt: float             # 359.999 is read as -0.001
    sky_az: float                # true angles at the moment of the photo (sky.radec_to_altaz)
    sky_alt: float


@dataclass(frozen=True)
class MountTarget:
    az_deg: float                # 0..360
    alt_deg: float               # -180..180
    exact: bool                  # False: the cone error keeps the optic off this spot by < cone_deg
    az_free: bool                # True: at the mount's zenith, az_deg is the caller's `near_az`


def _unit(az_deg, alt_deg) -> np.ndarray:
    """North, east, up."""
    a, h = np.radians(az_deg), np.radians(alt_deg)
    return np.stack([np.cos(h) * np.cos(a), np.cos(h) * np.sin(a), np.sin(h)], axis=-1)


def _optic(az: np.ndarray, alt: np.ndarray, offset: float, cone: float) -> np.ndarray:
    """Optic direction in the mount's own frame. az, alt in radians."""
    h = alt + offset
    x, y = math.cos(cone) * np.cos(h), np.full_like(h, math.sin(cone))
    return np.stack([x * np.cos(az) - y * np.sin(az),
                     x * np.sin(az) + y * np.cos(az),
                     math.cos(cone) * np.sin(h)], axis=-1)


def _wahba(mount: np.ndarray, sky: np.ndarray) -> np.ndarray:
    """The proper rotation R that best gives sky = R . mount."""
    u_, _, vt = np.linalg.svd(sky.T @ mount)
    return u_ @ np.diag([1.0, 1.0, np.sign(np.linalg.det(u_ @ vt))]) @ vt


def _angles_between(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.degrees(np.arctan2(np.linalg.norm(np.cross(a, b), axis=-1), np.sum(a * b, axis=-1)))


@dataclass
class _Solution:
    R: np.ndarray
    offset: float                # radians
    cone: float
    terms: tuple[str, ...]
    errors: np.ndarray           # degrees, of the points fitted

    @property
    def rms(self) -> float:
        return float(np.sqrt(np.mean(self.errors ** 2)))


def _solve(az, alt, sky, terms: tuple[str, ...]) -> _Solution:
    """Least squares. For given offset and cone the best rotation is closed form, so only those two
    are iterated (Levenberg-Marquardt)."""
    free = [name in terms for name in ("alt_offset", "cone")]

    def full(x):
        it = iter(x)
        return [next(it) if f else 0.0 for f in free]

    def residual(x):
        m = _optic(az, alt, *full(x))
        R = _wahba(m, sky)
        return (m @ R.T - sky).ravel(), R

    x = np.zeros(sum(free))
    if free[0]:                  # the altitude zero can be far off: start from the best coarse guess
        starts = []
        for guess in np.radians(np.arange(-120, 121, 10)):
            trial = x.copy()
            trial[0] = guess
            starts.append((np.sum(residual(trial)[0] ** 2), guess))
        x[0] = min(starts)[1]
    r, R = residual(x)
    damping = 1e-3
    for _ in range(100):
        if not len(x):
            break
        J = np.column_stack([(residual(x + d)[0] - r) / 1e-7 for d in np.eye(len(x)) * 1e-7])
        step = -np.linalg.solve(J.T @ J + damping * np.eye(len(x)), J.T @ r)
        r_new, R_new = residual(x + step)
        if r_new @ r_new < r @ r:
            x, r, R, damping = x + step, r_new, R_new, damping / 10
            if np.abs(step).max() < 1e-9:
                break
        else:
            damping *= 10
            if damping > 1e6:
                break
    offset, cone = full(x)
    errors = _angles_between(_optic(az, alt, offset, cone) @ R.T, sky)
    return _Solution(R, offset, cone, terms, errors)


def _amplification(az, alt, sol: _Solution) -> dict[str, float]:
    """How many times a point's error each extra term's uncertainty is."""
    pred = _optic(az, alt, sol.offset, sol.cone) @ sol.R.T
    # a small rotation w moves every predicted vector by w x p
    cols = [np.cross(axis, pred).ravel() for axis in np.eye(3)]
    for name in sol.terms[1:]:
        d_off, d_cone = (1e-6, 0.0) if name == "alt_offset" else (0.0, 1e-6)
        moved = _optic(az, alt, sol.offset + d_off, sol.cone + d_cone) @ sol.R.T
        cols.append((moved - pred).ravel() / 1e-6)
    J = np.column_stack(cols)
    _, s, vt = np.linalg.svd(J, full_matrices=False)
    spread = np.sqrt(np.sum((vt.T / np.maximum(s, 1e-12)) ** 2, axis=1))
    return {name: float(spread[3 + i]) for i, name in enumerate(sol.terms[1:])}


def _best(az, alt, sky, count: int) -> _Solution:
    """Fit with as many terms as `count` points allow and the geometry supports."""
    terms = ["rotation"]
    if count >= OFFSET_MIN_POINTS:
        terms.append("alt_offset")
    if count >= CONE_MIN_POINTS:
        terms.append("cone")
    while True:
        sol = _solve(az, alt, sky, tuple(terms))
        weak = [t for t, v in _amplification(az, alt, sol).items() if v > MAX_AMPLIFICATION]
        if not weak:
            return sol
        terms.remove("cone" if "cone" in terms else weak[0])


def _geometry_problem(sky: np.ndarray) -> str | None:
    widest = max(_angles_between(sky, v).max() for v in sky)
    if widest < MIN_SEPARATION_DEG:
        return (f"the points are too close together: the farthest two are {widest:.0f} degrees apart, "
                f"at least {MIN_SEPARATION_DEG:.0f} are needed")
    off = math.degrees(math.asin(min(1.0, np.linalg.svd(sky, compute_uv=False)[-1]
                                     / math.sqrt(len(sky)))))
    if off < MIN_OFF_CIRCLE_DEG:
        return ("the points lie almost on one line across the sky; "
                "add one well to the side, at a different azimuth and height")
    return None


def _find_outlier(az, alt, sky, used: list[int]) -> int | None:
    """The one point the others agree against, or None if no point stands out."""
    trials = []
    for i in used:
        rest = [j for j in used if j != i]
        if _geometry_problem(sky[rest]):
            continue
        # keep the terms of the full set, so a real offset or cone does not look like a bad point
        sol = _best(az[rest], alt[rest], sky[rest], len(used))
        pred = _optic(az[i:i + 1], alt[i:i + 1], sol.offset, sol.cone) @ sol.R.T
        trials.append((sol.rms, float(_angles_between(pred, sky[i:i + 1])[0]), i))
    if not trials:
        return None
    trials.sort()
    rms, miss, i = trials[0]
    clear = len(trials) == 1 or trials[1][0] > 2 * rms
    return i if clear and miss > max(OUTLIER_FLOOR_DEG, 4 * rms) else None


@dataclass(frozen=True)
class AlignmentModel:
    rotation: tuple[tuple[float, float, float], ...]   # mount frame -> sky, north/east/up
    alt_offset_deg: float        # add to the mount altitude
    cone_deg: float
    terms: tuple[str, ...]       # what was fitted
    errors_deg: tuple[float, ...]    # one per point given, rejected ones included
    rejected: tuple[int, ...]    # indexes of the points left out
    rms_deg: float               # over the points used
    notes: tuple[str, ...]       # plain words for the screen

    @property
    def tilt_deg(self) -> float:
        """How far the mount's vertical axis is from vertical."""
        return float(_angles_between(np.array(self.rotation)[:, 2], np.array([0.0, 0.0, 1.0])))

    @property
    def looks_up(self) -> bool:
        return self.alt_offset_deg > 45.0

    def mount_to_sky(self, mount_az: float, mount_alt: float) -> tuple[float, float]:
        m = _optic(np.radians([mount_az]), np.radians([wrap180(mount_alt)]),
                   math.radians(self.alt_offset_deg), math.radians(self.cone_deg))[0]
        n, e, up = np.array(self.rotation) @ m
        return wrap360(math.degrees(math.atan2(e, n))), math.degrees(math.atan2(up, math.hypot(n, e)))

    def sky_to_mount(self, sky_az: float, sky_alt: float, near_az: float = 0.0) -> MountTarget:
        """Mount angles that put the optic on a sky position.

        Of the two solutions the one within the mount's reach: with a camera that looks up while the mount says 0
        that is the one past the mount's zenith, where a higher mount means a lower camera.
        Within ZENITH_DEG of the mount's own zenith any azimuth does, so `near_az` (give the
        current mount azimuth) is returned and nothing spins.
        """
        x, y, z = np.array(self.rotation).T @ _unit(sky_az, sky_alt)
        cone = math.radians(self.cone_deg)
        s = z / math.cos(cone)
        exact = abs(s) <= 1.0 + 1e-12
        total = math.asin(max(-1.0, min(1.0, s)))
        if self.looks_up:
            total = math.pi - total
        az_free = math.degrees(math.atan2(math.hypot(x, y), abs(z))) < ZENITH_DEG
        if az_free:
            az = near_az
        else:
            az = math.degrees(math.atan2(y, x) - math.atan2(math.sin(cone),
                                                           math.cos(cone) * math.cos(total)))
        return MountTarget(wrap360(az), wrap180(math.degrees(total) - self.alt_offset_deg),
                           exact, az_free)

    def tracking_rates(self, ra_deg: float, dec_deg: float, site: Site,
                       when: datetime) -> tuple[float, float]:
        """(azimuth, altitude) MOTOR rates in deg/s that keep a J2000 position centred."""
        step = timedelta(seconds=1)
        here = self.sky_to_mount(*radec_to_altaz(ra_deg, dec_deg, site, when))
        a, b = (self.sky_to_mount(*radec_to_altaz(ra_deg, dec_deg, site, t), near_az=here.az_deg)
                for t in (when - step, when + step))
        return wrap180(b.az_deg - a.az_deg) / 2.0, wrap180(b.alt_deg - a.alt_deg) / 2.0


def fit(points: Sequence[Point], max_rms_deg: float = MAX_RMS_DEG) -> AlignmentModel:
    """Fit a model, leaving out a point that the others contradict. Raises FitError."""
    if len(points) < MIN_POINTS:
        raise FitError(f"{len(points)} solved point(s): at least {MIN_POINTS} are needed")
    raw = np.array([(p.mount_az, p.mount_alt, p.sky_az, p.sky_alt) for p in points], dtype=float)
    if not np.isfinite(raw).all():
        raise FitError("a point has a missing or unreadable angle")
    az = np.radians(raw[:, 0])
    alt = np.radians([wrap180(a) for a in raw[:, 1]])
    sky = _unit(raw[:, 2], raw[:, 3])
    problem = _geometry_problem(sky) or _geometry_problem(_optic(az, alt, 0.0, 0.0))
    if problem:
        raise FitError(problem)

    used = list(range(len(points)))
    rejected: list[int] = []
    # up to a third of the points may go, and four must be there to tell which one is wrong
    while len(used) > MIN_POINTS and len(rejected) < len(points) // 3:
        bad = _find_outlier(az, alt, sky, used)
        if bad is None:
            break
        used.remove(bad)
        rejected.append(bad)

    sol = _best(az[used], alt[used], sky[used], len(used))
    if sol.rms > max_rms_deg:
        mirrored = _best(-az[used], alt[used], sky[used], len(used))
        if mirrored.rms < sol.rms / 5:
            raise FitError("the mount's azimuth seems to count the other way round from the sky's")
        raise FitError(f"the points disagree by {sol.rms:.1f} degrees (at most {max_rms_deg:g}): check "
                       "that the mount was not pushed, the site and clock are right and the optic "
                       "started level, then align again")

    if abs(wrap180(math.degrees(sol.offset))) > 135.0:     # turned over by half a turn is the same as a mirrored azimuth
        raise FitError("the mount's azimuth seems to count the other way round from the sky's")

    pred = _optic(az, alt, sol.offset, sol.cone) @ sol.R.T
    errors = tuple(float(e) for e in _angles_between(pred, sky))
    notes = [f"point {i + 1} left out: it is {errors[i]:.2f} degrees from where the others put it"
             for i in sorted(rejected)]
    if len(used) < CONE_MIN_POINTS:
        notes.append(f"only {len(used)} points used: the real pointing error is likely larger than "
                     "the one shown, add points")
    if "alt_offset" not in sol.terms:
        notes.append("altitude zero not fitted: needs more points, better spread")
    if "cone" not in sol.terms:
        notes.append("camera squareness not fitted: needs more points, at more different heights")
    return AlignmentModel(
        rotation=tuple(tuple(float(v) for v in row) for row in sol.R),
        alt_offset_deg=math.degrees(sol.offset), cone_deg=math.degrees(sol.cone), terms=sol.terms,
        errors_deg=errors, rejected=tuple(sorted(rejected)), rms_deg=sol.rms, notes=tuple(notes))
