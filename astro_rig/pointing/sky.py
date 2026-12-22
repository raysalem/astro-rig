"""Where things are in the sky for a site and a time, and the Sun rule.

Angles are degrees as in session/ports.py: azimuth 0..360 clockwise from north, altitude -90..90.
RA/Dec are J2000 (ICRS). Times are datetimes that carry their zone.

Offline: astropy is told never to download earth-orientation (IERS) data, so it uses the table
installed with `astropy-iers-data`. Past that table's predictions UT1-UTC and polar motion are only
approximate; |UT1-UTC| stays under 0.9 s, so the worst case is about 14 arcsec (0.004 deg).
The PC clock matters as much: each second of clock error is up to 15 arcsec.

Refraction is off unless a pressure is given. Without it an object looks higher than computed:
about 0.05 deg at 20 deg altitude, 0.1 deg at 10 deg. Use the same setting for alignment and GoTo.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, NamedTuple

import numpy as np
from astropy import units as u
from astropy.coordinates import (ICRS, AltAz, EarthLocation, SkyCoord, get_body,
                                 solar_system_ephemeris)
from astropy.time import Time
from astropy.utils import iers

iers.conf.auto_download = False
iers.conf.auto_max_age = None
iers.conf.iers_degraded_accuracy = "warn"

SUN_EXCLUSION_DEG = 20.0
ALT_UNCERTAINTY_DEG = 10.0       # before alignment "level" is by eye, so altitudes are a guess too
SUN_DOWN_ALT_DEG = -1.0          # below this the whole disc is gone, refraction included
PLANETS = ("moon", "mercury", "venus", "mars", "jupiter", "saturn", "uranus", "neptune")


@dataclass(frozen=True)
class Site:
    lat_deg: float
    lon_deg: float               # east positive
    height_m: float = 0.0

    def __post_init__(self):
        if not (-90 <= self.lat_deg <= 90 and -180 <= self.lon_deg <= 360):
            raise ValueError("latitude must be -90..90 and longitude -180..360")


class AzAlt(NamedTuple):
    az_deg: float
    alt_deg: float


class RaDec(NamedTuple):
    ra_deg: float
    dec_deg: float


def wrap360(angle: float) -> float:
    r = float(angle) % 360.0
    return 0.0 if r > 360.0 - 1e-9 else r


def wrap180(angle: float) -> float:
    """-180..180; also turns a mount altitude of 359.999 into -0.001."""
    return (float(angle) + 180.0) % 360.0 - 180.0


def separation_deg(az1: float, alt1: float, az2: float, alt2: float) -> float:
    a1, h1, a2, h2 = map(math.radians, (az1, alt1, az2, alt2))
    # haversine: stays accurate for very small and very large separations
    x = math.sin((h2 - h1) / 2) ** 2 + math.cos(h1) * math.cos(h2) * math.sin((a2 - a1) / 2) ** 2
    return math.degrees(2 * math.asin(min(1.0, math.sqrt(x))))


def _time(when: datetime) -> Time:
    if when.tzinfo is None or when.utcoffset() is None:
        raise ValueError("the time needs its zone (use a UTC datetime)")
    return Time(when.astimezone(timezone.utc).replace(tzinfo=None), scale="utc")


def _frame(site: Site, t: Time, pressure_hpa: float, temperature_c: float, humidity: float) -> AltAz:
    location = EarthLocation.from_geodetic(site.lon_deg * u.deg, site.lat_deg * u.deg,
                                           site.height_m * u.m)
    return AltAz(obstime=t, location=location, pressure=pressure_hpa * u.hPa,
                 temperature=temperature_c * u.deg_C, relative_humidity=humidity,
                 obswl=0.55 * u.um)


def radec_to_altaz(ra_deg: float, dec_deg: float, site: Site, when: datetime, *,
                   pressure_hpa: float = 0.0, temperature_c: float = 10.0,
                   humidity: float = 0.5) -> AzAlt:
    frame = _frame(site, _time(when), pressure_hpa, temperature_c, humidity)
    c = SkyCoord(ra_deg * u.deg, dec_deg * u.deg, frame=ICRS()).transform_to(frame)
    return AzAlt(wrap360(c.az.deg), float(c.alt.deg))


def radecs_to_altaz(ra_deg, dec_deg, site: Site, when: datetime) -> tuple[np.ndarray, np.ndarray]:
    """Many objects at one time: arrays of azimuth and altitude (no refraction)."""
    frame = _frame(site, _time(when), 0.0, 10.0, 0.5)
    c = SkyCoord(np.asarray(ra_deg) * u.deg, np.asarray(dec_deg) * u.deg,
                 frame=ICRS()).transform_to(frame)
    return np.asarray(c.az.deg), np.asarray(c.alt.deg)


def altaz_to_radec(az_deg: float, alt_deg: float, site: Site, when: datetime, *,
                   pressure_hpa: float = 0.0, temperature_c: float = 10.0,
                   humidity: float = 0.5) -> RaDec:
    frame = _frame(site, _time(when), pressure_hpa, temperature_c, humidity)
    c = SkyCoord(az_deg * u.deg, alt_deg * u.deg, frame=frame).transform_to(ICRS())
    return RaDec(wrap360(c.ra.deg), float(c.dec.deg))


def _body(name: str, site: Site, t: Time):
    frame = _frame(site, t, 0.0, 10.0, 0.5)
    with solar_system_ephemeris.set("builtin"):
        return get_body(name, t, frame.location).transform_to(frame)


def body_altaz(name: str, site: Site, when: datetime) -> AzAlt:
    """The Sun, the Moon or a planet from astropy's built-in ephemeris (no download)."""
    if name.lower() not in ("sun", *PLANETS):
        raise ValueError(f"unknown body {name!r}")
    c = _body(name.lower(), site, _time(when))
    return AzAlt(wrap360(c.az.deg), float(c.alt.deg))


