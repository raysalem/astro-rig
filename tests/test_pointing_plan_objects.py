"""Alignment plans and the catalogue."""
from datetime import datetime, timezone

import pytest

from astro_rig import pointing as p

FLOOR, CEILING = 20.0, 70.0


def plan_from(sun_az, sun_alt, floor=FLOOR, ceiling=CEILING, az=0.0, alt=0.0, **more):
    """choose_points for a mount that reads az/alt now."""
    return p.choose_points(sun_az, sun_alt, floor, ceiling, current_az_deg=az,
                           current_alt_deg=alt, **more)


def check(plan, sun_az, sun_alt, az_zero=0.0, unc=180.0, start=0.0, reading=0.0, alt=0.0):
    assert len(plan) == 5
    travel = start
    for q in plan:
        assert FLOOR <= q.mount_alt <= CEILING
        assert abs(q.travel_deg) <= 270
        step = q.travel_deg - travel
        assert abs(step) < 180
        # the cable turns by exactly what the reading moves, the shortest way
        assert p.wrap180(q.mount_az - reading) == pytest.approx(step, abs=1e-9)
        assert p.slew_sun_safe(reading + az_zero, alt, q.mount_az + az_zero, q.mount_alt, sun_az,
                               sun_alt, az_travel_deg=step, az_uncertainty_deg=unc)
        assert p.sun_safe(q.mount_az + az_zero, q.mount_alt, sun_az, sun_alt,
                          az_uncertainty_deg=unc)
        reading, travel, alt = q.mount_az, q.travel_deg, q.mount_alt
    az = sorted(q.mount_az for q in plan)
    gaps = [(b - a) % 360 for a, b in zip(az, az[1:] + az[:1])]
    assert min(gaps) >= 40 and max(gaps) <= 110


@pytest.mark.parametrize("start", [0.0, 200.0, -260.0])
def test_night_plan(start):
    plan = plan_from(0, -30, az=start % 360, current_travel_deg=start)
    check(plan, 0, -30, start=start, reading=start % 360)
    alts = [q.mount_alt for q in plan]
    assert max(alts) - min(alts) > 25
    assert sum(abs(b.travel_deg - a.travel_deg) for a, b in zip(plan, plan[1:])) < 360


@pytest.mark.parametrize("sun_az, sun_alt, az_zero, unc", [
    (90, 5, 0, 15), (135, 15, 0, 15), (270, 65, 0, 15), (0, 30, 137, 5), (90, 5, 137, 5),
    (270, 65, 137, 5), (270, 65, 0, 180),
])
def test_day_plan_keeps_off_the_sun(sun_az, sun_alt, az_zero, unc):
    plan = plan_from(sun_az, sun_alt, az_zero_deg=az_zero, az_uncertainty_deg=unc)
    check(plan, sun_az, sun_alt, az_zero, unc)


@pytest.mark.parametrize("sun_az, sun_alt, unc, reason", [
    (180, 45, 180, "clear of the Sun"),   # only 5 degree slivers under and over it
    (180, 45, 15, "clear of the Sun"),
    (0, 30, 15, "clear of the Sun"),      # straight above where the optic starts
    (90, 5, 180, "now"),                  # heading unknown, Sun low: the optic may be on it
])
def test_day_plan_that_cannot_be_made_safe_is_refused(sun_az, sun_alt, unc, reason):
    with pytest.raises(p.PlanError, match=reason):
        plan_from(sun_az, sun_alt, az_uncertainty_deg=unc)

def test_plan_points_give_a_full_model():
    plan = plan_from(0, -30)
    points = [p.Point(q.mount_az, q.mount_alt, (q.mount_az + 33) % 360, q.mount_alt) for q in plan]
    assert p.fit(points).terms == ("rotation", "alt_offset", "cone")


def test_no_safe_plan_is_said_in_words():
    with pytest.raises(p.PlanError, match="clear of the Sun"):
        plan_from(180, 45, 30, 60)                     # heading unknown, band all blocked
    with pytest.raises(p.PlanError, match="cable"):
        plan_from(0, -30, current_travel_deg=400)
    with pytest.raises(p.PlanError, match="floor"):
        plan_from(0, -30, 60, 30)


