"""Following the sky: the driver on simulated motors, and the session from an aligned mount to STOP."""
import dataclasses
import math
import threading
import time
from concurrent.futures import Future
from datetime import timedelta
from types import SimpleNamespace

import pytest

from astro_rig import pointing
from astro_rig.mount import MountError, MountStopped, driver
from astro_rig.mount import link as links
from astro_rig.mount import protocol as aux
from astro_rig.mount.protocol import Cmd, Dev
from astro_rig.session import compose, runs
from astro_rig.session.worker import SessionError
from astro_rig.sim.mount import SimMount
from fake_ports import FakeMount, wait_until
from test_sim_alignment import TRUTH, go, ideal  # noqa: F401 (a fixture)

SKY = 15.0 / 3600


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(driver, "TRACK_POLL_S", 0.2)
    monkeypatch.setattr(driver, "TRACK_PULL_S", 0.8)


def line(m, az_speed, alt_speed):
    """A path that starts where the mount is and goes on at a steady speed."""
    s, began = m.status(), time.monotonic()

    def path(ahead):
        t = time.monotonic() - began + ahead
        return (s.az_deg + az_speed * t) % 360, s.alt_deg + alt_speed * t
    return path


class Run:
    def __init__(self, m, path):
        self.cancel, self.error = threading.Event(), None

        def work():
            try:
                m.track(path, self.cancel)
            except Exception as exc:
                self.error = exc
        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()

    def end(self, timeout=5):
        self.thread.join(timeout)
        assert not self.thread.is_alive()
        return self.error


def off(m, path):
    m._read_position()
    a, p = m.port.angles(), path(0.0)
    return [abs((x - y + 180) % 360 - 180) * 3600 for x, y in zip(a, p)]


def test_guide_rate_packets():
    p, n = aux.guide(Dev.AZM, 15 / 3600), aux.guide(Dev.ALT, -15 / 3600)
    assert (p.cmd, p.value) == (Cmd.SET_POS_GUIDERATE, 15 * 1024) and (n.cmd, n.value) == (Cmd.SET_NEG_GUIDERATE, 15 * 1024)
    assert len(p.data) == 3 and aux.guide(Dev.ALT, 0.0).value == 0


@pytest.mark.parametrize("az, alt, speeds", [(359.999, 40.0, (3 * SKY, -SKY)), (0.002, 0.003, (-2 * SKY, -2 * SKY))])
def test_it_stays_on_the_path_across_zero(quick, az, alt, speeds):
    m = SimMount(az_deg=az, alt_deg=alt)
    path = line(m, *speeds)
    r = Run(m, path)
    time.sleep(3)
    assert m.status().activity == "track" and max(off(m, path)) < 15
    r.cancel.set()
    assert isinstance(r.end(), MountStopped) and not m.status().moving
    m.close()


def test_stop_ends_it_and_the_motors_stand_still(quick):
    m = SimMount(alt_deg=40.0)
    r = Run(m, line(m, 5 * SKY, 5 * SKY))
    wait_until(lambda: m.status().activity == "track")
    time.sleep(0.5)
    for move in (lambda: m.jog(1, 0, "slow"), lambda: m.goto(10, 40, threading.Event())):
        with pytest.raises(MountError, match="following the sky"):
            move()
    assert r.thread.is_alive()
    assert m.stop() is True
    assert isinstance(r.end(), MountStopped)
    before = m.status()
    time.sleep(0.3)
    after = m.status()
    assert (before.az_deg, before.alt_deg) == (after.az_deg, after.alt_deg)
    m.jog(1, 0, "slow")                                    # free again
    m.close()