def body_radec(name: str, site: Site, when: datetime) -> RaDec:
    """The J2000 RA/Dec at which a plate solve from this site would see the body now."""
    p = body_altaz(name, site, when)
    return altaz_to_radec(p.az_deg, p.alt_deg, site, when)


def sun_position(site: Site, when: datetime) -> AzAlt:
    return body_altaz("sun", site, when)


def altaz_rates(ra_deg: float, dec_deg: float, site: Site, when: datetime) -> tuple[float, float]:
    """(azimuth, altitude) rate in deg/s. The azimuth rate grows without limit at the zenith."""
    step = timedelta(seconds=1)
    a = radec_to_altaz(ra_deg, dec_deg, site, when - step)
    b = radec_to_altaz(ra_deg, dec_deg, site, when + step)
    return wrap180(b.az_deg - a.az_deg) / 2.0, (b.alt_deg - a.alt_deg) / 2.0


# ---- rise and set ------------------------------------------------------------------------------

@dataclass(frozen=True)
class Visibility:
    up: bool
    az_deg: float
    alt_deg: float
    rises: datetime | None       # next one within 24 h, UTC
    sets: datetime | None
    always_up: bool              # for the next 24 h
    never_up: bool


def _visibility(alts: Callable[[Time], np.ndarray], now: AzAlt, when: datetime,
                horizon_deg: float) -> Visibility:
    start = when.astimezone(timezone.utc)
    step = 600.0
    seconds = np.arange(0.0, 86400.0 + step, step)
    above = alts(_time(start) + seconds * u.s) > horizon_deg
    found: dict[bool, datetime] = {}
    for i in np.flatnonzero(above[1:] != above[:-1]):
        rising = bool(above[i + 1])
        if rising in found:
            continue
        lo, hi = seconds[i], seconds[i + 1]
        while hi - lo > 1.0:
            mid = (lo + hi) / 2
            if (alts(_time(start) + np.array([mid]) * u.s)[0] > horizon_deg) == rising:
                hi = mid
            else:
                lo = mid
        found[rising] = start + timedelta(seconds=float(hi))
    return Visibility(now.alt_deg > horizon_deg, now.az_deg, now.alt_deg, found.get(True),
                      found.get(False), bool(above.all()), bool(not above.any()))


def visibility(ra_deg: float, dec_deg: float, site: Site, when: datetime,
               horizon_deg: float = 0.0) -> Visibility:
    """Is it above `horizon_deg` now, and when does it next cross it (geometric, no refraction)."""
    target = SkyCoord(ra_deg * u.deg, dec_deg * u.deg, frame=ICRS())

    def alts(t: Time) -> np.ndarray:
        return np.atleast_1d(target.transform_to(_frame(site, t, 0.0, 10.0, 0.5)).alt.deg)

    return _visibility(alts, radec_to_altaz(ra_deg, dec_deg, site, when), when, horizon_deg)


