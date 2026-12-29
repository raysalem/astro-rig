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
from astro_rig.pointing import choose_points
from astro_rig.sim.mount import SimMount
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
        m._top_deg_s = max(5.0, 1.5 * getattr(hc, "goto_deg_s", 0))     # the fake's GoTos are quicker than real ones
        made.append((m, hc))
        return m, hc, log
    yield make
    for m, hc in made:
        hc.deaf = hc.mute = hc.ignore_stop = False
        with suppress(MountError):
            m.close()
        hc.close()


def hold(m, press, secs):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        with suppress(MountError):
            m.keep_alive(press)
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
    with pytest.raises(MountError, match="motors do not"):                 # it still echoes
        Mount(Endpoint(serial=f"socket://127.0.0.1:{hc.port}", hand_control=True))
    hc.close()


# ---- jog and watchdog ----

def test_jog_runs_while_held_then_the_watchdog_stops_it(rig):
    m, hc, _ = rig()
    press = m.jog(1, 0, "medium")
    hold(m, press, 1.0)
    assert hc.moving() and m.status().moving and m.status().az_deg > 10.2
    t0 = time.monotonic()
    wait_for(lambda: not hc.moving())
    assert 0.45 < time.monotonic() - t0 < 1.2      # 0.7 on an idle machine
    wait_for(lambda: not m.status().moving)
    assert "holds the button" in m.status().note and not m.status().stop_unconfirmed
    at = hc.deg(Dev.AZM)
    m.keep_alive(press)                                    # too late: nothing starts again
    time.sleep(0.2)
    assert hc.deg(Dev.AZM) == at
    m.jog(0, -1, "slow")                               # but a new press works
    assert m.stop() and not hc.moving()


def test_jog_hard_cap(rig, monkeypatch):
    monkeypatch.setattr(driver, "JOG_MAX_S", 0.5)
    m, hc, _ = rig()
    press = m.jog(-1, 0, "medium")
    hold(m, press, 1.0)
    assert not hc.moving() and "without a pause" in m.status().note


def test_speeds_and_directions(rig):
    m, hc, _ = rig()
    for az, alt, speed in ((1, 0, "slow"), (-1, 0, "medium"), (0, 1, "fast"), (-1, -1, "slow")):
        m.jog(az, alt, speed)
    assert m.stop()
    assert [(p.dst, p.cmd, p.data[0]) for p in motions(hc)] == [
        (Dev.AZM, Cmd.MOVE_POS, 4), (Dev.AZM, Cmd.MOVE_NEG, 6), (Dev.ALT, Cmd.MOVE_POS, 8),
        (Dev.AZM, Cmd.MOVE_NEG, 4), (Dev.ALT, Cmd.MOVE_NEG, 4)]
    for bad in ((0, 0, "slow"), (2, 0, "slow"), (0, -2, "slow"), (1, 0, "warp"), ("az", 1, "slow")):
        with pytest.raises(ValueError):
            m.jog(*bad)


@pytest.mark.parametrize("start,direction,word,sign", [(-3.0, -1, "floor", 1), (78.0, 1, "ceiling", 1),
                                                       (-3.0, 1, "floor", -1)])
def test_jog_stops_at_floor_and_ceiling(rig, start, direction, word, sign):
    """Also when the axis turns against the command (sign -1): the measured position decides."""
    m, hc, _ = rig(alt=start, direction={Dev.ALT: sign}, reply_delay=0.04)
    press = m.jog(0, direction, "fast")
    hold(m, press, 2.0)
    assert not hc.moving() and word in m.status().note
    assert -5.1 < m.status().alt_deg < 80.1


def test_jog_outward_refused_at_the_limit_and_allowed_back(rig):
    m, hc, _ = rig(alt=85.0)
    with pytest.raises(MountError, match="ceiling"):
        m.jog(0, 1, "slow")
    assert motions(hc) == []
    press = m.jog(0, -1, "fast")
    hold(m, press, 0.6)
    assert hc.moving() and m.status().alt_deg < 84.5


