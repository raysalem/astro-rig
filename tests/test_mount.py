"""astro_rig.mount against localhost fakes. No test may open a real serial port."""
import io
import threading
import time
from contextlib import suppress
from types import SimpleNamespace

import pytest
import serial

from astro_rig.mount import Endpoint, Mount, MountError, MountStopped, connect, driver, find_mount
from astro_rig.mount import link as links
from astro_rig.mount import protocol as aux
from astro_rig.mount.protocol import Cmd, Dev
from tests.fake_aux import FakeMount
from tests.fake_goto import FakeGotoControl

NEVER = threading.Event()


@pytest.fixture(autouse=True)
def localhost_only(monkeypatch):
    real = serial.serial_for_url

    def guarded(url, *a, **kw):
        assert str(url).startswith("socket://127.0.0.1:"), f"a test tried to open {url}"
        return real(url, *a, **kw)
    monkeypatch.setattr(serial, "serial_for_url", guarded)


@pytest.fixture
def quick(monkeypatch):
    """Short waits for tests in which the hand control does not answer."""
    monkeypatch.setattr(links, "HC_REPLY_S", 0.2)
    monkeypatch.setattr(links, "ACK_S", 0.2)


@pytest.fixture
def rig():
    made = []

    def make(fake=None, options=None, **kw):
        hc = fake or FakeGotoControl(**kw)
        ep = (Endpoint(serial=f"socket://127.0.0.1:{hc.port}", hand_control=True)
              if isinstance(hc, FakeGotoControl) else Endpoint(host="127.0.0.1", port=hc.port))
        log = io.StringIO()
        m = Mount(ep, log=log, **(options or {}))
        made.append((m, hc))
        return m, hc, log
    yield make
    for m, hc in made:
        hc.deaf = hc.mute = hc.ignore_stop = False
        with suppress(MountError):
            m.close()
        hc.close()


def hold(m, secs):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        with suppress(MountError):
            m.keep_alive()
        time.sleep(0.05)


def wait_for(what, secs=3.0):
    end = time.monotonic() + secs
    while not what():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


def in_thread(fn, *args):
    """Run fn(*args); the box gets "error" and "at" when it ends."""
    box = {}

    def run():
        try:
            fn(*args)
        except Exception as e:
            box["error"] = e
        box["at"] = time.monotonic()
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, box


def motions(hc):
    return [p for p in hc.received if p.cmd in (Cmd.GOTO_FAST, Cmd.GOTO_SLOW)
            or (p.cmd in (Cmd.MOVE_POS, Cmd.MOVE_NEG) and p.data != b"\x00")]


# ---- reading, connecting ----

def test_status_reads_only(rig):
    m, hc, _ = rig(alt=359.5)
    s = m.status()
    assert (s.az_deg, s.alt_deg) == (pytest.approx(10, abs=1e-4), pytest.approx(-0.5, abs=1e-4))
    assert not s.moving and not s.stop_unconfirmed and s.link.endswith("hand control")
    assert s.firmware == {"AZM": "7.11", "ALT": "7.11", "HC": "5.31"}
    assert motions(hc) == []


def test_find_mount_looks_at_usb_ids_only(monkeypatch):
    ports = [SimpleNamespace(device="COM1", vid=None, pid=None), SimpleNamespace(device="COM98", vid=0x067B, pid=0x2303),
             SimpleNamespace(device="COM99", vid=0x067B, pid=0x23D3)]
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: ports)
    assert find_mount() == ["COM99"]
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: ports[:2])
    with pytest.raises(MountError, match="no hand control found"):
        connect()


def test_connect_finds_the_protocol(monkeypatch):
    hc = FakeGotoControl()
    port = SimpleNamespace(device=f"socket://127.0.0.1:{hc.port}", vid=0x067B, pid=0x23D3)
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [port])
    m = connect()
    assert "hand control" in m.status().link
    m.close()
    hc.close()


