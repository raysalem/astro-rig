"""Straight up first, then four directions: safe for the Sun and the cable, and good enough for the model."""
import random

import pytest

from astro_rig import pointing as p
from astro_rig.session.defaults import PHOTOS
from astro_rig.pointing.model import Point

NIGHT = (250.0, -40.0)


@pytest.mark.parametrize("az, travel", [(0.0, 0.0), (96.0, -267.7), (96.0, 100.0), (260.0, 265.0)])
@pytest.mark.parametrize("low", [30.0, 52.0, 65.0])
def test_up_then_four_directions_within_the_cable_limit(az, travel, low):
    plan = p.up_and_around(*NIGHT, low, 78.0, current_az_deg=az, current_alt_deg=0.0, current_travel_deg=travel)
    assert (plan[0].mount_az, plan[0].mount_alt, plan[0].travel_deg) == (az, 78.0, travel)
    around = plan[1:]
    assert sorted(round((q.mount_az - around[0].mount_az) % 360) for q in around) == [0, 90, 180, 270]
    assert min(q.mount_alt for q in around) == low and all(low <= q.mount_alt <= 75 for q in around)
    was_az, was = az, travel
    for q in plan:
        assert abs(q.travel_deg) <= 270 and abs(q.travel_deg - was) < 180
        assert p.wrap180(q.mount_az - was_az) == pytest.approx(q.travel_deg - was, abs=1e-9)
        was_az, was = q.mount_az, q.travel_deg


def test_four_photos_when_there_is_little_time():
    plan = p.up_and_around(*NIGHT, 52.0, 78.0, current_az_deg=10.0, current_alt_deg=0.0, count=4)
    assert len(plan) == 4 and sorted(round((q.mount_az - plan[1].mount_az) % 360) for q in plan[1:]) == [0, 120, 240]
    seen = [Point(q.mount_az, q.mount_alt, *_true(q.mount_az, q.mount_alt)) for q in plan]
    model = p.fit(seen)
    assert max(p.separation_deg(*model.mount_to_sky(az, alt), *_true(az, alt)) for az in range(0, 360, 45) for alt in (30, 60)) < 0.05
    with pytest.raises(p.PlanError):
        p.up_and_around(*NIGHT, 52.0, 78.0, current_az_deg=10.0, current_alt_deg=0.0, count=6)


@pytest.mark.parametrize("count, apart", [(4, 120), (5, 90), (7, 60), (9, 45)])
def test_the_number_of_photos_sets_the_angle_between_them(count, apart):
    plan = p.up_and_around(*NIGHT, 52.0, 78.0, current_az_deg=96.0, current_alt_deg=0.0, current_travel_deg=-267.7, count=count)
    turns = [round(b.travel_deg - a.travel_deg) for a, b in zip(plan[1:], plan[2:])]
    assert len(plan) == count and {abs(t) for t in turns} == {apart} and len(set(turns)) == 1
    assert all(abs(q.travel_deg) <= 270 for q in plan) and p.plan.COUNTS == PHOTOS


def test_with_the_sun_in_the_way_it_says_so():
    with pytest.raises(p.PlanError):
        p.up_and_around(180.0, 50.0, 40.0, 78.0, current_az_deg=0.0, current_alt_deg=0.0)


@pytest.mark.parametrize("low", [30.0, 52.0, 65.0])
def test_the_model_from_this_pattern_points_well(low):
    """Five photos with errors of 0.05 degrees, a mount 2 degrees off level and a zero 3 degrees off."""
    rng = random.Random(1)
    truth = p.fit([Point(az, alt, *_true(az, alt)) for az in range(0, 360, 40) for alt in (10, 40, 70)])
    plan = p.up_and_around(*NIGHT, low, 78.0, current_az_deg=0.0, current_alt_deg=0.0)
    worst = []
    for _ in range(20):
        seen = [Point(q.mount_az, q.mount_alt, *(a + rng.gauss(0, 0.05) for a in truth.mount_to_sky(q.mount_az, q.mount_alt)))
                for q in plan]
        model = p.fit(seen)
        worst.append(max(p.separation_deg(*model.mount_to_sky(az, alt), *truth.mount_to_sky(az, alt))
                         for az in range(0, 360, 45) for alt in (30, 50, 70)))
    print(low, sorted(worst)[10], max(worst), model.terms)
    assert sorted(worst)[10] < 0.5


def _true(az, alt):
    import math
    a, h, t = math.radians(az), math.radians(alt + 3.0), math.radians(2.0)
    n, e, u = math.cos(h) * math.cos(a), math.cos(h) * math.sin(a), math.sin(h)
    n, u = n * math.cos(t) - u * math.sin(t), n * math.sin(t) + u * math.cos(t)
    return (math.degrees(math.atan2(e, n)) + 40) % 360, math.degrees(math.asin(u))


def test_three_photos_are_the_top_and_two_sides_that_make_a_corner():
    up, a, b = p.up_and_around(*NIGHT, 52.0, 78.0, current_az_deg=10.0, current_alt_deg=0.0, count=3)
    assert up.mount_alt == 78 and min(a.mount_alt, b.mount_alt) >= 50
    assert abs(abs(p.sky.wrap180(a.mount_az - b.mount_az)) - 90) < 1e-6


@pytest.mark.parametrize("count", PHOTOS)
@pytest.mark.parametrize("toward", [0.0, 100.0, 180.0, 265.0])
def test_towards_open_sky_the_side_photos_stay_on_that_side(count, toward):
    plan = p.up_and_around(*NIGHT, 52.0, 78.0, current_az_deg=10.0, current_alt_deg=0.0, count=count, toward_deg=toward)
    assert len(plan) == count and plan[0].mount_alt == 78
    offs = [p.sky.wrap180(q.mount_az - toward) for q in plan[1:]]
    assert max(map(abs, offs)) <= 60.001 and max(offs) - min(offs) >= 89.9
    p.fit([Point(q.mount_az, q.mount_alt, *_true(q.mount_az, q.mount_alt)) for q in plan])


@pytest.mark.parametrize("count", PHOTOS)
def test_every_number_of_photos_works_with_an_untwisted_cable(count):
    plan = p.up_and_around(*NIGHT, 52.0, 78.0, current_az_deg=0.0, current_alt_deg=0.0, count=count)
    assert len(plan) == count and all(abs(q.travel_deg) <= 270 for q in plan)


def test_a_side_that_cannot_be_reached_is_said():
    with pytest.raises(p.PlanError, match="another direction"):
        p.up_and_around(180.0, 50.0, 40.0, 78.0, current_az_deg=0.0, current_alt_deg=0.0, toward_deg=180.0)
