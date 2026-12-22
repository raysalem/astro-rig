"""Alt/az against textbook formulae worked here, rise/set, rates and the Sun rule.
The sites are made up."""
import math
import socket
from datetime import datetime, timedelta, timezone

import pytest

from astro_rig.pointing import sky

NORTH = sky.Site(50.0, 10.0, 200.0)
SOUTH = sky.Site(-35.0, 140.0)
T = datetime(2026, 3, 1, 21, 0, tzinfo=timezone.utc)
VEGA = (279.2347, 38.7837)


def by_hand(ra, dec, site, when):
    """Meeus: precession (ch. 21) and sidereal time (ch. 12), no nutation or aberration."""
    jd = when.timestamp() / 86400.0 + 2440587.5
    t = (jd - 2451545.0) / 36525.0
    zeta = math.radians((2306.2181 * t + 0.30188 * t * t) / 3600)
    z = math.radians((2306.2181 * t + 1.09468 * t * t) / 3600)
    theta = math.radians((2004.3109 * t - 0.42665 * t * t) / 3600)
    a0, d0 = math.radians(ra), math.radians(dec)
    a = math.cos(d0) * math.sin(a0 + zeta)
    b = math.cos(theta) * math.cos(d0) * math.cos(a0 + zeta) - math.sin(theta) * math.sin(d0)
    c = math.sin(theta) * math.cos(d0) * math.cos(a0 + zeta) + math.cos(theta) * math.sin(d0)
    ra_now, dec_now = math.atan2(a, b) + z, math.asin(c)
    gmst = 280.46061837 + 360.98564736629 * (jd - 2451545.0)
    ha = math.radians(gmst + site.lon_deg) - ra_now
    lat = math.radians(site.lat_deg)
    alt = math.asin(math.sin(lat) * math.sin(dec_now)
                    + math.cos(lat) * math.cos(dec_now) * math.cos(ha))
    az = math.atan2(-math.cos(dec_now) * math.sin(ha),
                    math.sin(dec_now) * math.cos(lat)
                    - math.cos(dec_now) * math.cos(ha) * math.sin(lat))
    return math.degrees(az) % 360, math.degrees(alt)


@pytest.mark.parametrize("site", [NORTH, SOUTH])
@pytest.mark.parametrize("star", [VEGA, (101.2872, -16.7161), (10.6848, 41.2691)])
def test_altaz_matches_hand_formulae(site, star):
    got = sky.radec_to_altaz(*star, site, T)
    assert sky.separation_deg(*got, *by_hand(*star, site, T)) < 0.02


def test_polaris_stands_at_the_latitude():
    for hours in (0, 6, 12, 18):
        az, alt = sky.radec_to_altaz(37.9545, 89.2641, NORTH, T + timedelta(hours=hours))
        assert abs(alt - NORTH.lat_deg) < 0.75
        assert abs(sky.wrap180(az)) < 1.3


@pytest.mark.parametrize("site, dec, az_at_top", [(NORTH, 10.0, 180.0), (SOUTH, 10.0, 0.0)])
def test_meridian_crossing(site, dec, az_at_top):
    times = [T + timedelta(minutes=m) for m in range(0, 1440, 10)]
    top = max(times, key=lambda t: sky.radec_to_altaz(100.0, dec, site, t).alt_deg)
    az, alt = sky.radec_to_altaz(100.0, dec, site, top)
    assert alt == pytest.approx(90 - abs(site.lat_deg - dec), abs=0.25)
    assert abs(sky.wrap180(az - az_at_top)) < 5


@pytest.mark.parametrize("pressure", [0.0, 1010.0])
def test_round_trip(pressure):
    p = sky.radec_to_altaz(*VEGA, SOUTH, T.replace(hour=18), pressure_hpa=pressure)
    back = sky.altaz_to_radec(*p, SOUTH, T.replace(hour=18), pressure_hpa=pressure)
    assert sky.separation_deg(back.ra_deg, back.dec_deg, *VEGA) < 0.01


