"""A whole alignment on simulated devices: does the fitted model find how the simulated mount really stands?"""
import dataclasses
import io
import math
import random
import time
from contextlib import contextmanager

import pytest
from PIL import Image

from astro_rig import pointing
from astro_rig.session import compose
from astro_rig.session.compose import build_session, installed_parts, simulated_parts
from astro_rig.session.place import Place
from astro_rig.session.runs import Position, SolvedPoint
from astro_rig.session.sky import MOUNT_HIGH, MOUNT_LOW, Sky
from astro_rig.session.worker import SessionError
from astro_rig.sim.camera import SimCamera
from astro_rig.sim.mount import SimMount
from astro_rig.sim.sky import Misalignment
from astro_rig.solving import HIPPARCOS, missing
from astro_rig.solving.solver import Solved, engine
from fake_ports import wait_until

no_catalogue = bool(missing([HIPPARCOS]))
no_solver = no_catalogue or engine.find_astap()[0] is None
TRUTH = Misalignment()


def worst_error(model) -> float:
    """Largest distance between where the model says the camera looks and where it really looks."""
    return max(pointing.separation_deg(*model.mount_to_sky(az, alt), *TRUTH.mount_to_sky(az, alt))
               for az in range(0, 360, 15) for alt in range(5, 81, 15))


@contextmanager
def aligned(parts, tmp_path, timeout):
    s = build_session(dataclasses.replace(parts, calibrate=False), tmp_path)      # test_calibration.py has that
    try:
        s.connect("mount").result(10)
        s.connect("camera").result(20)
        s.confirm_level()
        assert s.reasons()["align"] == "" and s.reasons()["object"] == "Align first."
        s.start_alignment()
        wait_until(lambda: not s.alignment.running or s.alignment.state == "waiting", timeout)
        assert s.alignment.state == "done", s.snapshot()["alignment"]
        yield s
    finally:
        s.close()


def go(s, name, timeout):
    s.stop().result(5)                                     # it may still follow the object before
    wait_until(lambda: not s.reasons()["object"], 5)
    s.start_centring(name)
    wait_until(lambda: not s.centring.running, timeout)
    return s.snapshot()["centring"]


def true_aim_error(name, point, truth):
    """Degrees between the object and where the simulated camera really looked, at the time of the photo."""
    here = pointing.Site(compose.SIM_SITE.lat_deg, compose.SIM_SITE.lon_deg)
    obj, = (o for o in pointing.search(name) if o.name == name)
    seen = point.result
    return pointing.separation_deg(*pointing.radec_to_altaz(*obj.position(here, seen.when), here, seen.when),
                                   *truth.mount_to_sky(seen.az_deg, seen.alt_deg))


@pytest.fixture(scope="module")
def ideal(tmp_path_factory):
    """The whole rig with a solver that reads the truth: no catalogue, no ASTAP. `truth[0]` can be changed."""
    truth, opened, tmp_path = [TRUTH], [], tmp_path_factory.mktemp("ideal")
    here = pointing.Site(compose.SIM_SITE.lat_deg, compose.SIM_SITE.lon_deg)
    place = Place(site=compose.SIM_SITE, clock=lambda: compose.SIM_START)
    base = simulated_parts(tmp_path, goto_deg_s=200.0)

    def open_mount(callback):
        opened[:] = [base.open_mount(callback)]
        return opened[0]

    def solve(_jpeg, _shot, _cancel):
        c = pointing.altaz_to_radec(*truth[0].mount_to_sky(*opened[0].port.angles()), here, place.clock())
        return Solved(True, ra_deg=c.ra_deg, dec_deg=c.dec_deg)
    parts = dataclasses.replace(base, **{**Sky(place).parts(), "solve": solve, "label": None}, open_mount=open_mount,
                                open_camera=lambda: SimCamera(sleep=lambda _s: None, scale=8), place=place,
                                align_blocked="", settle_s=0.0)
    with aligned(parts, tmp_path, 60) as s:
        s.truth = truth
        yield s


def test_alignment_and_objects_with_a_perfect_solver(ideal):
    s = ideal
    assert s.alignment.model.error_deg < 0.02 and worst_error(s.alignment.model.model) < 0.05
    view = go(s, "Regulus", 30)
    assert view["state"] == "done" and view["centred"] and len(view["points"]) == 1
    assert true_aim_error("Regulus", s.centring.points[-1], TRUTH) < 0.1

    # the mount now points 0.8 and 0.5 degrees off its model: seen in the photo and corrected
    s.truth[0] = dataclasses.replace(TRUTH, az_zero_deg=TRUTH.az_zero_deg + 0.8, alt_zero_deg=TRUTH.alt_zero_deg - 0.5)
    view = go(s, "Jupiter", 30)
    assert view["state"] == "done" and view["centred"] and len(view["points"]) == 2
    assert view["points"][0]["off_deg"] > 0.5
    assert true_aim_error("Jupiter", s.centring.points[-1], s.truth[0]) < 0.1

    # turned by hand: no correction can be trusted
    s.truth[0] = dataclasses.replace(TRUTH, az_zero_deg=TRUTH.az_zero_deg + 25)
    view = go(s, "Regulus", 30)
    assert view["state"] == "failed" and "Align again" in view["message"]