def test_limits_and_faults_stop_it(quick):
    m = SimMount(alt_deg=79.999)
    assert "ceiling" in str(Run(m, line(m, 0, 20 * SKY)).end(10))
    m.close()
    m = SimMount(alt_deg=40.0)
    r = Run(m, line(m, SKY, SKY))
    time.sleep(0.6)
    m.port.axes[Dev.AZM].deg += 1.0
    e = r.end()
    assert type(e) is MountError and "jumped" in str(e)
    assert m.status().activity == "idle" and m.status().needs_reconnect
    with pytest.raises(MountError, match="jumped"):
        m.goto(1, 41, threading.Event())
    m.close()
    m = SimMount(alt_deg=40.0)
    for path, why in ((lambda s: (s * 0.2, 40.0), "overhead"), (lambda s: (math.nan, 40.0), "overhead"),
                      (lambda s: (3.0, 40.0), "from where it should be")):
        with pytest.raises(MountError, match=why):          # refused before anything moves
            m.track(path, threading.Event())
    assert all(a.speed == a.wanted == 0 for a in m.port.axes.values())
    m.close()


def test_the_cable_limit_counts_only_outward(quick):
    m = SimMount(alt_deg=40.0)
    m._travel = 270.0005
    r = Run(m, line(m, -5 * SKY, 0))
    time.sleep(1)
    assert r.thread.is_alive()
    r.cancel.set(), r.end()
    m._travel = 269.9999
    assert "cable limit" in str(Run(m, line(m, 5 * SKY, 0)).end(10))
    m.close()


def test_a_motor_that_goes_silent_is_reported(quick, monkeypatch):
    monkeypatch.setattr(links, "HC_REPLY_S", 0.1)
    monkeypatch.setattr(links, "ACK_S", 0.1)
    m = SimMount(alt_deg=40.0)
    r = Run(m, line(m, SKY, SKY))
    time.sleep(0.5)
    m.port.silent = True
    assert "switch the mount off" in str(r.end(20)) and m.stop_unconfirmed
    m.port.silent = False
    assert m.stop() is True
    m.close()


@pytest.mark.parametrize("move", ["track", "goto"])
def test_a_short_power_cut_during_a_move_needs_a_new_connection(quick, move):
    m = SimMount(az_deg=120.0, alt_deg=40.0, goto_deg_s=4.0)
    r = Run(m, line(m, SKY, SKY))
    if move == "goto":
        time.sleep(0.5)
        r.cancel.set(), r.end()
        r.thread = threading.Thread(target=lambda: setattr(r, "error", _error(lambda: m.goto(150, 60, threading.Event()))))
        r.thread.start()
    time.sleep(1)
    for a in m.port.axes.values():
        a.deg = 0.0                                        # the counters restart, the motors stand
        a.speed = a.wanted = 0.0
    assert type(r.end(10)) is MountError and m.status().needs_reconnect and m.status().activity == "idle"
    assert "jumped" in m.status().note
    m.close()


def _error(call):
    try:
        call()
    except Exception as exc:
        return exc


# ---- the session

def test_after_centring_the_object_is_kept_in_the_middle(ideal):  # noqa: F811
    s = ideal
    s.truth[0] = TRUTH
    done = go(s, "M44", 60)
    assert done["state"] == "done"
    wait_until(lambda: s.mount.port.status().activity == "track", 5)
    began, (az, alt) = time.monotonic(), s.mount.port.port.angles()
    here = pointing.Site(compose.SIM_SITE.lat_deg, compose.SIM_SITE.lon_deg)
    was = pointing.altaz_to_radec(*TRUTH.mount_to_sky(az, alt), here, compose.SIM_START)
    snap = s.snapshot()
    assert snap["following"]["name"] == "M44" and 1 < snap["following"]["sharp_s"] <= 30
    assert snap["reasons"]["shoot"] == "" and all("following the sky" in snap["reasons"][k] for k in ("jog", "align", "object", "follow"))
    with pytest.raises(SessionError, match="following"):
        s.set_site(compose.SIM_SITE)
    time.sleep(6)
    s.page_gone()                                           # a page that is loaded again does not end it
    assert s.following.running and s.mount.port.status().activity == "track"
    later = compose.SIM_START + timedelta(seconds=time.monotonic() - began)
    now = pointing.altaz_to_radec(*TRUTH.mount_to_sky(*s.mount.port.port.angles()), here, later)
    assert pointing.separation_deg(was.ra_deg, was.dec_deg, now.ra_deg, now.dec_deg) * 3600 < 30      # the sky went 90
    assert s.stop("STOP was pressed.").result(5) is True
    wait_until(lambda: not s.following.running, 5)
    assert s.following.state == "cancelled" and s.reasons()["follow"] == ""
    s.start_following()
    wait_until(lambda: s.mount.port.status().activity == "track", 5)
    s.stop().result(5)


