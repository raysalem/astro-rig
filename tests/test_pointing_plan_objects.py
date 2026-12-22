"""Alignment plans and the catalogue."""
from datetime import datetime, timezone

import pytest

from astro_rig import pointing as p

FLOOR, CEILING = 20.0, 70.0


def check(plan, sun_az, sun_alt, az_zero=0.0, unc=180.0, start=0.0):
    assert len(plan) == 5
    travel, alt = start, 0.0
    for q in plan:
        assert FLOOR <= q.mount_alt <= CEILING
        assert abs(q.travel_deg) <= 270
        assert p.wrap180(q.travel_deg - q.mount_az) == pytest.approx(0, abs=1e-9)
        step = q.travel_deg - travel
        assert abs(step) < 180
        assert p.slew_sun_safe(travel + az_zero, alt, q.mount_az + az_zero, q.mount_alt, sun_az,
                               sun_alt, az_travel_deg=step, az_uncertainty_deg=unc)
        assert p.sun_safe(q.mount_az + az_zero, q.mount_alt, sun_az, sun_alt,
                          az_uncertainty_deg=unc)
        travel, alt = q.travel_deg, q.mount_alt
    az = sorted(q.mount_az for q in plan)
    gaps = [(b - a) % 360 for a, b in zip(az, az[1:] + az[:1])]
    assert min(gaps) >= 40 and max(gaps) <= 110


@pytest.mark.parametrize("start", [0.0, 200.0, -260.0])
def test_night_plan(start):
    plan = p.choose_points(0, -30, FLOOR, CEILING, current_travel_deg=start)
    check(plan, 0, -30, start=start)
    alts = [q.mount_alt for q in plan]
    assert max(alts) - min(alts) > 25
    assert sum(abs(b.travel_deg - a.travel_deg) for a, b in zip(plan, plan[1:])) < 360


@pytest.mark.parametrize("sun_az, sun_alt, az_zero, unc", [
    (90, 5, 0, 15), (135, 15, 0, 15), (270, 65, 0, 15), (0, 30, 137, 5), (90, 5, 137, 5),
    (270, 65, 137, 5), (270, 65, 0, 180),
])
def test_day_plan_keeps_off_the_sun(sun_az, sun_alt, az_zero, unc):
    plan = p.choose_points(sun_az, sun_alt, FLOOR, CEILING, az_zero_deg=az_zero,
                           az_uncertainty_deg=unc)
    check(plan, sun_az, sun_alt, az_zero, unc)


@pytest.mark.parametrize("sun_az, sun_alt, unc, reason", [
    (180, 45, 180, "clear of the Sun"),   # only 5 degree slivers under and over it
    (180, 45, 15, "clear of the Sun"),
    (0, 30, 15, "clear of the Sun"),      # straight above where the optic starts
    (90, 5, 180, "now"),                  # heading unknown, Sun low: the optic may be on it
])
def test_day_plan_that_cannot_be_made_safe_is_refused(sun_az, sun_alt, unc, reason):
    with pytest.raises(p.PlanError, match=reason):
        p.choose_points(sun_az, sun_alt, FLOOR, CEILING, az_uncertainty_deg=unc)

def test_plan_points_give_a_full_model():
    plan = p.choose_points(0, -30, FLOOR, CEILING)
    points = [p.Point(q.mount_az, q.mount_alt, (q.mount_az + 33) % 360, q.mount_alt) for q in plan]
    assert p.fit(points).terms == ("rotation", "alt_offset", "cone")


def test_no_safe_plan_is_said_in_words():
    with pytest.raises(p.PlanError, match="clear of the Sun"):
        p.choose_points(180, 45, 30, 60)                     # heading unknown, band all blocked
    with pytest.raises(p.PlanError, match="cable"):
        p.choose_points(0, -30, FLOOR, CEILING, current_travel_deg=400)
    with pytest.raises(p.PlanError, match="floor"):
        p.choose_points(0, -30, 60, 30)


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
        p.choose_points(135, 15, FLOOR, CEILING, az_zero_deg=137, az_uncertainty_deg=5)
