import threading
import time

import pytest

from astro_rig.mount import MountError, MountStopped
from astro_rig.mount import link as links
from astro_rig.sim.mount import SimMount


@pytest.fixture
def sim():
    m = SimMount(goto_deg_s=60.0)
    yield m
    m.port.silent = False
    m.close()


def test_starts_like_a_mount_just_switched_on(sim):
    s = sim.status()
    assert (s.az_deg, s.alt_deg, s.moving, s.link) == (0, 0, False, "simulated mount")


def test_goto_and_limits(sim):
    sim.goto(350, 30, threading.Event())
    s = sim.status()
    assert (s.az_deg, s.alt_deg) == (pytest.approx(350, abs=0.05), pytest.approx(30, abs=0.05))
    with pytest.raises(MountError, match="outside"):
        sim.goto(0, 85, threading.Event())


def test_goto_takes_real_time_and_can_be_cancelled():
    m = SimMount()
    cancel = threading.Event()
    threading.Timer(1.0, cancel.set).start()
    with pytest.raises(MountStopped):
        m.goto(90, 0, cancel)
    assert 1.0 < m.status().az_deg < 6.0                   # speeds up, then at most 4 deg/s
    m.close()


def test_jog_speeds_up_and_the_watchdog_stops_it(sim):
    sim.jog("az", 1, "fast")
    time.sleep(1.8)
    s = sim.status()
    assert not s.moving and 0.7 < s.az_deg < 2.2
    assert sim.status().az_deg == s.az_deg


def test_unconfirmed_stop(sim, monkeypatch):
    monkeypatch.setattr(links, "HC_REPLY_S", 0.1)
    monkeypatch.setattr(links, "ACK_S", 0.1)
    sim.port.silent = True
    assert sim.stop() is False and sim.status().stop_unconfirmed
    with pytest.raises(MountError, match="switch the mount off"):
        sim.jog("az", 1, "slow")
    sim.port.silent = False
    assert sim.stop() is True and not sim.status().stop_unconfirmed