def test_the_sun_is_looked_at_again_while_following(ideal, monkeypatch):  # noqa: F811
    s = ideal
    s.stop().result(5)
    wait_until(lambda: not s.following.running, 5)
    monkeypatch.setattr("astro_rig.session.session.SUN_AGAIN_S", 1.0)
    s.start_following()
    wait_until(lambda: s.mount.port.status().activity == "track", 5)
    monkeypatch.setattr(s, "parts", dataclasses.replace(s.parts, sun_check=lambda *_a: "Too near the Sun."))
    wait_until(lambda: not s.following.running, 10)
    assert s.following.state == "failed" and "Sun" in s.following.message
    assert s.mount.port.status().activity == "idle" and s.alignment.state == "done"


def test_a_held_arrow_keeps_following_from_starting(ideal, monkeypatch):  # noqa: F811
    s = ideal
    monkeypatch.setattr(s, "_hold", object())
    s._follow_on("M44", s._epoch)
    monkeypatch.undo()
    assert not s.following.running


def test_a_stop_between_centring_and_following_wins(ideal):  # noqa: F811
    s = ideal
    s.stop().result(5)
    wait_until(lambda: not s.following.running, 5)
    epoch = s._epoch
    s.stop().result(5)
    s._follow_on("M44", epoch)
    assert not s.following.running


class Rig:
    def __init__(self, *errors):
        self.errors, self.tracks, self.distrusted = list(errors), 0, ""

    def distrust(self, why):
        self.distrusted = why

    def _done(self, value=None, error=None):
        f = Future()
        f.set_exception(error) if error else f.set_result(value)
        return f

    def position(self):
        return self._done(runs.Position(0, 40, 0))

    def track(self, path, cancel):
        self.tracks += 1
        return self._done(error=self.errors.pop(0))


@pytest.mark.parametrize("again_s, tracks", [(0.0, 2), (60.0, 1)])
def test_only_a_lost_reply_after_a_while_is_tried_again(monkeypatch, again_s, tracks):
    monkeypatch.setattr(runs, "FOLLOW_AGAIN_S", again_s)
    rig = Rig(SessionError("The mount did not answer."), SessionError("Stopped at the altitude ceiling 80 degrees."))
    f = runs.Following(rig, None, lambda _now, _fitted: SimpleNamespace(path=None, sharp_s=lambda: 5.0))
    f.start("M42", None)
    f.join(5)
    assert rig.tracks == tracks and f.state == "failed" and not rig.distrusted


def test_a_mount_that_was_elsewhere_is_not_trusted_any_more():
    rig = Rig(SessionError("The mount is 1.2 degrees from where it should be."))
    f = runs.Following(rig, None, lambda _now, _fitted: SimpleNamespace(path=None, sharp_s=lambda: 5.0))
    f.start("M42", None)
    f.join(5)
    assert f.state == "failed" and rig.distrusted


def test_a_lit_hand_control_without_a_mount_is_named():
    class Unpowered(SimMount):
        def _read_firmware(self):
            self.port.dead = {Dev.AZM, Dev.ALT}            # the hand control runs from USB, the base has no power
            super()._read_firmware()
    with pytest.raises(MountError, match="USB alone powers the hand control"):
        Unpowered()
