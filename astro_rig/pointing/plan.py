"""Which mount positions to photograph for alignment, and in what order.

Azimuth here has two forms. `mount_az` is 0..360 as the mount reads it. `travel_deg` is how far
the cable is turned from untwisted, and it stays within +/- TRAVEL_LIMIT_DEG. The two need not
agree (after an app restart the mount still reads its old azimuth while travel starts again at 0),
so both are given for the current position and travel moves by the same steps as the reading.
Every step is under 180 degrees, so a GoTo that takes the shortest way goes the planned way.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .sky import (ALT_UNCERTAINTY_DEG, SUN_EXCLUSION_DEG, slew_sun_safe, sun_safe, wrap180,
                  wrap360)

TRAVEL_LIMIT_DEG = 270.0
MAX_STEP_DEG = 170.0
# heights as fractions of the allowed band, varied so the fit can tell its terms apart
HEIGHTS = (0.2, 0.8, 0.35, 0.95, 0.55)
MIN_BAND_DEG = 10.0
COUNTS = (3, 4, 5, 7, 9)          # up_and_around: one up, the others 90 (two sides only), 120, 90, 60 or 45 degrees apart
ONE_SIDE_DEG = 120.0             # up_and_around towards open sky: from the first side photo to the last (90 for two)
THREE_LOW_DEG = 50.0              # higher than this, three photos are too close together for the fit
AROUND = (0.0, 10.0, 3.0, 14.0)    # up_and_around: degrees above the lowest photo


class PlanError(ValueError):
    """No safe set of points. str() is the reason, in words for the screen."""


@dataclass(frozen=True)
class PlanPoint:
    mount_az: float
    mount_alt: float
    travel_deg: float


def choose_points(sun_az_deg: float, sun_alt_deg: float, alt_floor_deg: float,
                  alt_ceiling_deg: float, *, current_az_deg: float, current_alt_deg: float,
                  current_travel_deg: float = 0.0, count: int = 5, az_zero_deg: float = 0.0,
                  az_uncertainty_deg: float = 180.0,
                  alt_uncertainty_deg: float = ALT_UNCERTAINTY_DEG,
                  exclusion_deg: float = SUN_EXCLUSION_DEG) -> list[PlanPoint]:
    """Alignment positions in mount angles, in the order to visit them.

    current_az_deg and current_alt_deg are what the mount reads now (359.999 is -0.001);
    current_travel_deg is the cable turn, 0 if not known to be anything else.
    az_zero_deg is the true azimuth the mount's 0 is believed to point at, az_uncertainty_deg how
    far that may be off, alt_uncertainty_deg how far its altitude readings may be off. The default, 180 (not known), is the safe one: with the Sun up it then
    keeps the whole plan above or below the Sun's height. Each position and each slew between them
    (and the one from the current position) stays clear of the Sun. Raises PlanError.
    """
    if not all(map(math.isfinite, (sun_az_deg, sun_alt_deg, alt_floor_deg, alt_ceiling_deg,
                                   current_az_deg, current_alt_deg, current_travel_deg,
                                   az_zero_deg, az_uncertainty_deg, alt_uncertainty_deg,
                                   exclusion_deg))):
        raise PlanError("an angle is missing or unreadable, so nothing can be checked against the Sun")
    if min(az_uncertainty_deg, alt_uncertainty_deg, exclusion_deg) < 0:
        raise PlanError("an uncertainty or the Sun exclusion is negative")
    current_alt_deg = wrap180(current_alt_deg)
    if not alt_floor_deg < alt_ceiling_deg <= 90:
        raise PlanError("the altitude floor must be below the ceiling, and the ceiling at most 90")
    if count < 3:
        raise PlanError("alignment needs at least 3 points")
    if abs(current_travel_deg) > TRAVEL_LIMIT_DEG:
        raise PlanError("the mount is already turned past the cable limit: unwind it first")

    sun = (sun_az_deg, sun_alt_deg)
    rule = dict(exclusion_deg=exclusion_deg, az_uncertainty_deg=az_uncertainty_deg,
                alt_uncertainty_deg=alt_uncertainty_deg)
    keep_off = exclusion_deg + alt_uncertainty_deg
    # the whole range first, then only under or only over the Sun, so no slew crosses its height
    bands = [(alt_floor_deg, alt_ceiling_deg),
             (alt_floor_deg, min(alt_ceiling_deg, sun_alt_deg - keep_off)),
             (max(alt_floor_deg, sun_alt_deg + keep_off), alt_ceiling_deg)]
    if not sun_safe(current_az_deg + az_zero_deg, current_alt_deg, *sun, **rule):
        raise PlanError("the optic is, or may be, within the Sun's exclusion zone now, so no first slew "
                        "can be checked: cap the optic, say which way the mount points, or wait")
    spacing = 360.0 / count

    for low, high in bands:
        if high - low < min(MIN_BAND_DEG, alt_ceiling_deg - alt_floor_deg):
            continue
        best: tuple[float, list[PlanPoint]] | None = None
        for turn in range(0, int(spacing), 4):
            chosen: list[tuple[float, float]] = []
            penalty = 0.0
            for k in range(count):
                found = None
                for shift in (0.0, -12.0, 12.0, -24.0, 24.0):
                    az = wrap360(turn + k * spacing + shift)
                    wanted = HEIGHTS[k % len(HEIGHTS)]
                    for part in (wanted, 0.5, 0.2, 0.8, 0.0, 1.0):
                        alt = low + part * (high - low)
                        if sun_safe(az + az_zero_deg, alt, *sun, **rule):
                            found = (az, alt)
                            penalty += abs(shift) + abs(part - wanted) * (high - low)
                            break
                    if found:
                        break
                if not found:
                    break
                chosen.append(found)
            if len(chosen) < count:
                continue
            for first in range(count):
                for direction in (1, -1):
                    order = [chosen[(first + direction * i) % count] for i in range(count)]
                    route = _walk(order, direction, current_az_deg, current_travel_deg,
                                  current_alt_deg, sun, az_zero_deg, rule)
                    if route and (best is None or route[0] + penalty < best[0]):
                        best = (route[0] + penalty, route[1])
        if best:
            return best[1]
    raise PlanError("no set of points stays clear of the Sun within the altitude limits and cable "
                    "travel; say which way the mount points, change the limits, or wait for sunset")


def up_and_around(sun_az_deg: float, sun_alt_deg: float, low_deg: float, up_deg: float, *,
                  current_az_deg: float, current_alt_deg: float, current_travel_deg: float = 0.0,
                  count: int = 5, toward_deg: float | None = None) -> list[PlanPoint]:
    """First as far up as allowed, where there is the most sky, then count - 1 directions evenly around, at least
    low_deg up. Their heights differ, so the fit can tell its terms apart. The same Sun and cable rules as
    choose_points, for a mount that does not know where north is. With toward_deg, a mount azimuth, the side photos
    stay on that side, ONE_SIDE_DEG wide, for a place with a house or trees. Raises PlanError."""
    angles = (sun_az_deg, sun_alt_deg, low_deg, up_deg, current_az_deg, current_alt_deg, current_travel_deg, toward_deg or 0.0)
    if count not in COUNTS:
        raise PlanError(f"the number of photos can be {COUNTS}")
    if not all(map(math.isfinite, angles)) or not low_deg < up_deg <= 90:
        raise PlanError("an angle is missing or the lowest photo is not below the highest")
    if count == 3:
        low_deg = min(low_deg, THREE_LOW_DEG)
    sun = (sun_az_deg, sun_alt_deg)
    rule = dict(exclusion_deg=SUN_EXCLUSION_DEG, az_uncertainty_deg=180.0, alt_uncertainty_deg=ALT_UNCERTAINTY_DEG)
    up = (wrap360(current_az_deg), up_deg)
    best = None
    sides = count - 1
    apart = 360 // sides if sides > 2 else 90          # two opposite sides and the top would lie on one line
    if toward_deg is None:
        starts = [current_az_deg + turn for turn in range(0, apart if sides > 2 else 360, 5)]
        ways = [(first, direction) for first in range(sides) for direction in (1, -1)]
    else:
        apart = ONE_SIDE_DEG / (sides - 1) if sides > 2 else 90
        starts, ways = [toward_deg - apart * (sides - 1) / 2], [(0, 1), (sides - 1, -1)]     # from one end to the other
    for start in starts:
        around = [(wrap360(start + apart * k), min(low_deg + more, max(low_deg, up_deg - 5.0)))
                  for k, more in enumerate(AROUND[i % len(AROUND)] for i in range(sides))]
        for first, direction in ways:
            order = [up] + [around[(first + direction * i) % sides] for i in range(sides)]
            if not all(sun_safe(az, alt, *sun, **rule) for az, alt in order):
                continue
            route = _walk(order, direction, current_az_deg, current_travel_deg, wrap180(current_alt_deg),
                          sun, 0.0, rule, free=2)
            if route and (best is None or route[0] < best[0]):
                best = route
    if best:
        return best[1]
    if toward_deg is not None:
        raise PlanError("the photos on that side do not stay clear of the Sun within the cable travel: choose another "
                        "direction, or all around")
    raise PlanError("no way up and around stays clear of the Sun within the cable travel")


def _walk(order, direction, reading, travel, alt, sun, az_zero, rule, free=1):
    """Slew time (as degrees of the slower axis) and the points, or None if a rule is broken. The first `free` steps
    may go either way round, the others only in `direction`."""
    cost, points = 0.0, []
    for i, (az, to_alt) in enumerate(order):
        here = wrap360(reading)
        if i < free:
            step = wrap180(az - here)
        else:
            step = direction * wrap360(direction * (az - here))
        if abs(step) > MAX_STEP_DEG or abs(travel + step) > TRAVEL_LIMIT_DEG:
            return None
        if not slew_sun_safe(here + az_zero, alt, az + az_zero, to_alt, *sun,
                             az_travel_deg=step, **rule):
            return None
        cost += max(abs(step), abs(to_alt - alt))
        reading, travel, alt = az, travel + step, to_alt
        points.append(PlanPoint(az, to_alt, travel))
    return cost, points
