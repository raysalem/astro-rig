"""Which mount positions to photograph for alignment, and in what order.

Azimuth here has two forms: `mount_az` is 0..360 as the mount reads it; `travel_deg` is the same
direction unwrapped, counted from where the cable is not twisted (power-on), and it stays within
+/- TRAVEL_LIMIT_DEG. Every step is under 180 degrees, so a GoTo that takes the shortest way goes
the planned way.
"""
from __future__ import annotations

from dataclasses import dataclass

from .sky import SUN_EXCLUSION_DEG, slew_sun_safe, sun_safe, wrap180, wrap360

TRAVEL_LIMIT_DEG = 270.0
MAX_STEP_DEG = 170.0
# heights as fractions of the allowed band, varied so the fit can tell its terms apart
HEIGHTS = (0.2, 0.8, 0.35, 0.95, 0.55)
MIN_BAND_DEG = 10.0


class PlanError(ValueError):
    """No safe set of points. str() is the reason, in words for the screen."""


@dataclass(frozen=True)
class PlanPoint:
    mount_az: float
    mount_alt: float
    travel_deg: float


def choose_points(sun_az_deg: float, sun_alt_deg: float, alt_floor_deg: float,
                  alt_ceiling_deg: float, *, count: int = 5, current_travel_deg: float = 0.0,
                  current_alt_deg: float = 0.0, az_zero_deg: float = 0.0,
                  az_uncertainty_deg: float = 180.0,
                  exclusion_deg: float = SUN_EXCLUSION_DEG) -> list[PlanPoint]:
    """Alignment positions in mount angles, in the order to visit them.

    az_zero_deg is the true azimuth the mount's 0 is believed to point at, az_uncertainty_deg how
    far that may be off. The default, 180 (not known), is the safe one: with the Sun up it then
    keeps the whole plan above or below the Sun's height. Each position and each slew between them
    (and the one from the current position) stays clear of the Sun. Raises PlanError.
    """
    if not alt_floor_deg < alt_ceiling_deg <= 90:
        raise PlanError("the altitude floor must be below the ceiling, and the ceiling at most 90")
    if count < 3:
        raise PlanError("alignment needs at least 3 points")
    if abs(current_travel_deg) > TRAVEL_LIMIT_DEG:
        raise PlanError("the mount is already turned past the cable limit: unwind it first")

    sun = (sun_az_deg, sun_alt_deg)
    rule = dict(exclusion_deg=exclusion_deg, az_uncertainty_deg=az_uncertainty_deg)
    # the whole range first, then only under or only over the Sun, so no slew crosses its height
    bands = [(alt_floor_deg, alt_ceiling_deg),
             (alt_floor_deg, min(alt_ceiling_deg, sun_alt_deg - exclusion_deg)),
             (max(alt_floor_deg, sun_alt_deg + exclusion_deg), alt_ceiling_deg)]
    if not sun_safe(current_travel_deg + az_zero_deg, current_alt_deg, *sun, **rule):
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
                    route = _walk(order, direction, current_travel_deg, current_alt_deg,
                                  sun, az_zero_deg, rule)
                    if route and (best is None or route[0] + penalty < best[0]):
                        best = (route[0] + penalty, route[1])
        if best:
            return best[1]
    raise PlanError("no set of points stays clear of the Sun within the altitude limits and cable "
                    "travel; say which way the mount points, change the limits, or wait for sunset")


def _walk(order, direction, travel, alt, sun, az_zero, rule):
    """Slew time (as degrees of the slower axis) and the points, or None if a rule is broken."""
    cost, points = 0.0, []
    for i, (az, to_alt) in enumerate(order):
        here = wrap360(travel)
        if i == 0:
            step = wrap180(az - here)
        else:
            step = direction * wrap360(direction * (az - here))
        if abs(step) > MAX_STEP_DEG or abs(travel + step) > TRAVEL_LIMIT_DEG:
            return None
        if not slew_sun_safe(here + az_zero, alt, az + az_zero, to_alt, *sun,
                             az_travel_deg=step, **rule):
            return None
        cost += max(abs(step), abs(to_alt - alt))
        travel, alt = travel + step, to_alt
        points.append(PlanPoint(az, to_alt, travel))
    return cost, points
