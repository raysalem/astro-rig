"""A camera that looks straight up while the tube is level: aligned, aimed and followed, by night only."""
import dataclasses
from datetime import timedelta

import pytest

from astro_rig import pointing
from astro_rig.pointing.model import Point
from astro_rig.session import compose
from astro_rig.session.compose import build_session, simulated_parts
from astro_rig.session.defaults import Defaults
from astro_rig.session.place import Place
from astro_rig.session.runs import Position
from astro_rig.session.sky import MOUNT_HIGH, MOUNT_LOW, UP_TEXT, Sky
from astro_rig.session.worker import SessionError
from astro_rig.sim.camera import SimCamera
from astro_rig.sim.sky import Misalignment
from astro_rig.solving.solver import Solved
from fake_ports import wait_until

TRUTH = dataclasses.replace(Misalignment(), alt_zero_deg=88.0)      # not quite straight up
SITE = pointing.Site(compose.SIM_SITE.lat_deg, compose.SIM_SITE.lon_deg)


@pytest.fixture(scope="module")
def rig(tmp_path_factory):
    tmp, opened = tmp_path_factory.mktemp("up"), []
    place, defaults = Place(site=compose.SIM_SITE, clock=lambda: compose.SIM_START), Defaults()
    base = simulated_parts(tmp, goto_deg_s=200.0)

    def open_mount(callback):
        opened[:] = [base.open_mount(callback)]
        return opened[0]

    def solve(_jpeg, _shot, _cancel):
        c = pointing.altaz_to_radec(*TRUTH.mount_to_sky(*opened[0].port.angles()), SITE, place.clock())
        return Solved(True, ra_deg=c.ra_deg, dec_deg=c.dec_deg)
    sky = Sky(place, camera_up=lambda: defaults.camera_up, photos=lambda: defaults.photos,
              toward=lambda: defaults.toward)
    s = build_session(dataclasses.replace(base, **{**sky.parts(), "solve": solve, "label": None}, open_mount=open_mount,
                                          open_camera=lambda: SimCamera(sleep=lambda _s: None, scale=8), place=place,
                                          defaults=defaults, align_blocked="", settle_s=0.0, calibrate=False), tmp)
    s.sky = sky
    s.connect("mount").result(10)
    s.connect("camera").result(20)
    s.confirm_level()
    s.save_defaults({"camera_points": "up"})
    s.start_alignment(52)
    wait_until(lambda: not s.alignment.running, 60)
    yield s
    s.close()


def test_it_aligns_and_the_photos_look_where_they_should(rig):
    s = rig
    assert s.alignment.state == "done", s.snapshot()["alignment"]
    heights = [TRUTH.mount_to_sky(p.result.az_deg, p.result.alt_deg)[1] for p in s.alignment.points]
    assert heights[0] > 82 and min(heights) > 45             # first straight up, then no ground
    model = s.alignment.model.model
    assert model.looks_up and model.alt_offset_deg == pytest.approx(88, abs=0.3) and s.alignment.model.error_deg < 0.05
    for az in range(0, 360, 30):
        for alt in (15, 40, 65, 85):
            to = model.sky_to_mount(az, alt)
            assert pointing.separation_deg(*TRUTH.mount_to_sky(to.az_deg, to.alt_deg), az, alt) < 0.1
            assert to.exact and MOUNT_LOW <= to.alt_deg <= MOUNT_HIGH


def test_an_object_is_centred_and_followed(rig):
    s = rig
    s.start_centring("Regulus")
    wait_until(lambda: not s.centring.running, 30)
    assert s.centring.state == "done" and s.snapshot()["centring"]["centred"], s.snapshot()["centring"]
    wait_until(lambda: s.following.running, 5)
    s.stop().result(5)
    wait_until(lambda: not s.following.running, 5)
    here = s.position().result(5)
    path = s.sky.follow(here, s.alignment.model).path
    az, alt = TRUTH.mount_to_sky(here.az_deg, here.alt_deg)
    star = pointing.altaz_to_radec(az, alt, SITE, compose.SIM_START)
    late = pointing.radec_to_altaz(*star, SITE, compose.SIM_START + timedelta(minutes=20))
    assert pointing.separation_deg(*TRUTH.mount_to_sky(*path(1200.0)), *late) < 0.1


def test_what_is_too_low_is_called_too_low(rig):
    s = rig
    assert "Too low" in s.sky._out_of_reach(100.0, 10.5, pointing.sun_position(SITE, compose.SIM_START), s.alignment.model)


def test_by_day_nothing_moves_by_itself(rig):
    s = rig
    noon = Sky(Place(site=compose.SIM_SITE, clock=lambda: compose.SIM_START + timedelta(hours=14)), camera_up=lambda: True)
    forward = Sky(noon._place)
    here = Position(0.0, 0.0, 0.0)
    assert noon.sun_check(here, 5, 5, None) == UP_TEXT
    assert forward.sun_check(here, 5, 5, s.alignment.model) == UP_TEXT      # the model knows it, whatever the default says
    with pytest.raises(SessionError, match="Sun is down"):
        noon.plan(here, 52.0)


@pytest.mark.parametrize("offset", [-60, -5, 0, 3, 40, 75, 90, 105])
def test_the_fit_finds_any_direction_of_the_camera(offset):
    truth = dataclasses.replace(TRUTH, alt_zero_deg=float(offset))
    seen = [Point(az, alt, *truth.mount_to_sky(az, alt)) for az, alt in ((0, 2), (20, 38), (110, 28), (200, 35), (290, 24))]
    model = pointing.fit(seen)
    assert model.rms_deg < 0.01 and model.alt_offset_deg == pytest.approx(offset, abs=0.1)


def test_three_photos_are_enough(rig):
    s = rig
    wait_until(lambda: not s.reasons()["align"], 5)
    s.save_defaults({"photos": 3})
    try:
        s.start_alignment(52)
        wait_until(lambda: not s.alignment.running, 60)
        assert s.alignment.state == "done" and len(s.alignment.points) == 3, s.snapshot()["alignment"]
        model = s.alignment.model.model
        assert model.alt_offset_deg == pytest.approx(88, abs=0.5)
        for az in range(0, 360, 45):
            to = model.sky_to_mount(az, 45)
            assert pointing.separation_deg(*TRUTH.mount_to_sky(to.az_deg, to.alt_deg), az, 45) < 0.2
    finally:
        s.save_defaults({"photos": 5})


def test_the_photos_go_where_the_tube_was_turned_and_it_says_how_the_mount_stood(rig):
    s = rig
    wait_until(lambda: not s.reasons()["align"], 5)
    s.save_defaults({"photos": 4})
    s.set_toward(200.0)
    try:
        s.start_alignment(52)
        wait_until(lambda: not s.alignment.running, 60)
        assert s.alignment.state == "done", s.snapshot()["alignment"]
        tube = TRUTH.mount_to_sky(200.0, -88.0)[0]                 # where the front of the tube looks
        for q in s.alignment.points[1:]:
            assert abs(pointing.wrap180(TRUTH.mount_to_sky(q.result.az_deg, q.result.alt_deg)[0] - tube)) < 66
        stood = s.defaults.values["stood"]
        assert stood["lean_deg"] == pytest.approx(TRUTH.tilt_deg, abs=0.2) and stood["camera_deg"] == pytest.approx(88, abs=0.3)
        assert abs(pointing.wrap180(stood["lean_az"] - TRUTH.tilt_towards_deg)) < 20
        s._level_ok and s.confirm_level()
        assert s.defaults.toward is None                          # the numbers of the mount are new after a start
    finally:
        s.set_toward(None)
        s.save_defaults({"photos": 5})