def test_objects_out_of_reach_say_why_and_do_not_move(ideal):
    s = ideal
    rows = {r["name"]: r for text in ("", "Sirius", "Vega", "Achernar", "Regulus") for r in s.list_objects(text)}
    assert rows["Regulus"]["why"] == "" and rows["Regulus"]["rising"]
    assert "horizon" in rows["Achernar"]["why"]
    for name, why in (("Achernar", "horizon"), ("Vega", "Too low"), ("Nothing", "not in the list")):
        with pytest.raises(SessionError, match=why):
            s.start_centring(name)
    assert not s.centring.running


@pytest.mark.skipif(no_solver, reason="needs ASTAP and the star catalogue on this computer")
def test_whole_alignment_and_an_object_with_real_solving(tmp_path):
    began = time.monotonic()
    with aligned(simulated_parts(tmp_path, goto_deg_s=60.0), tmp_path, 180) as s:
        view, model = s.snapshot()["alignment"], s.alignment.model.model
        print(f"\nalignment {time.monotonic() - began:.0f} s, rms {view['error_deg']:.4f}, "
              f"worst over the sky {worst_error(model):.4f} deg, notes {view['notes']}")
        assert [p["state"] for p in view["points"]] == ["solved"] * 5 and worst_error(model) < 0.5
        wait_until(lambda: all(p.labelled for p in s.alignment.points), 20)
        assert Image.open(io.BytesIO(s.photos.get(s.alignment.points[0].labelled))).width == 640
        began = time.monotonic()
        view = go(s, "Jupiter", 90)
        truth = true_aim_error("Jupiter", s.centring.points[-1], TRUTH)
        print(f"object {time.monotonic() - began:.0f} s, photos {len(view['points'])}, seen "
              f"{[round(p['off_deg'], 3) for p in view['points']]}, truth {truth:.4f} deg")
        assert view["centred"] and truth < 0.1


def test_without_the_catalogue_alignment_is_off_and_says_why(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRO_ID_DATA", str(tmp_path / "empty"))
    parts = installed_parts(True, tmp_path)
    assert "random and cannot be solved" in parts.align_blocked and parts.solve is None
    camera = parts.open_camera()
    assert camera.live_frame()


def test_real_devices_have_everything_behind_the_calibration(tmp_path):
    parts = installed_parts(False, tmp_path)                 # opens nothing
    assert parts.calibrate and not parts.simulated and not parts.align_blocked
    assert parts.sun_check and parts.plan and parts.fit_model and parts.objects and parts.follow
    assert parts.solve and parts.label and parts.new_stack
    s = build_session(parts, tmp_path)
    try:
        for start in (s.start_alignment, s.start_calibration, s.start_following, lambda: s.start_centring("Jupiter")):
            with pytest.raises(SessionError):
                start()
    finally:
        s.close()


def fitted_to_truth(sky, when):
    here = pointing.Site(compose.SIM_SITE.lat_deg, compose.SIM_SITE.lon_deg)
    points = []
    for az, alt in ((0, 30), (72, 60), (144, 40), (216, 70), (288, 50)):
        c = pointing.altaz_to_radec(*TRUTH.mount_to_sky(az, alt), here, when)
        points.append(SolvedPoint(az, alt, when, None, Solved(True, ra_deg=c.ra_deg, dec_deg=c.dec_deg)))
    return sky.fit_model(points)


def test_sun_check_never_lets_the_real_path_near_the_sun():
    """Random slews, followed step by step in the simulator's truth, both axes at different speeds."""
    day = compose.SIM_START.replace(hour=10)
    sky = Sky(Place(site=compose.SIM_SITE, clock=lambda: day))
    fitted = fitted_to_truth(sky, day)
    sun = pointing.sun_position(pointing.Site(40.0, 0.0), day)
    assert sun.alt_deg > 30
    rng, allowed, long_way = random.Random(4), 0, 0
    for _ in range(250):
        az0, travel, to_az = rng.uniform(0, 360), rng.uniform(-265, 265), rng.uniform(0, 360)
        alt0, to_alt = rng.uniform(0, 78), rng.uniform(5, 78)
        if sky.sun_check(Position(az0, alt0, travel), to_az, to_alt, fitted):
            continue
        allowed += 1
        way = pointing.wrap180(to_az - az0)
        if abs(travel + way) > 270:
            way, long_way = way - math.copysign(360, way), long_way + 1
        for i, j in ((i, j) for i in range(21) for j in range(21)):
            where = TRUTH.mount_to_sky(az0 + way * i / 20, alt0 + (to_alt - alt0) * j / 20)
            assert pointing.separation_deg(*where, *sun) >= 20
    assert allowed > 25 and long_way > 0


def test_sun_check_before_alignment_and_by_night():
    now = Position(0, 0, 0)
    for hour, safe in ((9, False), (22, True)):
        when = compose.SIM_START.replace(hour=hour)
        sky = Sky(Place(site=compose.SIM_SITE, clock=lambda when=when: when))
        assert (sky.sun_check(now, 90, 50, None) == "") is safe


def test_object_near_the_sun_is_refused():
    day = compose.SIM_START.replace(hour=12)
    sky = Sky(Place(site=compose.SIM_SITE, clock=lambda: day))
    fitted = fitted_to_truth(sky, day)
    row, = (r for r in sky.listing("Venus", fitted) if r["name"] == "Venus")
    assert row["why"] == "Too near the Sun."
    with pytest.raises(SessionError, match="Too near the Sun"):
        sky.aim("Venus", fitted, Position(0, 0, 0), None)


def test_the_limits_shown_are_the_limits_of_the_mount():
    mount = SimMount()
    try:
        assert (mount.alt_floor, mount.alt_ceiling, mount.az_travel) == (MOUNT_LOW, MOUNT_HIGH, 270.0)
    finally:
        mount.close()
