"""A mount that stands on a wedge: its axis points at the pole of the sky, so one motor alone follows the stars.

`nominal` is where such a mount points before it is aligned, good to some degrees. `around` plans the alignment photos
with it in real sky directions, because "up" on the mount is not up any more. Nothing here knows the Sun: by day a
mount on a wedge does not move by itself.
"""
from __future__ import annotations

import math

import numpy as np

from .model import AlignmentModel
from .plan import AROUND, COUNTS, ONE_SIDE_DEG, THREE_LOW_DEG, TRAVEL_LIMIT_DEG, PlanError, PlanPoint
from .sky import wrap180, wrap360

UP_DEG = 88.0                   # the first photo; at 90 the direction would mean nothing
SPARE_DEG = 1.0                 # to the mount's own limits
RAISE_DEG = 25.0                # a photo the mount cannot reach so low is taken up to this much higher


def nominal(lat_deg: float, south_az_deg: float) -> AlignmentModel:
    """The wedge is set to the latitude. `south_az_deg` is what the mount says while the camera looks along the
    meridian towards the equator: due south, or due north in the southern half of the world."""
    lat = math.radians(abs(lat_deg))
    side = 1.0 if lat_deg >= 0 else -1.0
    axis = np.array([side * math.cos(lat), 0.0, math.sin(lat)])           # north, east, up
    zero = np.array([-side * math.sin(lat), 0.0, math.cos(lat)])          # the meridian, a right angle from the axis
    a = math.radians(south_az_deg)
    x = math.cos(a) * zero - math.sin(a) * np.cross(axis, zero)
    rotation = np.column_stack([x, np.cross(axis, x), axis])
    return AlignmentModel(rotation=tuple(tuple(float(v) for v in row) for row in rotation), alt_offset_deg=0.0, cone_deg=0.0,
                          terms=("nominal",), errors_deg=(), rejected=(), rms_deg=0.0, notes=())


def around(model: AlignmentModel, south_az_deg: float, low_deg: float, floor_deg: float, ceiling_deg: float, *,
           current_az_deg: float, current_travel_deg: float, count: int = 5, toward_deg: float | None = None) -> list[PlanPoint]:
    """First straight up in the sky, then count - 1 directions around, at least low_deg up. toward_deg is a mount
    azimuth: the side photos then stay around the place in the sky the camera sees there. Raises PlanError."""
    angles = (south_az_deg, low_deg, floor_deg, ceiling_deg, current_az_deg, current_travel_deg, toward_deg or 0.0)
    if count not in COUNTS or not all(map(math.isfinite, angles)):
        raise PlanError("an angle is missing or the number of photos is not possible")
    if count == 3:
        low_deg = min(low_deg, THREE_LOW_DEG)
    south = current_travel_deg + wrap180(south_az_deg - current_az_deg)   # the cable turn there
    if abs(south) > TRAVEL_LIMIT_DEG:
        south -= math.copysign(360.0, south)
    sides = count - 1

    def reach(sky_az: float, sky_alt: float) -> PlanPoint | None:
        for more in np.arange(0.0, RAISE_DEG + 1, 2.5):
            if sky_alt + more > UP_DEG:
                break
            to = model.sky_to_mount(sky_az, sky_alt + more)
            travel = south + wrap180(to.az_deg - south_az_deg)            # half a turn from the meridian at most
            if to.exact and floor_deg + SPARE_DEG <= to.alt_deg <= ceiling_deg - SPARE_DEG and abs(travel) <= TRAVEL_LIMIT_DEG:
                return PlanPoint(to.az_deg, to.alt_deg, travel)
        return None

    top = reach(180.0 if model.rotation[0][2] >= 0 else 0.0, UP_DEG)
    if toward_deg is None:
        apart = 360 // sides if sides > 2 else 90
        starts = range(0, 360 if sides <= 2 else apart, 5)
    else:
        apart = ONE_SIDE_DEG / (sides - 1) if sides > 2 else 90.0
        there = min((model.mount_to_sky(toward_deg, alt) for alt in np.arange(floor_deg, ceiling_deg, 2.0)),
                    key=lambda seen: abs(seen[1] - low_deg - 10.0))              # that way, about as high as the photos
        starts = [there[0] - apart * (sides - 1) / 2]
    best = None
    for start in starts if top else ():
        found = [reach(wrap360(start + apart * k), low_deg + AROUND[k % len(AROUND)]) for k in range(sides)]
        if not all(found):
            continue
        for order in (sorted(found, key=lambda p: p.travel_deg), sorted(found, key=lambda p: -p.travel_deg)):
            here, cost, route = current_travel_deg, 0.0, [top, *order]
            for p in route:
                step = p.travel_deg - here
                other = here + step - math.copysign(360.0, step)
                if abs(step) >= 179.0 and abs(other) <= TRAVEL_LIMIT_DEG + 1:      # the mount goes the short way: that would be the other one
                    break
                cost, here = cost + abs(step), p.travel_deg
            else:
                if best is None or cost < best[0]:
                    best = cost, route
    if best:
        return best[1]
    raise PlanError("the mount cannot reach enough sky " + ("on that side" if toward_deg is not None else "around")
                    + " from the wedge: check that it was confirmed facing " + ("south" if model.rotation[0][2] >= 0 else "north")
                    + ", or choose fewer photos or another direction")


def turning_deg_s(model: AlignmentModel, lat_deg: float, sky_az: float, sky_alt: float, sky_deg_s: float) -> float:
    """How fast the picture turns about its middle while the mount follows. 0 when the axis points at the pole."""
    lat = math.radians(lat_deg)
    pole = np.array([math.cos(lat), 0.0, math.sin(lat)])
    axis = np.array(model.rotation)[:, 2]
    a, h = math.radians(sky_az), math.radians(sky_alt)
    there = np.array([math.cos(h) * math.cos(a), math.cos(h) * math.sin(a), math.sin(h)])

    def angle(d) -> float:                       # at d, between the ways to the pole and to the mount's axis
        return math.atan2(d @ np.cross(pole, axis), pole @ axis - (pole @ d) * (axis @ d))
    turn = math.radians(sky_deg_s * 30.0)        # half a minute either way
    k = lambda v, t: v * math.cos(t) + np.cross(pole, v) * math.sin(t) + pole * (pole @ v) * (1 - math.cos(t))
    return abs(wrap180(math.degrees(angle(k(there, turn)) - angle(k(there, -turn))))) / 60.0