def test_jog_stops_at_the_cable_limit(rig):
    m, hc, _ = rig(options={"az_travel": 180})
    m._travel = 179.0                                      # as if it had travelled that far
    press = m.jog(1, 0, "fast")
    hold(m, press, 1.0)
    assert not hc.moving() and "cable" in m.status().note


# ---- stop from another thread ----

def test_stop_during_a_jog_from_another_thread(rig):
    m, hc, _ = rig()
    press = m.jog(1, 0, "fast")
    holder, _ = in_thread(hold, m, press, 1.0)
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
    press = m.jog(1, 0, "medium")
    busy = threading.Event()

    def ask():
        while not busy.is_set():
            try:
                m._read_position()
            except MountError:
                time.sleep(0.005)                          # refused: do not spin and starve the stop
    asking = [in_thread(ask)[0] for _ in range(6)] + [in_thread(hold, m, press, 1.5)[0]]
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
    t, box = in_thread(m.jog, 1, 0, "fast")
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
    m._top_deg_s = 20.0                    # faster than a real one, which would count as a jump
    t, box = in_thread(m.goto, 10, -4, NEVER)
    wait_for(lambda: hc.speed[Dev.ALT] < 0)
    with hc.lock:
        hc.target[Dev.ALT] = aux.deg_to_steps(-60)
        hc.speed[Dev.ALT] = -10.0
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
    for motion in (lambda: m.jog(1, 0, "slow"), lambda: m.goto(20, 20, NEVER), m.keep_alive):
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
    m.jog(0, 1, "fast")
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
    m.jog(1, 0, "medium")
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
        m.jog(1, 0, "fast")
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
    press = m.jog(1, 0, "fast")
    hold(m, press, 0.4)
    assert m.status().az_deg > 10.3
    assert m.stop() and not hc.moving()


def test_close_stops_and_refuses_everything_after(rig):
    m, hc, _ = rig()
    m.jog(1, 0, "fast")
    m.close()
    assert not hc.moving()
    for call in (m.status, lambda: m.jog(1, 0, "slow")):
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


# ---- second safety review: demos of the reviewer ----

def test_stop_during_the_internal_stop_of_a_direction_change(rig):
    for wait in (0.05, 0.15, 0.3):
        m, hc, _ = rig(reply_delay=0.04)
        m.jog(1, 0, "medium")
        t, box = in_thread(m.jog, 0, 1, "fast")
        time.sleep(wait)
        assert m.stop()
        t.join(5)
        assert isinstance(box["error"], MountStopped) and not hc.moving()
        assert [p for p in motions(hc) if p.dst == Dev.ALT] == []


def test_stop_between_the_internal_stop_and_the_new_move(rig, monkeypatch):
    """The whole stop fits into the gap before the jog goes on."""
    m, hc, _ = rig()
    m.jog(1, 0, "medium")
    real = m._begin

    def late(asked):
        assert m.stop()
        return real(asked)
    monkeypatch.setattr(m, "_begin", late)
    with pytest.raises(MountStopped):
        m.jog(0, 1, "fast")
    assert not hc.moving() and [p for p in motions(hc) if p.dst == Dev.ALT] == []


def test_stuck_serial_write_is_reported_while_the_stop_waits(rig, monkeypatch):
    monkeypatch.setattr(driver, "STOP_WARN_S", 0.5)
    at = []
    m, hc, _ = rig(options={"on_stop_unconfirmed": lambda: at.append(time.monotonic())})
    gate, real = threading.Event(), links.SerialPort.write

    def stuck(self, raw):
        gate.wait(10)
        real(self, raw)
    m.jog(1, 0, "medium")
    monkeypatch.setattr(links.SerialPort, "write", stuck)
    time.sleep(0.2)
    t0 = time.monotonic()
    t, _ = in_thread(m.stop)
    wait_for(lambda: at)
    assert at[0] - t0 < 0.8 and m.status().stop_unconfirmed and t.is_alive()
    t1 = time.monotonic()
    with pytest.raises(MountError, match="switch the mount off"):
        m.jog(0, 1, "slow")
    assert time.monotonic() - t1 < 0.1                     # refused at once, not queued behind the hang
    gate.set()                                             # the stop is still there and gets through
    t.join(5)
    assert not hc.moving() and not m.stop_unconfirmed


