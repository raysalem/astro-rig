"""The calibration after every connection: what it measures, what it refuses, and the order of the start-up."""
import dataclasses
import math
import re
import time

import pytest

from astro_rig.mount import driver
from astro_rig.mount.protocol import Cmd, Dev
from astro_rig.session import calibration, compose
from astro_rig.session.calibration import Check
from astro_rig.session.compose import build_session, simulated_parts
from astro_rig.session.session import CAMERA_OFF, NOT_CALIBRATED
from astro_rig.session.worker import SessionError
from fake_ports import wait_until


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(calibration, "FOLLOW_S", 2.5)
    monkeypatch.setattr(calibration, "SETTLE_S", 1.5)
    monkeypatch.setattr(driver, "TRACK_POLL_S", 0.3)
    monkeypatch.setattr(driver, "TRACK_PULL_S", 0.9)
    parts = dataclasses.replace(simulated_parts(tmp_path, goto_deg_s=40.0), align_blocked="", plan=lambda _now: [],
                                solve=lambda *_a, **_k: None, fit_model=lambda _p: None, label=None)
    s = build_session(parts, tmp_path)
    s.connect("mount").result(10)
    yield s
    s.close()


def calibrate(s):
    s.start_calibration()
    wait_until(lambda: not s.calibration.running, 60)
    return s.snapshot()["calibration"]


def test_the_order_of_the_start_up(rig):
    s = rig
    with pytest.raises(SessionError):
        s.start_calibration()                              # not level yet
    s.confirm_level()
    assert s.reasons()["align"] == NOT_CALIBRATED and s.reasons()["calibrate"] == "" and s.reasons()["jog"] == ""
    with pytest.raises(SessionError, match="Calibrate"):
        s.confirm_camera()
    s.start_calibration()
    assert "calibrated" in s.reasons()["jog"]
    wait_until(lambda: not s.calibration.running, 60)
    c = s.snapshot()["calibration"]
    assert c["state"] == "done", c
    assert len(c["checks"]) == 8 and all(k["ok"] and k["error_deg"] <= k["limit_deg"] for k in c["checks"])
    here = s.position().result(5)
    assert math.hypot((here.az_deg + 180) % 360 - 180, here.alt_deg) < 0.05        # back where it was
    assert s.reasons()["align"] == CAMERA_OFF
    s.confirm_camera()
    assert s.reasons()["align"] == "Connect the camera first." and s.snapshot()["mount"]["camera_on"]
    s._new_zero()                                          # switched off and on: everything again
    s.confirm_level()
    assert s.reasons()["align"] == NOT_CALIBRATED and s.snapshot()["calibration"]["checks"] == []


@pytest.mark.parametrize("fault, says", [("reversed", "where it should be|Outside the limit"), ("stuck", "Outside the limit|where it should be"),
                                         ("short", "GoTo")])
def test_a_mount_that_does_something_else_fails(rig, monkeypatch, fault, says):
    s, port = rig, rig.mount.port.port
    s.confirm_level()
    real = port._apply

    def wrong(p):
        if fault == "reversed" and p.cmd in (Cmd.SET_POS_GUIDERATE, Cmd.SET_NEG_GUIDERATE) and p.dst == Dev.ALT:
            p = dataclasses.replace(p, cmd=Cmd.SET_NEG_GUIDERATE if p.cmd == Cmd.SET_POS_GUIDERATE else Cmd.SET_POS_GUIDERATE)
        if fault == "stuck" and p.cmd in (Cmd.SET_POS_GUIDERATE, Cmd.SET_NEG_GUIDERATE) and p.dst == Dev.AZM:
            p = dataclasses.replace(p, data=bytes(3))
        return real(p)
    if fault == "short":
        monkeypatch.setattr(calibration, "GOTO_LIMIT_DEG", -1.0)
    else:
        monkeypatch.setattr(port, "_apply", wrong)
    c = calibrate(s)
    assert c["state"] == "failed" and re.search(says, c["message"]), c
    assert s.reasons()["align"] == NOT_CALIBRATED
    with pytest.raises(SessionError):
        s.confirm_camera()


def test_stop_ends_it_and_nothing_moves_afterwards(rig):
    s = rig
    s.confirm_level()
    s.start_calibration()
    wait_until(lambda: s.mount.port.status().activity == "track", 10)
    assert s.stop("STOP was pressed.").result(5) is True
    wait_until(lambda: not s.calibration.running, 5)
    wait_until(lambda: s.mount.port.status().activity == "idle", 5)
    before = s.position().result(5)
    time.sleep(0.5)
    assert s.calibration.state == "cancelled" and s.position().result(5) == before
    assert s.reasons()["align"] == NOT_CALIBRATED


def test_a_check_without_a_number_is_not_passed():
    assert not Check("x", math.nan, 1.0).ok and Check("x", 1.0, 1.0).ok and not Check("x", 1.01, 1.0).ok


def test_real_and_simulated_devices_both_calibrate(tmp_path):
    assert all(compose.installed_parts(sim, tmp_path).calibrate for sim in (True, False))