# textbook J2000 positions, typed independently of the catalogue's sources
@pytest.mark.parametrize("name, ra_h, ra_m, dec_d, dec_m", [
    ("M31", 0, 42.7, 41, 16), ("M42", 5, 35.3, -5, 23), ("M13", 16, 41.7, 36, 28),
    ("M45", 3, 47, 24, 7), ("M57", 18, 53.6, 33, 2), ("Vega", 18, 36.9, 38, 47),
    ("Sirius", 6, 45.1, -16, -43), ("Polaris", 2, 31.8, 89, 16), ("Antares", 16, 29.4, -26, -26),
    ("NGC104", 0, 24.1, -72, -5),
])
def test_positions_against_known_values(name, ra_h, ra_m, dec_d, dec_m):
    obj = p.search(name)[0]
    sign = -1 if dec_d < 0 else 1
    dec = sign * (abs(dec_d) + abs(dec_m) / 60)
    assert p.separation_deg(obj.ra_deg, obj.dec_deg, (ra_h + ra_m / 60) * 15, dec) < (0.15 if name == "M45" else 0.06)   # M45: 2.5 degrees wide


def test_catalogue_and_search():
    names = [o.name for o in p.CATALOGUE]
    assert len(names) == len(set(names))
    assert sum(n[0] == "M" and n[1:].isdigit() for n in names) == 109          # all but M102
    assert all(0 <= o.ra_deg < 360 and -90 <= o.dec_deg <= 90 and o.kind for o in p.CATALOGUE)
    assert p.search("m 31")[0].name == "M31"
    assert p.search("andromeda")[0].name == "M31"
    assert p.search("M1")[0].name == "M1"
    assert p.search("jupiter")[0].kind == "planet"
    assert p.search("zzz") == [] and p.search(" ") == []


def test_well_placed():
    site, night = p.Site(45.0, 5.0), datetime(2026, 1, 15, 22, tzinfo=timezone.utc)
    found = p.well_placed(site, night, limit=500)
    assert found and all(30 <= f.alt_deg <= 80 for f in found)
    assert "M42" not in [f.obj.name for f in p.well_placed(site, night, min_alt_deg=60, limit=500)]
    assert "M42" in [f.obj.name for f in found]
    for f in found[:10]:
        ra, dec = f.obj.position(site, night)
        assert p.separation_deg(*p.radec_to_altaz(ra, dec, site, night), f.az_deg, f.alt_deg) < 0.02
    noon = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
    sun = p.sun_position(site, noon)
    day = p.well_placed(site, noon, min_alt_deg=5, limit=500)
    assert all(p.separation_deg(f.az_deg, f.alt_deg, *sun) >= 20 for f in day)
    galaxies = p.well_placed(site, night, kinds=("galaxy",), max_magnitude=9)
    assert galaxies and all(f.obj.kind == "galaxy" and f.obj.magnitude <= 9 for f in galaxies)


def test_day_plan_refused_when_the_optic_starts_beside_the_sun():
    with pytest.raises(p.PlanError, match="now"):     # heading 137, Sun at 135, 15 up
        plan_from(135, 15, az_zero_deg=137, az_uncertainty_deg=5)


# the mount reads something other than the cable turn (app restarted, mount left powered)
@pytest.mark.parametrize("az, travel", [(180, 0), (350, 0), (20, 200), (200, -250)])
@pytest.mark.parametrize("sun_az, sun_alt", [(50, 30), (50, -30), (250, 20)])
def test_reading_and_cable_turn_may_differ(az, travel, sun_az, sun_alt):
    try:
        plan = plan_from(sun_az, sun_alt, az=az, alt=30, current_travel_deg=travel,
                         az_uncertainty_deg=5)
    except p.PlanError:
        assert sun_alt > 0
        return
    check(plan, sun_az, sun_alt, 0.0, 5, start=travel, reading=az, alt=30)


def test_first_slew_is_checked_from_the_reading():
    # Sun at 50/30, optic at 180/30: going to az 20 the short way passes right over it
    assert not p.slew_sun_safe(180, 30, 20, 30, 50, 30)
    plan = plan_from(50, 30, az=180, alt=30, az_uncertainty_deg=5)
    check(plan, 50, 30, 0.0, 5, reading=180, alt=30)