def test_refraction_lifts_a_low_object():
    ra, dec = sky.altaz_to_radec(90.0, 10.0, NORTH, T)
    lifted = sky.radec_to_altaz(ra, dec, NORTH, T, pressure_hpa=1010.0)
    assert lifted.alt_deg - 10.0 == pytest.approx(0.09, abs=0.02)


def test_needs_a_zone():
    with pytest.raises(ValueError, match="zone"):
        sky.radec_to_altaz(*VEGA, NORTH, datetime(2026, 3, 1, 21, 0))


def test_works_offline_and_far_ahead(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("network used")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    for year in (2026, 2040):
        when = T.replace(year=year)
        sky.radec_to_altaz(*VEGA, NORTH, when)
        sky.body_altaz("jupiter", NORTH, when)


def test_rates_of_an_equatorial_star_on_the_meridian():
    """At the meridian the altitude stands still and azimuth goes 15"/s / sin(zenith distance)."""
    ra, dec = sky.altaz_to_radec(180.0, 40.0, NORTH, T)
    az_rate, alt_rate = sky.altaz_rates(ra, dec, NORTH, T)
    sidereal = 360.0 / 86164.0905
    assert abs(alt_rate) < 1e-5
    assert az_rate == pytest.approx(sidereal * math.cos(math.radians(dec)) / math.cos(math.radians(40)),
                                    rel=0.01)


def test_rise_and_set():
    v = sky.visibility(90.0, 0.0, NORTH, T)
    for when, az in ((v.rises, 90.0), (v.sets, 270.0)):
        p = sky.radec_to_altaz(90.0, 0.0, NORTH, when)
        assert abs(p.alt_deg) < 0.01
        assert abs(p.az_deg - az) < 1.0
        assert T < when <= T + timedelta(days=1)
    assert v.up == (sky.radec_to_altaz(90.0, 0.0, NORTH, T).alt_deg > 0)
    assert sky.visibility(0.0, 80.0, NORTH, T).always_up
    never = sky.visibility(0.0, -80.0, NORTH, T)
    assert never.never_up and never.rises is None and never.sets is None


def test_sun_position():
    noon_equinox = datetime(2026, 3, 20, 12, 0, tzinfo=timezone.utc)
    az, alt = sky.sun_position(sky.Site(50.0, 0.0), noon_equinox)
    assert alt == pytest.approx(40.0, abs=0.5)
    assert az == pytest.approx(180.0, abs=4)
    rise = sky.body_visibility("sun", sky.Site(0.0, 0.0), noon_equinox).sets
    assert rise.hour == 18


def test_sun_exclusion():
    assert not sky.sun_safe(100, 30, 100, 30)
    assert not sky.sun_safe(100, 49, 100, 30)
    assert sky.sun_safe(100, 51, 100, 30)
    assert not sky.sun_safe(359, 10, 5, 10)                  # across north
    assert sky.sun_safe(100, 30, 100, -5)                    # Sun down
    assert not sky.sun_safe(0, 89, 180, 75)                  # over the top
    assert sky.sun_safe(300, 30, 100, 30)
    assert not sky.sun_safe(300, 30, 100, 30, az_uncertainty_deg=180)
    assert not sky.sun_safe(300, 55, 100, 30, az_uncertainty_deg=180)       # altitude unsure too
    assert sky.sun_safe(300, 61, 100, 30, az_uncertainty_deg=180)


def test_slew_past_the_sun_is_refused():
    assert not sky.slew_sun_safe(40, 30, 160, 30, 100, 30)
    assert sky.slew_sun_safe(40, 30, 160, 30, 100, 30, az_travel_deg=-240)   # the other way round
    assert sky.slew_sun_safe(40, 60, 160, 60, 100, 30)
    assert not sky.slew_sun_safe(100, 0, 100, 70, 100, 30)   # both ends clear, the middle is not
    assert sky.separation_deg(100, 0, 100, 30) >= 20 and sky.separation_deg(100, 70, 100, 30) >= 20