def test_goto_with_a_stuck_line_is_reported(rig, monkeypatch):
    monkeypatch.setattr(driver, "STOP_WARN_S", 0.3)
    monkeypatch.setattr(driver, "GOTO_STALE_S", 0.6)
    m, hc, _ = rig(goto_deg_s=5.0)
    gate, real = threading.Event(), links.SerialPort.write
    t, box = in_thread(m.goto, 90, 40, NEVER)
    wait_for(hc.moving)
    monkeypatch.setattr(links.SerialPort, "write", lambda self, raw: (gate.wait(10), real(self, raw)))
    wait_for(lambda: m.stop_unconfirmed)
    gate.set()
    t.join(5)
    assert type(box["error"]) is MountError and "could not be checked" in str(box["error"]) and not hc.moving()


def test_goto_ended_by_a_watchdog_is_a_fault_not_a_stop(rig, monkeypatch):
    m, hc, _ = rig(goto_deg_s=5.0)
    t, box = in_thread(m.goto, 90, 40, NEVER)
    wait_for(hc.moving)
    monkeypatch.setattr(driver, "GOTO_STALE_S", -1.0)      # the watchdog finds the position too old at once
    t.join(5)
    assert type(box["error"]) is MountError and "could not be checked" in str(box["error"])
    assert not hc.moving() and "could not be checked" in m.status().note


def test_jog_ended_by_the_watchdog_while_starting_is_a_fault(rig, monkeypatch):
    monkeypatch.setattr(driver, "KEEP_ALIVE_S", 0.05)
    m, hc, _ = rig(reply_delay=0.2)
    with pytest.raises(MountError, match="holds the button") as e:
        m.jog(1, 0, "medium")
    assert e.type is MountError and not hc.moving()


def test_serial_write_waits_a_bounded_time(monkeypatch):
    monkeypatch.setattr(links, "WRITE_S", 0.1)
    port = object.__new__(links.SerialPort)
    port.ser = SimpleNamespace(write=lambda raw: None, out_waiting=8)
    with pytest.raises(OSError, match="does not send"):
        port.write(b"x")


def test_failing_log_does_not_prevent_a_stop(rig):
    class Full:
        def write(self, text):
            raise OSError(28, "No space left on device")
    m, hc, _ = rig(die_on_first_move=True)
    m._log = m._link.log = Full()
    with pytest.raises(MountError):                        # link loss, so the new-link path logs too
        m.jog(1, 0, "medium")
    assert not hc.moving() and not m.stop_unconfirmed
    m.jog(1, 0, "medium")
    wait_for(lambda: not hc.moving())                      # the watchdog, without a heartbeat


def test_watchdog_survives_an_error_in_its_own_stop(rig, monkeypatch):
    m, hc, _ = rig()
    real, failed = m._stop, []

    def stop(why, *a, **kw):
        if len(failed) < 2:
            failed.append(why)
            raise RuntimeError("boom")
        return real(why, *a, **kw)
    monkeypatch.setattr(m, "_stop", stop)
    m.jog(1, 0, "medium")
    wait_for(lambda: not hc.moving())
    assert len(failed) == 2 and all(t.is_alive() for t in m._watchers)


@pytest.mark.parametrize("dead", [0, 1, 2])
def test_dead_watchdog_makes_motion_impossible(rig, dead):
    m, hc, _ = rig()
    m._watchers[dead] = threading.Thread()                 # never started = not alive
    for motion in (lambda: m.jog(1, 0, "slow"), lambda: m.goto(20, 20, NEVER)):
        with pytest.raises(MountError, match="safety watch"):
            motion()
    assert motions(hc) == []


