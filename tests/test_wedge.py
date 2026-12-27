"""A mount on a wedge: planned, aligned, aimed and followed in the simulator. Nothing changes for one that stands level."""
import dataclasses
import math
from datetime import timedelta

import pytest

from astro_rig import pointing
from astro_rig.session import compose
from astro_rig.session.compose import build_session, simulated_parts
from astro_rig.session.defaults import Defaults
from astro_rig.session.place import Place
from astro_rig.session.runs import Position
from astro_rig.session.session import UP_ON_WEDGE
from astro_rig.session.sky import MOUNT_HIGH, MOUNT_LOW, SKY_DEG_S, WEDGE_TEXT, Sky
from astro_rig.session.worker import SessionError
from astro_rig.sim.camera import SimCamera
from astro_rig.sim.sky import Misalignment
from astro_rig.solving.solver import Solved
from fake_ports import wait_until

LAT = compose.SIM_SITE.lat_deg
SITE = pointing.Site(LAT, compose.SIM_SITE.lon_deg)
TRUTH = Misalignment(203.0, 0.8, 90.0 - LAT + 1.6, 2.5)       # mount azimuth 337 looks along the meridian


def steps(points, travel=0.0):
    """The cable turn at each point when the mount goes the short way, as the driver does."""
    az = 0.0
    for p in points:
        travel += pointing.wrap180(p.mount_az - az)
        az = p.mount_az
        yield travel


@pytest.mark.parametrize("lat", [20, 33, 40, 55, -33])
@pytest.mark.parametrize("count", [3, 4, 5, 7, 9])
def test_the_photos_look_at_the_sky_and_stay_in_reach(lat, count):
    for south in (0.0, 90.0, 337.0):
        model = pointing.nominal(lat, south)
        points = pointing.around(model, south, 50.0, MOUNT_LOW, MOUNT_HIGH, current_az_deg=0.0, current_travel_deg=0.0, count=count)
        seen = [model.mount_to_sky(p.mount_az, p.mount_alt) for p in points]
        assert len(points) == count and seen[0][1] > 87 and min(alt for _, alt in seen) >= 49.9
        assert all(MOUNT_LOW < p.mount_alt < MOUNT_HIGH for p in points)
        assert all(abs(t) <= 270 for t in steps(points)) and list(steps(points)) == pytest.approx([p.travel_deg for p in points])


@pytest.mark.parametrize("lat, facing", [(40, 180.0), (-33, 0.0)])
def test_the_nominal_mount_faces_the_equator_and_turns_with_the_sky(lat, facing):
    model = pointing.nominal(lat, 70.0)
    az, alt = model.mount_to_sky(70.0, 0.0)
    assert abs(pointing.wrap180(az - facing)) < 1e-6 and alt == pytest.approx(90 - abs(lat))
    assert abs(pointing.wrap180(model.mount_to_sky(160.0, 0.0)[0] - (270.0 if lat > 0 else 90.0))) < 1e-6
    assert model.tilt_deg == pytest.approx(90 - abs(lat))


def test_photos_on_one_side():
    model = pointing.nominal(40, 0.0)
    points = pointing.around(model, 0.0, 45.0, MOUNT_LOW, MOUNT_HIGH, current_az_deg=0.0, current_travel_deg=0.0, count=4, toward_deg=0.0)
    assert all(abs(pointing.wrap180(model.mount_to_sky(p.mount_az, p.mount_alt)[0] - 180)) <= 60.1 for p in points[1:])


