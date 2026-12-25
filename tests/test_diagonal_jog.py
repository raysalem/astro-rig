"""Both motors at once: the same safety as for one, for both. On the simulated mount, real time."""
import threading
import time

import pytest

from astro_rig.mount import MountError, MountStopped, driver
from astro_rig.mount import link as links
from astro_rig.mount.protocol import Cmd, Dev
from astro_rig.sim.mount import SimMount

DIAGONALS = [(1, 1), (-1, -1), (1, -1), (-1, 1)]


class Wire:
    """Records the motor commands and may act just before one of them is carried out."""

    def __init__(self, port):
        self.sent, self.before, self._write = [], None, port.write
        port.write = self.write

    def write(self, raw):
        if raw[:1] == b"P" and raw[3] in (Cmd.MOVE_POS, Cmd.MOVE_NEG):
            rate = raw[4] if raw[3] == Cmd.MOVE_POS else -raw[4]
            if self.before:
                self.before(raw[2], rate)
            self.sent.append((Dev(raw[2]), rate))
        self._write(raw)

    def starts(self):
        return [x for x in self.sent if x[1]]


@pytest.fixture
def make():
    made = []

    def _make(alt=20.0, **options):
        m = SimMount(az_deg=50.0, alt_deg=alt, **options)
        m.wire = Wire(m.port)
        made.append(m)
        return m
    yield _make
    for m in made:
        m.wire.before = None
        m.port.silent = False
        m.port.dead.clear()
        m.close()


def turning(m):
    """Asks the motors themselves, not the Mount."""
    return [ax.name for ax, a in m.port.axes.items() if a.speed or a.wanted]


def hold(m, press, secs):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        m.keep_alive(press)
        time.sleep(0.05)


def wait_for(what, secs=4.0):
    end = time.monotonic() + secs
    while not what():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


def ended(m):
    wait_for(lambda: m.status().activity == "idle")
    assert turning(m) == [] and not m.stop_unconfirmed
    return m.status().note


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(links, "HC_REPLY_S", 0.2)
    monkeypatch.setattr(links, "ACK_S", 0.2)


@pytest.mark.parametrize("az,alt", DIAGONALS)
def test_both_motors_run_together_and_stop_together(make, az, alt):
    m = make()
    press = m.jog(az, alt, "fast")
    assert m.wire.starts() == [(Dev.AZM, 8 * az), (Dev.ALT, 8 * alt)]
    hold(m, press, 1.0)
    assert turning(m) == ["AZM", "ALT"] and m.status().activity == "jog"
    assert m.stop() is True and turning(m) == []
    s = m.status()
    assert (s.az_deg - 50) * az > 0.5 and (s.alt_deg - 20) * alt > 0.5


def test_release_stops_both(make):
    m = make()
    m.jog(1, 1, "medium")
    assert "holds the button" in ended(m)


def test_hard_cap_stops_both(make, monkeypatch):
    monkeypatch.setattr(driver, "JOG_MAX_S", 0.6)
    m = make()
    hold(m, m.jog(-1, 1, "medium"), 1.0)
    assert "without a pause" in ended(m)


@pytest.mark.parametrize("alt,d_alt,word", [(-3.5, -1, "floor"), (78.5, 1, "ceiling")])
def test_altitude_limit_stops_azimuth_too(make, alt, d_alt, word):
    m = make(alt=alt)
    hold(m, m.jog(1, d_alt, "fast"), 1.6)
    assert word in ended(m) and -5.3 < m.status().alt_deg < 80.3       # as with one axis at this speed


def test_cable_limit_stops_altitude_too(make):
    m = make()
    m._travel = 268.5
    hold(m, m.jog(1, 1, "fast"), 1.6)
    assert "cable limit" in ended(m) and m.status().cable_travel_deg < 270.3


@pytest.mark.parametrize("where", ["floor", "ceiling", "cable"])
def test_either_axis_at_its_limit_refuses_the_whole_move(make, where):
    m = make(alt={"floor": -5.01, "ceiling": 80.01}.get(where, 20.0))
    if where == "cable":
        m._travel = -270.0
    with pytest.raises(MountError, match=where):
        m.jog(-1, 1 if where == "ceiling" else -1, "slow")
    assert m.wire.sent == []


def test_the_axis_that_should_stand_still_is_watched_too(make):
    """Azimuth only, but altitude runs off towards the floor."""
    m = make(alt=0.0)
    press = m.jog(1, 0, "slow")
    m.port.axes[Dev.ALT].wanted = -2.0
    hold(m, press, 2.2)
    assert "floor" in ended(m) and m.status().alt_deg > -5.6


