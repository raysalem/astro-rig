"""A whole alignment on simulated devices: does the fitted model find how the simulated mount really stands?"""
import dataclasses
import io
import time

import pytest
from PIL import Image

from astro_rig import pointing
from astro_rig.session import compose
from astro_rig.session.compose import build_session, installed_parts, simulated_parts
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


def align(parts, tmp_path, timeout):
    s = build_session(parts, tmp_path)
    try:
        s.connect("mount").result(10)
        s.connect("camera").result(20)
        s.confirm_level()
        assert s.reasons()["align"] == ""
        s.start_alignment()
        wait_until(lambda: not s.alignment.running or s.alignment.state == "waiting", timeout)
        return s, s.snapshot()["alignment"]
    finally:
        s.close()


def test_model_finds_the_hidden_misalignment_with_a_perfect_solver(tmp_path):
    """No catalogue or ASTAP needed: the solver is replaced by the truth."""
    clock = lambda: compose.SIM_START                                                # noqa: E731
    here = pointing.Site(*compose.SIM_SITE)
    base = simulated_parts(tmp_path, goto_deg_s=200.0)
    opened = []

    def open_mount(callback):
        opened[:] = [base.open_mount(callback)]
        return opened[0]

    def solve(_jpeg, _shot, _cancel):
        sky = TRUTH.mount_to_sky(*opened[0].port.angles())
        return Solved(True, ra_deg=pointing.altaz_to_radec(*sky, here, clock()).ra_deg,
                      dec_deg=pointing.altaz_to_radec(*sky, here, clock()).dec_deg)
    solving = compose.solving_parts(compose.SIM_SITE, clock, True)
    from astro_rig.sim.camera import SimCamera
    parts = dataclasses.replace(base, **{**solving, "solve": solve, "label": None}, open_mount=open_mount, clock=clock,
                                open_camera=lambda: SimCamera(sleep=lambda _s: None, scale=8), align_blocked="",
                                settle_s=0.0)
    s, view = align(parts, tmp_path, 60)
    assert view["state"] == "done", view
    assert view["error_deg"] < 0.02 and worst_error(s.alignment.model.model) < 0.05


@pytest.mark.skipif(no_solver, reason="needs ASTAP and the star catalogue on this computer")
def test_whole_alignment_with_real_solving(tmp_path):
    began = time.monotonic()
    s, view = align(simulated_parts(tmp_path, goto_deg_s=60.0), tmp_path, 180)
    assert view["state"] == "done", view
    assert [p["state"] for p in view["points"]] == ["solved"] * 5
    model = s.alignment.model.model
    print(f"\nalignment {time.monotonic() - began:.0f} s, rms {view['error_deg']:.4f}, "
          f"worst over the sky {worst_error(model):.4f} deg, notes {view['notes']}")
    assert worst_error(model) < 0.5
    wait_until(lambda: all(p.labelled for p in s.alignment.points), 20)
    assert view["notes"] == [] or "names" not in " ".join(view["notes"])
    assert Image.open(io.BytesIO(s.photos.get(s.alignment.points[0].labelled))).width == 1600


def test_without_the_catalogue_alignment_is_off_and_says_why(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRO_ID_DATA", str(tmp_path / "empty"))
    parts = installed_parts(True, tmp_path)
    assert "random and cannot be solved" in parts.align_blocked and parts.solve is None
    camera = parts.open_camera()
    assert camera.live_frame()


def test_real_devices_keep_alignment_off(tmp_path):
    parts = installed_parts(False, tmp_path)                 # opens nothing
    assert parts.align_blocked == "Not checked on the real mount yet." and not parts.simulated
    assert parts.sun_check is None                           # so every GoTo is refused


def test_sun_check_refuses_by_day_and_allows_by_night():
    day = compose.SIM_START.replace(hour=9)
    by_day = compose.solving_parts(compose.SIM_SITE, lambda: day, True)["sun_check"]
    by_night = compose.solving_parts(compose.SIM_SITE, lambda: compose.SIM_START, True)["sun_check"]
    assert "Sun" in by_day(0, 0, 90, 50) and by_night(0, 0, 90, 50) == ""