def test_how_fast_the_picture_turns():
    level = pointing.fit([pointing.Point(az, alt, az, alt) for az, alt in ((0, 20), (90, 40), (180, 60), (270, 30), (45, 70))])
    for az, alt in ((10, 30), (100, 50), (200, 60)):
        known = SKY_DEG_S * abs(math.cos(math.radians(LAT)) * math.cos(math.radians(az)) / math.cos(math.radians(alt)))
        assert pointing.turning_deg_s(level, LAT, az, alt, SKY_DEG_S) == pytest.approx(known, rel=0.01, abs=1e-6)
        assert pointing.turning_deg_s(pointing.nominal(LAT, 12.0), LAT, az, alt, SKY_DEG_S) < 1e-7
    assert pointing.turning_deg_s(pointing.nominal(-33, 12.0), -33, 30, 50, SKY_DEG_S) < 1e-7


@pytest.fixture(scope="module")
def rig(tmp_path_factory):
    tmp, opened = tmp_path_factory.mktemp("wedge"), []
    place, defaults = Place(site=compose.SIM_SITE, clock=lambda: compose.SIM_START), Defaults()
    base = simulated_parts(tmp, goto_deg_s=200.0)

    def open_mount(callback):
        opened[:] = [base.open_mount(callback)]
        return opened[0]

    def solve(_jpeg, _shot, _cancel):
        c = pointing.altaz_to_radec(*TRUTH.mount_to_sky(*opened[0].port.angles()), SITE, place.clock())
        return Solved(True, ra_deg=c.ra_deg, dec_deg=c.dec_deg)
    sky = Sky(place, camera_up=lambda: defaults.camera_up, photos=lambda: defaults.photos, toward=lambda: defaults.toward,
              wedge=lambda: defaults.wedge, south=lambda: defaults.south)
    s = build_session(dataclasses.replace(base, **{**sky.parts(), "solve": solve, "label": None}, open_mount=open_mount,
                                          open_camera=lambda: SimCamera(sleep=lambda _s: None, scale=8), place=place,
                                          defaults=defaults, align_blocked="", settle_s=0.0, calibrate=False), tmp)
    s.sky = sky
    s.connect("mount").result(10)
    s.connect("camera").result(20)
    s.confirm_level()
    yield s
    s.close()


def test_it_can_be_left_out_and_asks_what_it_needs(rig):
    s = rig
    assert s.defaults.view()["stands"] == "level" and not s.reasons()["align"]          # nothing to do without a wedge
    with pytest.raises(SessionError, match="Only needed"):
        s.confirm_south()
    s.save_defaults({"stands": "wedge"})
    assert "First confirm" in s.reasons()["jog"]                                        # the tripod head was tilted
    s.confirm_level()
    assert "due south" in s.reasons()["align"] and not s.reasons()["jog"]
    s.save_defaults({"camera_points": "up"})
    assert s.reasons()["align"] == UP_ON_WEDGE
    s.save_defaults({"camera_points": "forward"})


def test_it_aligns_centres_and_follows(rig):
    s = rig
    s.defaults.south = 340.0                                 # three degrees wrong, as by a compass
    s.start_alignment(50)
    wait_until(lambda: not s.alignment.running, 60)
    assert s.alignment.state == "done", s.snapshot()["alignment"]
    heights = [TRUTH.mount_to_sky(p.result.az_deg, p.result.alt_deg)[1] for p in s.alignment.points]
    assert heights[0] > 80 and min(heights) > 43
    model = s.alignment.model.model
    assert model.tilt_deg == pytest.approx(90 - LAT + 1.6, abs=0.1) and s.alignment.model.error_deg < 0.05
    assert s.defaults.values["stood"]["lean_az"] == pytest.approx(2.5, abs=0.2)
    s.start_centring("Regulus")
    wait_until(lambda: not s.centring.running, 30)
    assert s.snapshot()["centring"]["centred"], s.snapshot()["centring"]
    wait_until(lambda: s.following.running, 5)
    s.stop().result(5)
    wait_until(lambda: not s.following.running, 5)
    here = s.position().result(5)
    follow = s.sky.follow(here, s.alignment.model)
    star = pointing.altaz_to_radec(*TRUTH.mount_to_sky(here.az_deg, here.alt_deg), SITE, compose.SIM_START)
    late = pointing.radec_to_altaz(*star, SITE, compose.SIM_START + timedelta(minutes=60))
    assert pointing.separation_deg(*TRUTH.mount_to_sky(*follow.path(3600.0)), *late) < 0.1
    assert abs(follow.path(3600.0)[1] - here.alt_deg) < 1.5 and follow.sharp_s() > 25    # nearly one motor; hardly any turning