def test_silent_hand_control_at_connection(quick):
    hc = FakeGotoControl()
    hc.mute = True
    with pytest.raises(MountError, match="did not answer"):
        Mount(Endpoint(serial=f"socket://127.0.0.1:{hc.port}", hand_control=True))
    hc.close()


# ---- jog and watchdog ----

def test_jog_runs_while_held_then_the_watchdog_stops_it(rig):
    m, hc, _ = rig()
    m.jog("az", 1, "medium")
    hold(m, 1.0)
    assert hc.moving() and m.status().moving and m.status().az_deg > 10.2
    t0 = time.monotonic()
    wait_for(lambda: not hc.moving())
    assert 0.45 < time.monotonic() - t0 < 0.9
    wait_for(lambda: not m.status().moving)
    assert "holds the button" in m.status().note and not m.status().stop_unconfirmed
    at = hc.deg(Dev.AZM)
    m.keep_alive()                                         # too late: nothing starts again
    time.sleep(0.2)
    assert hc.deg(Dev.AZM) == at
    m.jog("alt", -1, "slow")                               # but a new press works
    assert m.stop() and not hc.moving()


def test_jog_hard_cap(rig, monkeypatch):
    monkeypatch.setattr(driver, "JOG_MAX_S", 0.5)
    m, hc, _ = rig()
    m.jog("az", -1, "medium")
    hold(m, 1.0)
    assert not hc.moving() and "without a pause" in m.status().note


def test_speeds_and_directions(rig):
    m, hc, _ = rig()
    for axis, d, speed in (("az", 1, "slow"), ("az", -1, "medium"), ("alt", 1, "fast")):
        m.jog(axis, d, speed)
    assert m.stop()
    assert [(p.dst, p.cmd, p.data[0]) for p in motions(hc)] == [
        (Dev.AZM, Cmd.MOVE_POS, 4), (Dev.AZM, Cmd.MOVE_NEG, 6), (Dev.ALT, Cmd.MOVE_POS, 8)]
    for bad in (("up", 1, "slow"), ("az", 2, "slow"), ("az", 1, "warp")):
        with pytest.raises(ValueError):
            m.jog(*bad)


@pytest.mark.parametrize("start,direction,word,sign", [(-3.0, -1, "floor", 1), (78.0, 1, "ceiling", 1),
                                                       (-3.0, 1, "floor", -1)])
def test_jog_stops_at_floor_and_ceiling(rig, start, direction, word, sign):
    """Also when the axis turns against the command (sign -1): the measured position decides."""
    m, hc, _ = rig(alt=start, direction={Dev.ALT: sign}, reply_delay=0.04)
    m.jog("alt", direction, "fast")
    hold(m, 2.0)
    assert not hc.moving() and word in m.status().note
    assert -5.1 < m.status().alt_deg < 80.1


def test_jog_outward_refused_at_the_limit_and_allowed_back(rig):
    m, hc, _ = rig(alt=85.0)
    with pytest.raises(MountError, match="ceiling"):
        m.jog("alt", 1, "slow")
    assert motions(hc) == []
    m.jog("alt", -1, "fast")
    hold(m, 0.6)
    assert hc.moving() and m.status().alt_deg < 84.5


def test_jog_stops_at_the_cable_limit(rig):
    m, hc, _ = rig(options={"az_travel": 180})
    for az in (100, 189):                                  # as if it had travelled there
        hc.place(az, 20)
        m.status()
    m.jog("az", 1, "fast")
    hold(m, 1.0)
    assert not hc.moving() and "cable" in m.status().note


# ---- stop from another thread ----

def test_stop_during_a_jog_from_another_thread(rig):
    m, hc, _ = rig()
    m.jog("az", 1, "fast")
    holder, _ = in_thread(hold, m, 1.0)
    time.sleep(0.2)
    got = []
    t, _ = in_thread(lambda: got.append(m.stop()))
    t.join(3)
    assert got == [True] and not hc.moving()
    holder.join()
    assert not hc.moving()


