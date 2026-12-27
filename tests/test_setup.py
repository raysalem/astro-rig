"""One answer sets everything up: calibrated with the camera on, then aligned. STOP ends all of it."""
import dataclasses
import threading
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest

from astro_rig import pointing
from astro_rig.session import compose
from astro_rig.session.compose import simulated_parts
from astro_rig.session.place import Place
from astro_rig.session.runs import Position
from astro_rig.session.sequence import doubled
from astro_rig.session.session import Session
from astro_rig.session.sky import NIGHT_TEXT, SUN_TEXT, Sky
from astro_rig.session.worker import SessionError
from astro_rig.sim.camera import SimCamera
from fake_ports import wait_until

CHECKS = "astro_rig.session.calibration.Calibration._work"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    gate, asked = threading.Event(), []

    def checks(self, _original):
        while not gate.wait(0.01):
            if self.cancel_event.is_set():
                return "cancelled", "Stopped."
        return "done", ""
    monkeypatch.setattr(CHECKS, checks)
    place = Place(site=compose.SIM_SITE, clock=lambda: compose.SIM_START)
    s = Session(dataclasses.replace(simulated_parts(tmp_path), place=place, align_blocked="", sun_alt=lambda _site, _now: rig_sun[0],
                                    solve=lambda *_a: None, fit_model=lambda _p: None, plan=lambda _now, _low: asked.append(1) or [],
                                    open_camera=lambda: SimCamera(sleep=lambda _s: None, scale=8)), tmp_path)
    rig_sun[0] = -30.0
    s.gate, s.asked = gate, asked
    s.connect("mount").result(10)
    yield s
    s.close()


rig_sun = [-30.0]


def test_one_answer_calibrates_and_aligns(rig):
    s = rig
    assert "camera" in s.reasons()["setup"]
    s.connect("camera").result(20)
    assert not s.reasons()["setup"]
    s.start_setup()
    assert s.calibration.running and s._camera_on and s.place.time_ok and not s.asked
    s.gate.set()
    wait_until(lambda: s.asked, 5)


@pytest.mark.parametrize("why", ["stop", "page"])
def test_nothing_follows_after_stop_or_without_a_page(rig, why):
    s = rig
    s.connect("camera").result(20)
    s.start_setup()
    if why == "stop":
        with s._lock:                            # STOP arrives when the checks have just passed
            s.gate.set()
            s._epoch += 1
    else:
        s.set_page_open(False)
        s.gate.set()
    wait_until(lambda: not s.calibration.running, 5)
    s.calibration.join(5)
    assert s.calibration.state == "done" and not s.asked and s.alignment.state == "idle"


def test_by_day_it_does_not_start(rig):
    s = rig
    s.connect("camera").result(20)
    rig_sun[0] = 20.0
    with pytest.raises(SessionError, match="Sun is up|only while the Sun is down"):
        s.start_setup()
    assert not s.calibration.running


def test_before_an_alignment_nothing_moves_by_itself_in_daylight():
    """The setting may be wrong: a camera that points up would come near the Sun where the mount says it is safe."""
    noon = Sky(Place(site=compose.SIM_SITE, clock=lambda: compose.SIM_START + timedelta(hours=14)))
    for alt in (0.0, 45.0, 78.0):
        assert noon.sun_check(Position(0.0, 0.0, 0.0), 200.0, alt, None) == NIGHT_TEXT
    with pytest.raises(SessionError, match="only while the Sun is down"):
        noon.plan(Position(0.0, 0.0, 0.0), 50.0)


@pytest.mark.parametrize("low", [30, 50, 58, 65])
def test_three_photos_are_always_far_enough_apart(low):
    points = pointing.up_and_around(0, -40, low, 78.0, current_az_deg=0, current_alt_deg=0, count=3)
    pointing.fit([pointing.Point(p.mount_az, p.mount_alt, p.mount_az, p.mount_alt) for p in points])


def test_the_target_is_the_hint_and_only_the_target():
    sky = Sky(Place(site=compose.SIM_SITE, clock=lambda: compose.SIM_START))
    asked = []
    sky._solver = SimpleNamespace(solve=lambda *_a, hint, **_k: asked.append(hint))
    sky.solve(b"", None, None)
    sky._target = ("M42", time.monotonic())
    sky.solve(b"", None, None)
    sky._target = ("M42", time.monotonic() - 1000)           # the arrows may have been used since
    sky.solve(b"", None, None)
    assert asked[0] is None and asked[1] == pytest.approx((83.8, -5.4), abs=0.3) and asked[2] is None


@pytest.mark.parametrize("exposure, took, said", [(15, 39, True), (15, 24, False), (6, 21, True), (6, 15, False), (4, 10, False), (None, 9, False)])
def test_a_camera_that_takes_a_dark_photo_each_time_is_noticed(exposure, took, said):
    assert doubled(exposure, took) is said