@pytest.mark.parametrize("dead", ["_watch_time", "_watch_limits"])
def test_either_watchdog_alone_stops_an_abandoned_jog(rig, monkeypatch, dead):
    m, hc, _ = rig()
    m._wake.set()                                          # end both, then start one again
    for t in m._watchers:
        t.join()
    m._wake.clear()
    alive = threading.Thread(target=m._run_watch, daemon=True, args=(
        (m._watch_limits, 0.1) if dead == "_watch_time" else (m._watch_time, 0.05)))
    alive.start()
    m._watchers = [alive]
    m.jog(1, 0, "medium")
    wait_for(lambda: not hc.moving(), 2.0)


class LongWay(FakeGotoControl):
    """The `wrong` axis turns away from its target."""
    wrong = Dev.AZM

    def _advance(self):
        for ax in self.target:
            if ax == self.wrong:
                self.speed[ax] = -20.0
        FakeMount._advance(self)
        for ax, target in list(self.target.items()):
            if ax != self.wrong:
                self.pos[ax], self.speed[ax] = target, 0.0
                del self.target[ax]


@pytest.mark.parametrize("axis,name", [(Dev.AZM, "azimuth"), (Dev.ALT, "altitude")])
def test_goto_the_wrong_way_is_stopped_early(rig, axis, name):
    fake = LongWay(az=0.0, alt=30.0)
    fake.wrong = axis
    m, hc, _ = rig(fake=fake)
    with pytest.raises(MountError, match=f"{name} went the wrong way"):
        m.goto(20, 50, NEVER)
    assert not hc.moving()
    m.status()
    assert abs(m._travel if axis == Dev.AZM else m._alt() - 30) < 25     # 20 deg/s here, 4 on the mount


def test_only_the_press_that_owns_the_jog_extends_it(rig):
    m, hc, _ = rig()
    old = m.jog(1, 0, "medium")
    assert m.stop()
    new = m.jog(1, 0, "medium")
    assert new != old
    for late in (old, None):
        end = time.monotonic() + 0.9
        while time.monotonic() < end:
            m.keep_alive(late)
            time.sleep(0.05)
        assert not hc.moving()
        wait_for(lambda: m.status().activity == "idle")
        m.jog(1, 0, "medium")


def test_the_same_jog_again_takes_it_over(rig):
    m, hc, _ = rig()
    old = m.jog(1, 0, "medium")
    n = len(motions(hc))
    new = m.jog(1, 0, "medium")
    assert len(motions(hc)) == n                           # nothing was sent, nothing stopped
    hold(m, new, 0.9)
    assert hc.moving()
    hold(m, old, 0.9)
    assert not hc.moving()


def test_two_equal_jogs_at_the_same_moment(rig):
    m, hc, _ = rig(reply_delay=0.04)
    got = [in_thread(m.jog, 1, 0, "medium") for _ in range(2)]
    for t, _ in got:
        t.join(3)
    lost = [box["error"] for _, box in got if "error" in box]
    assert len(lost) == 1 and "arrow move" in str(lost[0])
    assert hc.moving() and m.status().activity == "jog" and len(motions(hc)) == 1


def test_power_cycle_while_idle_refuses_motion(rig):
    m, hc, _ = rig(goto_deg_s=5.0)
    m.status()
    hc.place(0, 0)
    assert "switched off" in m.status().note
    for motion in (lambda: m.jog(1, 0, "slow"), lambda: m.goto(20, 20, NEVER)):
        with pytest.raises(MountError, match="cables are not wound"):
            motion()
    assert motions(hc) == [] and m.stop() is True          # stopping still works
    assert "switched off" in m.status().note


def test_position_jump_found_by_the_jog_itself(rig):
    m, hc, _ = rig(goto_deg_s=5.0)
    hc.place(100, 20)
    with pytest.raises(MountError, match="jumped"):
        m.jog(1, 0, "slow")
    assert motions(hc) == []