def real_slews_safe(plan, sun, high_by, az=0.0, alt=0.0):
    """Every slew with the optic really `high_by` degrees above what the mount reads."""
    for q in plan:
        step = p.wrap180(q.mount_az - az)
        if not p.slew_sun_safe(az, alt + high_by, q.mount_az, q.mount_alt + high_by, *sun,
                               az_travel_deg=step):
            return False
        az, alt = q.mount_az, q.mount_alt
    return True


def test_plan_holds_when_the_optic_starts_8_degrees_high():
    planned = caught = 0
    for sun in [(a, h) for a in range(0, 360, 30) for h in (0, 10, 20, 30, 40, 55, 70)]:
        try:
            plan = plan_from(*sun, az_uncertainty_deg=5)
        except p.PlanError:
            pass
        else:
            planned += 1
            assert real_slews_safe(plan, sun, 8) and real_slews_safe(plan, sun, -8)
        try:                                                   # the old rule: altitude exact
            exact = plan_from(*sun, az_uncertainty_deg=5, alt_uncertainty_deg=0)
        except p.PlanError:
            continue
        caught += not real_slews_safe(exact, sun, 8)
    assert planned > 20 and caught > 0


def test_altitude_uncertainty():
    assert p.ALT_UNCERTAINTY_DEG >= 8
    assert p.sun_safe(100, 8, 100, 30)                                 # true angles: 22 away
    assert not p.sun_safe(100, 8, 100, 30, az_uncertainty_deg=1)       # may really be 18 up
    assert p.sun_safe(100, 8, 100, 30, az_uncertainty_deg=1, alt_uncertainty_deg=0)
    assert not p.sun_safe(100, 8, 100, 30, alt_uncertainty_deg=5)
    assert p.slew_sun_safe(40, 5, 160, 5, 100, 30)
    assert not p.slew_sun_safe(40, 5, 160, 5, 100, 30, az_uncertainty_deg=1)
    # may be past the zenith, looking the other way
    assert p.sun_safe(0, 85, 180, 68, alt_uncertainty_deg=0)
    assert not p.sun_safe(0, 85, 180, 68, alt_uncertainty_deg=10)


@pytest.mark.parametrize("sun_alt", [-30, 30])
def test_altitude_reading_just_under_zero(sun_alt):
    same = [plan_from(90, sun_alt, alt=a, az_uncertainty_deg=5) for a in (359.999, -0.001)]
    assert [(q.mount_az, round(q.mount_alt, 6)) for q in same[0]] == \
           [(q.mount_az, round(q.mount_alt, 6)) for q in same[1]]


BAD = [float("nan"), float("inf"), float("-inf")]


@pytest.mark.parametrize("bad", BAD)
def test_sun_checks_refuse_unreadable_numbers(bad):
    for i in range(4):
        args = [200.0, 30.0, 10.0, -20.0]                              # Sun down: still refused
        args[i] = bad
        assert not p.sun_safe(*args)
    for i in range(6):
        args = [200.0, 30.0, 220.0, 40.0, 10.0, 30.0]
        args[i] = bad
        assert not p.slew_sun_safe(*args)
    for name in ("exclusion_deg", "az_uncertainty_deg", "alt_uncertainty_deg"):
        assert not p.sun_safe(200, 30, 10, 30, **{name: bad})
        assert not p.sun_safe(200, 30, 10, 30, **{name: -1.0})
    assert not p.slew_sun_safe(200, 30, 220, 40, 10, 30, az_travel_deg=bad)


@pytest.mark.parametrize("bad", BAD)
@pytest.mark.parametrize("name", ["sun_az_deg", "sun_alt_deg", "alt_floor_deg", "alt_ceiling_deg",
                                  "current_az_deg", "current_alt_deg", "current_travel_deg",
                                  "az_zero_deg", "az_uncertainty_deg", "alt_uncertainty_deg",
                                  "exclusion_deg"])
def test_planner_refuses_unreadable_numbers(name, bad):
    args = dict(sun_az_deg=0.0, sun_alt_deg=-30.0, alt_floor_deg=FLOOR, alt_ceiling_deg=CEILING,
                current_az_deg=0.0, current_alt_deg=0.0)
    args[name] = bad
    with pytest.raises(p.PlanError, match="unreadable"):
        p.choose_points(**args)