def test_stop_during_a_goto_from_another_thread(rig):
    m, hc, _ = rig(goto_deg_s=5.0)
    t, box = in_thread(m.goto, 90, 40, NEVER)
    wait_for(hc.moving)
    time.sleep(0.2)
    assert m.stop() is True and not hc.moving()
    t.join(3)
    assert isinstance(box["error"], MountStopped)
    n = len(motions(hc))
    time.sleep(0.2)
    assert len(motions(hc)) == n and not hc.moving()


def test_stop_waits_only_for_the_command_in_flight(rig):
    """Many threads keep asking; every answer takes 0.1 s; the stop still goes next."""
    m, hc, _ = rig(reply_delay=0.1)
    m.jog("az", 1, "medium")
    busy = threading.Event()

    def ask():
        while not busy.is_set():
            with suppress(MountError):
                m._read_position()
            m.keep_alive()
    asking = [in_thread(ask)[0] for _ in range(6)]
    time.sleep(0.3)
    t0 = time.monotonic()
    assert m.stop()
    busy.set()
    for t in asking:
        t.join()
    first = next(t for t, p in hc.log if t > t0 and p.cmd == Cmd.MOVE_POS and p.data == b"\x00")
    assert first - t0 < 0.25


def test_stop_beats_a_motion_command_that_is_still_queued(rig):
    """The stop arrives while the jog is reading the position: the move is never sent."""
    m, hc, _ = rig(reply_delay=0.15)
    t, box = in_thread(m.jog, "az", 1, "fast")
    time.sleep(0.05)
    assert m.stop()
    t.join(3)
    assert isinstance(box["error"], MountStopped) and motions(hc) == []


# ---- GoTo ----

def test_goto_fast_then_slow(rig):
    m, hc, _ = rig()
    m.goto(50, 45, NEVER)
    s = m.status()
    assert (s.az_deg, s.alt_deg, s.moving) == (pytest.approx(50, abs=0.05), pytest.approx(45, abs=0.05), False)
    assert [p.cmd for p in motions(hc)] == [Cmd.GOTO_FAST] * 2 + [Cmd.GOTO_SLOW] * 2


@pytest.mark.parametrize("alt", [-5.1, 80.1, float("nan")])
def test_goto_refuses_outside_floor_and_ceiling(rig, alt):
    m, hc, _ = rig()
    with pytest.raises((MountError, ValueError)):
        m.goto(10, alt, NEVER)
    assert motions(hc) == []


def test_goto_stops_when_the_altitude_leaves_the_limits(rig):
    """The mount does not go where it was told."""
    m, hc, _ = rig(alt=0.0, goto_deg_s=5.0)
    t, box = in_thread(m.goto, 10, 30, NEVER)
    wait_for(lambda: hc.speed[Dev.ALT] > 0)
    with hc.lock:
        hc.target.clear()
        hc.speed[Dev.ALT] = -20.0
    t.join(4)
    assert "floor" in str(box["error"]) and not hc.moving() and hc.deg(Dev.ALT) > -15


def test_goto_takes_the_way_the_cables_allow(rig):
    m, hc, _ = rig(az=0.0, goto_deg_s=200.0)
    m.goto(170, 20, NEVER)
    m.goto(260, 20, NEVER)
    assert m._travel == pytest.approx(260, abs=0.1)
    m.goto(300, 20, NEVER)                                 # 40 more would be 300: go back the long way
    assert m._travel == pytest.approx(-60, abs=0.1) and m.status().az_deg == pytest.approx(300, abs=0.05)


def test_goto_cancel(rig):
    m, hc, _ = rig(goto_deg_s=5.0)
    cancel = threading.Event()
    t, box = in_thread(m.goto, 90, 40, cancel)
    wait_for(hc.moving)
    cancel.set()
    t.join(3)
    assert isinstance(box["error"], MountStopped) and "cancelled" in str(box["error"])
    assert not hc.moving() and not m.stop_unconfirmed


