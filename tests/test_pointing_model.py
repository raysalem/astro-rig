"""The model against simulated mounts. The simulator builds its pointing with its own rotation
matrices (east, north, up), not with the model's code."""
import math

import numpy as np
import pytest

from astro_rig.pointing import FitError, Point, fit, separation_deg, wrap180

PLANNED = [(10, 34), (80, 62), (150, 41), (225, 68), (300, 50)]


def rot(axis, deg):
    a = np.asarray(axis, float) / np.linalg.norm(axis)
    k = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    r = math.radians(deg)
    return np.eye(3) + math.sin(r) * k + (1 - math.cos(r)) * k @ k


class Rig:
    """A mount with its azimuth zero off, a tilted base, an altitude index error and cone."""

    def __init__(self, az_zero=0.0, tilt=0.0, tilt_toward=0.0, offset=0.0, cone=0.0):
        level_axis = [math.cos(math.radians(tilt_toward)), -math.sin(math.radians(tilt_toward)), 0]
        self.base = rot(level_axis, -tilt) @ rot([0, 0, 1], -az_zero)
        self.offset, self.cone = offset, cone

    def sky(self, az, alt):
        v = np.array([0.0, 1.0, 0.0])                    # pointing north, level
        v = rot([0, 0, 1], -self.cone) @ v               # optic turned east on the saddle
        v = rot([1, 0, 0], alt + self.offset) @ v        # altitude axis
        e, n, u = self.base @ rot([0, 0, 1], -az) @ v
        return math.degrees(math.atan2(e, n)) % 360, math.degrees(math.asin(u))

    def points(self, angles=PLANNED, noise=0.0, seed=1):
        rng = np.random.default_rng(seed)
        out = []
        for az, alt in angles:
            s_az, s_alt = self.sky(az, alt)
            out.append(Point(az, alt, (s_az + rng.normal(0, noise) / math.cos(math.radians(s_alt))) % 360,
                             s_alt + rng.normal(0, noise)))
        return out


def worst_miss(model, rig):
    return max(separation_deg(*model.mount_to_sky(az, alt), *rig.sky(az, alt))
               for az in range(0, 360, 20) for alt in (10, 30, 50, 70, 85))


@pytest.mark.parametrize("rig", [
    Rig(az_zero=237.0),
    Rig(az_zero=359.8, tilt=3.0, tilt_toward=110),
    Rig(az_zero=45, tilt=2.0, offset=-7.5),
    Rig(az_zero=190, tilt=1.5, tilt_toward=250, offset=1.2, cone=0.8),
    Rig(az_zero=12, offset=33.0, cone=-1.5),
])
def test_recovers_the_truth(rig):
    model = fit(rig.points())
    assert model.terms == ("rotation", "alt_offset", "cone")
    assert model.rms_deg < 1e-5 and worst_miss(model, rig) < 1e-4
    assert model.alt_offset_deg == pytest.approx(rig.offset, abs=1e-4)
    assert model.cone_deg == pytest.approx(rig.cone, abs=1e-4)


@pytest.mark.parametrize("seed", range(5))
def test_recovers_the_truth_with_noise(seed):
    rig = Rig(az_zero=101, tilt=2.5, tilt_toward=30, offset=2.0, cone=0.5)
    model = fit(rig.points(noise=0.05, seed=seed))
    assert not model.rejected
    assert model.rms_deg < 0.15
    assert worst_miss(model, rig) < 0.3
    assert model.tilt_deg == pytest.approx(2.5, abs=0.2)


def test_terms_follow_the_number_of_points():
    rig = Rig(az_zero=20, tilt=1.0)
    assert fit(rig.points(PLANNED[:3])).terms == ("rotation", "alt_offset")
    assert fit(rig.points(PLANNED[:4])).terms == ("rotation", "alt_offset")
    assert fit(rig.points(PLANNED)).terms == ("rotation", "alt_offset", "cone")


def test_a_term_the_geometry_cannot_fix_is_left_out():
    rig = Rig(az_zero=20)
    same_height = [(0, 45), (72, 45.5), (144, 45), (216, 45.5), (288, 45)]
    model = fit(rig.points(same_height))
    assert "cone" not in model.terms
    assert any("squareness" in n for n in model.notes)


@pytest.mark.parametrize("bad", range(5))
def test_outlier_is_named_and_left_out(bad):
    rig = Rig(az_zero=300, tilt=2.0, offset=1.0, cone=0.4)
    points = rig.points(noise=0.02)
    p = points[bad]
    points[bad] = Point(p.mount_az, p.mount_alt, p.sky_az + 6, p.sky_alt - 3)
    model = fit(points)
    assert model.rejected == (bad,)
    assert model.errors_deg[bad] > 3
    assert f"point {bad + 1} left out" in model.notes[0]
    # four points are left, one short of fitting the 0.4 degree cone, so it stays as error
    assert worst_miss(model, rig) < 0.6


def test_outlier_among_four():
    rig = Rig(az_zero=80, tilt=1.0)
    points = rig.points(PLANNED[:4], noise=0.01)
    p = points[2]
    points[2] = Point(p.mount_az, p.mount_alt, p.sky_az + 8, p.sky_alt)
    model = fit(points)
    assert model.rejected == (2,) and worst_miss(model, rig) < 0.2