def test_second_motor_does_not_answer_once(make):
    """The first is already turning: both are stopped, confirmed, and the reason is a fault."""
    m = make()

    def lose(axis, rate):
        if rate:
            m.port.dead = {Dev.ALT} if axis == Dev.ALT else set()
        else:
            m.port.dead = set()
    m.wire.before = lose
    with pytest.raises(MountError, match="did not answer") as e:
        m.jog(1, 1, "fast")
    assert e.type is MountError and m.wire.starts() == [(Dev.AZM, 8), (Dev.ALT, 8)]
    assert "did not answer" in ended(m)


def test_dead_second_motor_stops_the_first_and_locks(make, quick):
    m = make()
    said = []
    m.on_stop_unconfirmed = lambda: said.append(1)
    m.port.dead = set()
    m.wire.before = lambda axis, rate: m.port.dead.add(Dev.ALT) if axis == Dev.ALT else None
    with pytest.raises(MountError, match="switch the mount off"):
        m.jog(1, 1, "fast")
    assert turning(m) == [] and said and m.status().stop_unconfirmed
    with pytest.raises(MountError, match="switch the mount off"):
        m.jog(1, 0, "slow")                                # azimuth alone is refused as well
    m.wire.before = None
    m.port.dead.clear()
    assert m.stop() is True


def test_silence_from_the_second_start_on(make, quick):
    """The hand control still obeys but answers nothing any more."""
    m = make()

    def mute(axis, rate):
        if axis == Dev.ALT and rate:
            m.port.silent = True
    m.wire.before = mute
    with pytest.raises(MountError, match="switch the mount off"):
        m.jog(-1, 1, "fast")
    assert m.stop_unconfirmed and turning(m) == []


def test_link_breaks_at_the_second_start(make):
    m = make()
    broken = []

    def unplug(axis, rate):
        if axis == Dev.ALT and rate and not broken:
            broken.append(1)
            raise OSError("unplugged")
    m.wire.before = unplug
    with pytest.raises(MountError, match="unplugged"):
        m.jog(1, 1, "fast")
    assert broken and "unplugged" in ended(m)


def test_stop_between_the_two_starts_wins(make):
    m = make()
    got, threads = [], []

    def press_stop(axis, rate):
        if axis == Dev.AZM and rate:
            threads.append(threading.Thread(target=lambda: got.append(m.stop())))
            threads[0].start()
            time.sleep(0.05)
    m.wire.before = press_stop
    with pytest.raises(MountStopped):
        m.jog(1, 1, "fast")
    threads[0].join(5)
    assert got == [True] and m.wire.starts() == [(Dev.AZM, 8)] and ended(m) == ""


def test_a_motor_that_ignores_the_stop_is_not_a_confirmed_stop(make, monkeypatch):
    """Everything is acknowledged, but altitude goes on turning."""
    monkeypatch.setattr(links, "STILL_LIMIT_S", 0.4)
    m = make()
    m.jog(1, 1, "medium")
    m.wire.before = lambda axis, rate: m.port.axes[Dev.ALT].__setattr__("wanted", 0.5)
    real = m.port._apply

    def deaf_altitude(p):
        if p.dst == Dev.ALT and p.cmd != Cmd.GET_POSITION:        # a stop is two commands
            return b""
        return real(p)
    m.port._apply = deaf_altitude
    assert m.stop() is False and m.stop_unconfirmed
    m.port._apply, m.wire.before = real, None
    assert m.stop() is True and turning(m) == []


def test_same_diagonal_takes_over_and_another_direction_stops_first(make):
    m = make()
    old = m.jog(1, 0, "medium")
    diagonal = m.jog(1, 1, "medium")                       # right -> up and right
    zero = [n for n, x in enumerate(m.wire.sent) if x == (Dev.AZM, 0)]
    again = [n for n, x in enumerate(m.wire.sent) if x == (Dev.AZM, 6)]
    assert again[0] < zero[0] < again[1]
    n = len(m.wire.sent)
    new = m.jog(1, 1, "medium")
    assert len(m.wire.sent) == n and len({old, diagonal, new}) == 3
    hold(m, new, 0.9)
    assert turning(m) == ["AZM", "ALT"]
    m.keep_alive(diagonal)
    assert "holds the button" in ended(m)


def test_position_stays_fresh_while_everybody_asks(make):
    """70 ms per command, as on the mount: status and heartbeats must not slow the limit check down."""
    m = make()
    press = m.jog(1, 1, "slow")
    done = threading.Event()

    def ask():
        while not done.is_set():
            m.status()
            time.sleep(0.01)
    asking = [threading.Thread(target=ask) for _ in range(3)]
    for t in asking:
        t.start()
    ages, end = [], time.monotonic() + 3.0
    while time.monotonic() < end:
        m.keep_alive(press)
        ages.append(time.monotonic() - m._motion.checked)
        time.sleep(0.02)
    done.set()
    for t in asking:
        t.join()
    print(f"oldest position during the move: {max(ages):.2f} s, limit {driver.LIMIT_STALE_S} s")
    assert max(ages) < driver.LIMIT_STALE_S / 2