def test_out_of_reach_says_why(rig):
    s, sun = rig, pointing.sun_position(SITE, compose.SIM_START)
    model = s.alignment.model
    assert "near the pole" in s.sky._out_of_reach(0.0, LAT, sun, model)
    assert "below its level place" in s.sky._out_of_reach(180.0, 30.0, sun, model)
    assert "Too low" in s.sky._out_of_reach(180.0, 5.0, sun, model)


def test_by_day_nothing_moves_by_itself(rig):
    s = rig
    noon = Sky(Place(site=compose.SIM_SITE, clock=lambda: compose.SIM_START + timedelta(hours=14)), wedge=lambda: True, south=lambda: 0.0)
    here = Position(0.0, 0.0, 0.0)
    assert noon.sun_check(here, 5, 5, None) == WEDGE_TEXT
    assert Sky(noon._place).sun_check(here, 5, 5, s.alignment.model) == WEDGE_TEXT
    with pytest.raises(SessionError, match="Sun is down"):
        noon.plan(here, 50.0)


def test_leaving_the_wedge_starts_again(rig):
    s = rig
    s.save_defaults({"stands": "level"})
    assert s.alignment.state != "done" and s.defaults.south is None and "First confirm" in s.reasons()["align"]


def test_the_short_way_under_the_horizon_is_refused():
    sky = Sky(Place(site=compose.SIM_SITE, clock=lambda: compose.SIM_START), wedge=lambda: True, south=lambda: 0.0)
    west, east = Position(100.0, 20.0, 100.0), (260.0, 20.0)                # both in the sky; the short way leads past due north, below
    assert "under the horizon" in sky.sun_check(west, *east, None)
    assert sky.sun_check(west, 0.0, 20.0, None) == "" and sky.sun_check(Position(0.0, 20.0, 0.0), *east, None) == ""


def test_a_target_that_sets_is_not_followed_under_the_horizon():
    sky = Sky(Place(site=compose.SIM_SITE, clock=lambda: compose.SIM_START), wedge=lambda: True, south=lambda: 0.0)
    model = pointing.nominal(LAT, 0.0)
    west = next(az for az in range(60, 180) if model.mount_to_sky(az, 10.0)[1] < -0.5)
    here = Position(float(west), 10.0, float(west))
    assert "below the horizon" in sky.sun_check(here, west, 10.0, None)
    assert sky.sun_check(here, west - 10.0, 10.0, None) == ""                    # back up is allowed


@pytest.mark.parametrize("az, travel", [(200.0, 200.0), (160.0, -200.0)])
def test_photos_are_found_after_more_than_half_a_turn(az, travel):
    points = pointing.around(pointing.nominal(LAT, 0.0), 0.0, 50.0, MOUNT_LOW, MOUNT_HIGH, current_az_deg=az, current_travel_deg=travel, count=4)
    assert len(points) == 4 and all(abs(p.travel_deg) <= 270 for p in points)


def test_photos_this_way_from_high_in_the_north():
    model = pointing.nominal(50, 0.0)
    points = pointing.around(model, 0.0, 45.0, MOUNT_LOW, MOUNT_HIGH, current_az_deg=135.0, current_travel_deg=135.0, count=4, toward_deg=135.0)
    wanted = min((model.mount_to_sky(135.0, a) for a in range(-5, 80, 2)), key=lambda x: abs(x[1] - 55))[0]
    assert min(abs(pointing.wrap180(model.mount_to_sky(p.mount_az, p.mount_alt)[0] - wanted)) for p in points[1:]) < 5