def test_goto_time_limit(rig, monkeypatch):
    monkeypatch.setattr(driver, "GOTO_BASE_S", 0.3)
    monkeypatch.setattr(driver, "GOTO_MIN_DEG_S", 1000)
    m, hc, _ = rig(goto_deg_s=1.0)
    with pytest.raises(MountError, match="too long"):
        m.goto(90, 40, NEVER)
    assert not hc.moving()


def test_goto_blocked_mount(rig, monkeypatch):
    monkeypatch.setattr(driver, "SHORT_S", 0.3)
    m, _, _ = rig(stuck_at=3.0)
    with pytest.raises(MountError, match="degrees from the target"):
        m.goto(90, 20, NEVER)


# ---- no answers, lost links ----

def test_silent_hand_control_during_a_goto(rig, quick):
    """It still obeys but no longer answers: stopped at once, not confirmed, locked until it is."""
    said = []
    m, hc, _ = rig(goto_deg_s=5.0, options={"on_stop_unconfirmed": lambda: said.append(m.status().stop_unconfirmed)})
    t, box = in_thread(m.goto, 90, 40, NEVER)
    wait_for(hc.moving)
    hc.mute = True
    t.join(8)
    assert "switch the mount off" in str(box["error"]) and not hc.moving()
    assert said == [True]
    n = len(motions(hc))
    for motion in (lambda: m.jog("az", 1, "slow"), lambda: m.goto(20, 20, NEVER), m.keep_alive):
        with pytest.raises(MountError, match="switch the mount off"):
            motion()
    assert m.stop() is False and m.status().stop_unconfirmed       # still silent
    assert len(motions(hc)) == n
    hc.mute = False
    assert m.stop() is True and not m.status().stop_unconfirmed
    m.goto(20, 20, NEVER)


def test_callback_comes_long_before_the_retries_end(rig, quick):
    at = []
    m, hc, _ = rig(options={"on_stop_unconfirmed": lambda: at.append(time.monotonic())})
    hc.deaf = True                                         # hears nothing: the motors really go on
    t0 = time.monotonic()
    t, box = in_thread(m.stop)
    wait_for(lambda: at)
    s0 = time.monotonic()
    assert m.status().stop_unconfirmed and time.monotonic() - s0 < 0.05    # status does not wait either
    t.join(8)
    assert at[0] - t0 < 0.8 and box["at"] - at[0] > 0.8 and len(at) == 1


def test_silence_during_a_jog_stops_both_axes_without_waiting_for_the_echo(rig, quick, monkeypatch):
    monkeypatch.setattr(links, "HC_REPLY_S", 1.0)
    m, hc, _ = rig()
    m.jog("alt", 1, "fast")
    hc.mute = True
    t0 = time.monotonic()
    wait_for(lambda: not hc.moving())
    assert time.monotonic() - t0 < 0.6                     # poll + answer limit, not the 1 s echo wait


def test_first_missing_answer_sends_the_other_stops_at_once(rig, monkeypatch):
    """The link is clean when the silence starts, so the stop itself finds out."""
    monkeypatch.setattr(links, "ACK_S", 0.2)
    monkeypatch.setattr(links, "HC_REPLY_S", 1.0)
    monkeypatch.setattr(links, "NEW_LINK_TRIES", 0)
    monkeypatch.setattr(links, "STOP_ROUNDS", 1)
    m, hc, _ = rig()
    hc.mute = True
    t0 = time.monotonic()
    assert m.stop() is False
    alt = next(t for t, p in hc.log if t > t0 and p.dst == Dev.ALT and p.cmd == Cmd.MOVE_POS)
    assert alt - t0 < 0.5


def test_acknowledged_but_still_moving_is_not_confirmed(rig, monkeypatch):
    monkeypatch.setattr(links, "STILL_LIMIT_S", 0.3)
    m, hc, _ = rig(ignore_stop=True)
    m.jog("az", 1, "medium")
    assert m.stop() is False and m.stop_unconfirmed
    hc.ignore_stop = False
    assert m.stop() is True and not hc.moving()