def test_power_cycle_after_missing_answers(rig, quick):
    m, hc, _ = rig(az=4.0, alt=3.0, goto_deg_s=5.0)
    hc.mute = True
    with pytest.raises(MountError):
        m.status()
    hc.mute = False
    hc.place(0.5, 0.5)
    time.sleep(1.0)
    assert "jumped" in m.status().note


def test_arrow_keys_of_the_hand_control_are_not_a_jump(rig):
    m, hc, _ = rig(goto_deg_s=5.0)
    m.status()
    with hc.lock:
        hc._advance()
        hc.speed[Dev.AZM] = 4.0
    for _ in range(4):
        time.sleep(0.3)
        assert m.status().note == ""
    with hc.lock:
        hc.speed[Dev.AZM] = 0.0
    m.jog(1, 0, "slow")


# ---- arrows are frozen during a GoTo (owner's rule) ----

FROZEN = r"A GoTo is running\. Press STOP first\."


def test_arrows_are_frozen_in_every_goto_phase(rig):
    m, hc, _ = rig(reply_delay=0.02, goto_deg_s=30.0)
    seen, refused = set(), 0
    t, box = in_thread(m.goto, 200, 45, NEVER)             # 170 and more: two fast legs, then slow
    wait_for(lambda: m.status().activity == "goto")
    while t.is_alive() and m.status().activity == "goto":
        seen.add((bool(motions(hc)), motions(hc)[-1].cmd if motions(hc) else None))
        try:
            m.jog(0, 1, "fast")
        except MountError as e:
            assert str(e) == driver.GOTO_RUNNING and not isinstance(e, MountStopped)
            refused += 1
        else:
            raise AssertionError("jog accepted during a GoTo")
        time.sleep(0.01)
    t.join(3)
    assert "error" not in box and refused > 50
    assert seen == {(False, None), (True, Cmd.GOTO_FAST), (True, Cmd.GOTO_SLOW)}
    s = m.status()
    assert (s.az_deg, s.alt_deg, s.activity) == (pytest.approx(200, abs=0.05), pytest.approx(45, abs=0.05), "idle")
    assert not [p for p in hc.received if p.cmd in (Cmd.MOVE_POS, Cmd.MOVE_NEG)]     # no stop, no move
    m.jog(0, 1, "slow")                                # works again after arrival
    assert m.status().activity == "jog"


@pytest.mark.parametrize("end", ["stop", "cancel"])
def test_arrows_after_a_goto_was_ended(rig, end):
    m, hc, _ = rig(reply_delay=0.04, goto_deg_s=5.0)
    cancel = threading.Event()
    t, box = in_thread(m.goto, 90, 40, cancel)
    wait_for(hc.moving)
    ending = in_thread(m.stop)[0] if end == "stop" else cancel.set()
    wait_for(lambda: m.status().activity == "stopping")
    with pytest.raises(MountError, match=FROZEN):          # its stop is still being confirmed
        m.jog(0, 1, "slow")
    if ending:
        ending.join(5)                                     # stop() is back: no waiting for the goto thread
    else:
        t.join(5)
    assert not hc.moving()
    m.jog(0, 1, "slow")
    assert m.status().activity == "jog"
    t.join(5)
    assert isinstance(box["error"], MountStopped) and hc.moving() and m.status().note == ""


def test_goto_is_refused_while_an_arrow_is_held(rig):
    m, hc, _ = rig()
    press = m.jog(1, 0, "medium")
    with pytest.raises(MountError, match="arrow move is running"):
        m.goto(50, 45, NEVER)
    hold(m, press, 0.8)
    assert hc.moving() and len(motions(hc)) == 1


def test_jog_and_goto_at_the_same_moment(rig):
    m, hc, _ = rig(goto_deg_s=30.0)
    for n in range(6):
        gate, before = threading.Barrier(2), len(motions(hc))

        def go(fn, *args):
            gate.wait()
            fn(*args)
        jog = in_thread(go, m.jog, 1, 0, "slow")
        goto = in_thread(go, m.goto, 12 + n, 21, NEVER)
        for t, _ in (jog, goto):
            t.join(5)
        lost = [box["error"] for _, box in (jog, goto) if "error" in box]
        assert len(lost) == 1 and str(lost[0]) in (driver.GOTO_RUNNING, driver.JOG_RUNNING)
        kinds = {p.cmd in (Cmd.MOVE_POS, Cmd.MOVE_NEG) for p in motions(hc)[before:]}
        assert len(kinds) == 1                             # only the winner sent anything
        assert m.stop()