def test_bad_points_that_cannot_be_sorted_out_are_refused():
    points = Rig().points(PLANNED[:3])
    p = points[1]
    points[1] = Point(p.mount_az, p.mount_alt, p.sky_az + 10, p.sky_alt)
    with pytest.raises(FitError, match="disagree"):
        fit(points)


def test_mirrored_azimuth_is_reported():
    rig = Rig(az_zero=40)
    points = [Point((-p.mount_az) % 360, p.mount_alt, p.sky_az, p.sky_alt) for p in rig.points()]
    with pytest.raises(FitError, match="other way round"):
        fit(points)


@pytest.mark.parametrize("angles, reason", [
    (PLANNED[:2], "at least 3"),
    ([(10, 40), (12, 41), (14, 39), (11, 45)], "too close"),
    ([(30, 40)] * 4, "too close"),
    ([(30, 10), (30, 40), (30, 70)], "one line"),
    ([(30, 20), (30, 60), (210, 70), (210, 30)], "one line"),
    ([(0, 0), (90, 0), (180, 0.5), (270, 0)], "one line"),
])
def test_poor_geometry_is_refused(angles, reason):
    with pytest.raises(FitError, match=reason):
        fit(Rig(az_zero=5).points(angles))


def test_altitude_just_under_zero_and_wrap():
    rig = Rig(az_zero=0.05)
    angles = [(359.9, 359.999), (0.1, 50), (120, 20), (240, 65)]
    model = fit(rig.points(angles))
    assert model.rms_deg < 1e-5
    az, alt = model.mount_to_sky(0, 359.999)
    assert alt == pytest.approx(-0.001, abs=1e-5)
    assert model.sky_to_mount(0.0, 30.0).az_deg == pytest.approx(359.95, abs=1e-4)


def test_sky_to_mount_and_back():
    model = fit(Rig(az_zero=130, tilt=3, offset=-2, cone=1.0).points())
    for az in range(0, 360, 15):
        for alt in (-5, 10, 45, 80):
            t = model.sky_to_mount(az, alt)
            assert t.exact and not t.az_free
            assert separation_deg(*model.mount_to_sky(t.az_deg, t.alt_deg), az, alt) < 1e-6


def test_near_the_mount_zenith():
    level = fit(Rig(az_zero=30).points(PLANNED[:3]))
    t = level.sky_to_mount(200.0, 90.0, near_az=123.0)
    assert t.az_free and t.az_deg == 123.0 and t.alt_deg == pytest.approx(90, abs=1e-4)
    coned = fit(Rig(cone=1.0).points())
    t = coned.sky_to_mount(*coned.mount_to_sky(0, 90))
    assert t.alt_deg == pytest.approx(90, abs=1e-3)
    n, e, up = np.array(coned.rotation)[:, 2]                  # the mount's own zenith
    t = coned.sky_to_mount(math.degrees(math.atan2(e, n)), math.degrees(math.asin(min(1, up))))
    assert not t.exact
    miss = separation_deg(*coned.mount_to_sky(t.az_deg, t.alt_deg),
                          math.degrees(math.atan2(e, n)), math.degrees(math.asin(min(1, up))))
    assert miss <= 1.0 + 1e-6


def test_tracking_rates_move_the_optic_with_the_star():
    from datetime import datetime, timedelta, timezone

    from astro_rig.pointing import Site, radec_to_altaz
    model = fit(Rig(az_zero=75, tilt=4, offset=3).points())
    site, t = Site(-40.0, 20.0), datetime(2026, 7, 1, 20, tzinfo=timezone.utc)
    start = model.sky_to_mount(*radec_to_altaz(250.0, -30.0, site, t))
    az_rate, alt_rate = model.tracking_rates(250.0, -30.0, site, t)
    seconds = 20
    there = model.mount_to_sky(start.az_deg + az_rate * seconds, start.alt_deg + alt_rate * seconds)
    assert separation_deg(*there, *radec_to_altaz(250.0, -30.0, site, t + timedelta(seconds=seconds))) < 0.002
    assert abs(wrap180(az_rate)) < 1


@pytest.mark.parametrize("count", [4, 5])
def test_ordinary_noise_does_not_cost_a_point(count):
    rig = Rig(az_zero=15, tilt=1.0, offset=2.0, cone=0.3)
    dropped = sum(bool(fit(rig.points(PLANNED[:count], noise=0.2, seed=s)).rejected)
                  for s in range(100))
    assert dropped <= 3


@pytest.mark.parametrize("count", [4, 5])
def test_a_four_degree_bad_point_is_still_caught(count):
    rig = Rig(az_zero=15, tilt=1.0, offset=2.0, cone=0.3)
    caught = 0
    for s in range(60):
        points = rig.points(PLANNED[:count], noise=0.2, seed=s)
        bad, way = s % count, s * 0.7
        q = points[bad]
        points[bad] = Point(q.mount_az, q.mount_alt,
                            q.sky_az + 4 * math.cos(way) / math.cos(math.radians(q.sky_alt)),
                            q.sky_alt + 4 * math.sin(way))
        try:
            caught += fit(points).rejected == (bad,)
        except FitError:
            pass                                          # refused is safe too, but not counted
    assert caught >= 57


@pytest.mark.parametrize("count", [3, 4, 5])
def test_few_points_say_the_error_is_understated(count):
    notes = fit(Rig(az_zero=15, offset=1.0).points(PLANNED[:count])).notes
    assert any("likely larger" in n for n in notes) == (count < 5)