def body_visibility(name: str, site: Site, when: datetime, horizon_deg: float = 0.0) -> Visibility:
    now = body_altaz(name, site, when)

    def alts(t: Time) -> np.ndarray:
        return np.atleast_1d(_body(name.lower(), site, t).alt.deg)

    return _visibility(alts, now, when, horizon_deg)


# ---- the Sun rule ------------------------------------------------------------------------------

def sun_safe(az_deg: float, alt_deg: float, sun_az_deg: float, sun_alt_deg: float,
             *, exclusion_deg: float = SUN_EXCLUSION_DEG, az_uncertainty_deg: float = 0.0,
             alt_uncertainty_deg: float | None = None) -> bool:
    """May the optic point here? True if the Sun is down or at least `exclusion_deg` away.

    With true (sky) angles leave both uncertainties at 0. Before alignment the mount angles are
    only a guess: pass how far the azimuth may be off as `az_uncertainty_deg` (180, unknown,
    refuses the whole band of altitudes near the Sun's). The altitude may then be off too:
    `alt_uncertainty_deg` defaults to ALT_UNCERTAINTY_DEG whenever the azimuth is uncertain, else
    0. Anything that is not a finite number is refused (False).
    """
    return slew_sun_safe(az_deg, alt_deg, az_deg, alt_deg, sun_az_deg, sun_alt_deg,
                         exclusion_deg=exclusion_deg, az_uncertainty_deg=az_uncertainty_deg,
                         alt_uncertainty_deg=alt_uncertainty_deg)


def slew_sun_safe(from_az: float, from_alt: float, to_az: float, to_alt: float,
                  sun_az_deg: float, sun_alt_deg: float, *, az_travel_deg: float | None = None,
                  exclusion_deg: float = SUN_EXCLUSION_DEG, az_uncertainty_deg: float = 0.0,
                  alt_uncertainty_deg: float | None = None) -> bool:
    """Is a whole GoTo clear of the Sun?

    The axes may move at different speeds or one after the other, so every point of the rectangle
    between the two positions, widened by the uncertainties, is checked. `az_travel_deg` is the
    signed azimuth move; None means the shortest way round. Uncertainties as in sun_safe.
    """
    if alt_uncertainty_deg is None:
        alt_uncertainty_deg = ALT_UNCERTAINTY_DEG if az_uncertainty_deg > 0 else 0.0
    limits = (exclusion_deg, az_uncertainty_deg, alt_uncertainty_deg)
    angles = (from_az, from_alt, to_az, to_alt, sun_az_deg, sun_alt_deg,
              0.0 if az_travel_deg is None else az_travel_deg)
    if not all(map(math.isfinite, angles + limits)) or min(limits) < 0:
        return False             # NaN compares False everywhere, so it would pass as safe
    if sun_alt_deg < SUN_DOWN_ALT_DEG:
        return True
    lo, hi = sorted((wrap180(from_alt), wrap180(to_alt)))
    lo, hi = max(-90.0, lo - alt_uncertainty_deg), hi + alt_uncertainty_deg
    spans = [(lo, min(hi, 90.0), 0.0)] if lo <= 90.0 else []
    if hi > 90.0:                # past the zenith the optic looks the opposite way
        spans.append((180.0 - hi, min(90.0, 180.0 - lo), 180.0))
    travel = wrap180(to_az - from_az) if az_travel_deg is None else az_travel_deg
    width = abs(travel) + 2 * az_uncertainty_deg
    hs = math.radians(sun_alt_deg)
    for low, high, turned in spans:
        offset = wrap360(sun_az_deg - (from_az + turned + min(0.0, travel) - az_uncertainty_deg))
        daz = 0.0 if offset <= width else min(offset - width, 360.0 - offset)
        # nearest altitude to the Sun at that azimuth difference, plus the two ends
        best = math.degrees(math.atan2(math.sin(hs), math.cos(hs) * math.cos(math.radians(daz))))
        if any(separation_deg(0.0, h, daz, sun_alt_deg) < exclusion_deg - 1e-9
               for h in (low, high, min(high, max(low, best)))):
            return False
    return True