def test_jog_right_after_stop_while_others_waited_for_the_same_stop(rig):
    """Threads that joined a stop must not make the next press look like it comes during a stop."""
    m, hc, _ = rig()
    for _ in range(5):
        m.jog(1, 0, "medium")
        waiting = [in_thread(m._stop, "watchdog", m._motion.gen)[0] for _ in range(8)]
        assert m.stop()
        m.jog(-1, 0, "slow")
        for t in waiting:
            t.join(5)
        assert hc.moving() and m.stop()


# ---- the way a GoTo turns can be told beforehand from status() (the Sun check depends on it) ----

def goto_watched(m, az, alt, end):
    """GoTo; the cable travel must run from where it is to `end` and never leave that range."""
    before = m.status().cable_travel_deg
    seen, (t, box) = [], in_thread(m.goto, az, alt, NEVER)
    while t.is_alive():
        seen.append(m.status().cable_travel_deg)
        time.sleep(0.02)
    assert "error" not in box
    low, high = sorted((before, end))
    assert low - 0.5 <= min(seen) and max(seen) <= high + 0.5
    s = m.status()
    assert s.cable_travel_deg == pytest.approx(end, abs=0.1)
    assert (s.az_deg - az + 180) % 360 - 180 == pytest.approx(0, abs=0.05)


@pytest.fixture(params=["hand control", "SimMount"])
def turning(request, rig):
    m = SimMount(goto_deg_s=100.0) if request.param == "SimMount" else rig(az=0.0, goto_deg_s=100.0)[0]
    yield m
    m.close()


def test_goto_turns_the_way_ports_promises(turning):
    assert turning.status().cable_travel_deg == 0
    # short, across north, exactly 180 (negative first, here past -180), short, past the limit so round, back
    for az, end in ((100, 100), (340, -20), (160, -200), (260, -100), (60, 60), (240, 240), (300, -60), (0, 0)):
        goto_watched(turning, az, 20, end)


def test_goto_turns_the_way_the_alignment_planner_expects(turning):
    goto_watched(turning, 170, 20, 170)
    goto_watched(turning, 250, 20, 250)                    # near the cable limit: the count matters now
    s = turning.status()
    plan = choose_points(0, -30, -5, 80, current_az_deg=s.az_deg, current_alt_deg=s.alt_deg,
                         current_travel_deg=s.cable_travel_deg)
    for point in plan:
        goto_watched(turning, point.mount_az, point.mount_alt, point.travel_deg)


@pytest.mark.parametrize("make", ["hand control", "SimMount"])
def test_needs_reconnect_stays_until_a_new_mount(rig, make):
    if make == "SimMount":
        m = SimMount(az_deg=50, alt_deg=20)
        port = m.port

        def power_cycle():
            for axis in port.axes.values():
                axis.deg = 0.0
    else:
        m, hc, _ = rig(goto_deg_s=5.0)

        def power_cycle():
            hc.place(0, 0)
    assert m.status().needs_reconnect is False
    power_cycle()
    assert m.status().needs_reconnect is True
    assert m.stop() is True
    assert m.status().needs_reconnect is True
    m._note = "a later note"
    assert m.status().needs_reconnect is True
    with pytest.raises(MountError, match="connect again"):
        m.jog(1, 0, "slow")
    assert m.stop() is True and m.status().needs_reconnect is True
    m.close()
    if make == "SimMount":
        new = SimMount()
        assert new.status().needs_reconnect is False
        new.close()
    else:
        new = Mount(m._endpoint)
        assert new.status().needs_reconnect is False
        new.close()