def test_motor_board_that_never_answers_is_not_confirmed(rig):
    m, hc, _ = rig()
    hc.dead_motors = True
    assert m.stop() is False and m.stop_unconfirmed


def test_link_loss_during_a_jog_stops_on_a_new_link(rig):
    m, hc, log = rig(die_on_first_move=True)
    with pytest.raises(MountError):
        m.jog("az", 1, "fast")
    assert not hc.moving() and not m.stop_unconfirmed
    assert log.getvalue().count("connected") == 2
    m.goto(20, 20, NEVER)                                  # the new link is good


def test_mount_gone_during_a_goto(rig, quick):
    """Link lost and no way back: locked, and close() says so."""
    m, hc, _ = rig(goto_deg_s=5.0)
    t, box = in_thread(m.goto, 90, 40, NEVER)
    wait_for(hc.moving)
    hc.close()
    t.join(15)
    assert "switch the mount off" in str(box["error"]) and m.stop_unconfirmed


def test_raw_aux_link(rig):
    m, hc, _ = rig(fake=FakeMount(ack_data=b"\x01"))
    m.jog("az", 1, "fast")
    hold(m, 0.4)
    assert m.status().az_deg > 10.3
    assert m.stop() and not hc.moving()


def test_close_stops_and_refuses_everything_after(rig):
    m, hc, _ = rig()
    m.jog("az", 1, "fast")
    m.close()
    assert not hc.moving()
    for call in (m.status, lambda: m.jog("az", 1, "slow")):
        with pytest.raises(MountError, match="closed"):
            call()


# ---- the hand control link: what may count as an acknowledgement ----

class Scripted:
    """A port whose first bytes are `owed`; answers echoes, loses motor commands."""
    name = "scripted"

    def __init__(self, owed=b"", motor=b""):
        self.q, self.motor, self.sent = owed, motor, []

    def open(self, timeout):
        return self

    def write(self, raw):
        self.sent.append(raw)
        self.q += raw[1:] + b"#" if raw[:1] == b"K" else self.motor

    def read(self, timeout):
        out, self.q = self.q[:1], self.q[1:]
        return out

    def close(self):
        pass


def test_new_link_does_not_trust_a_late_reply():
    link = links.HandControlLink(Scripted(owed=b"#"), io.StringIO())
    assert link.request(aux.move(Dev.AZM, 0), timeout=0.05) is None


def test_links_share_the_echo_letters():
    ports = [Scripted(), Scripted()]
    for port in ports:
        assert links.HandControlLink(port, io.StringIO()).ready()
    assert ports[0].sent[0] != ports[1].sent[0]


def test_stray_bytes_force_an_echo_before_the_next_command():
    port = Scripted()
    link = links.HandControlLink(port, io.StringIO())
    assert link.ready()
    port.q = b"#"                                          # nobody asked
    assert link.request(aux.move(Dev.AZM, 0), timeout=0.05) is None
    assert [raw[:1] for raw in port.sent] == [b"K", b"K", b"P"]


def test_late_terminator_is_not_the_next_ack():
    link = links.HandControlLink(Scripted(motor=b"\x00#"), io.StringIO())
    assert [link.request(p) for p in aux.stop_all()] == [None] * 4


def test_one_echo_wait_per_stop_round(monkeypatch):
    monkeypatch.setattr(links, "HC_REPLY_S", 0.2)
    monkeypatch.setattr(links, "ACK_S", 0.05)

    class Silent(Scripted):
        def write(self, raw):
            self.sent.append(raw)

        def read(self, timeout):
            time.sleep(timeout)
            return b""
    at = []
    t0 = time.monotonic()
    link = links.HandControlLink(Silent(), io.StringIO())
    assert links.send_stop_all(link, lambda: at.append(time.monotonic())) is False
    assert at[0] - t0 < 0.3 and len(at) == 1
    assert time.monotonic() - t0 < 0.9                     # three rounds, one echo wait each
