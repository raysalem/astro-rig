import io

import pytest

from spikes import auxproto as aux, mount_probe
from spikes.auxproto import Cmd, Dev
from tests.fake_aux import FakeHandControl, FakeMount


@pytest.fixture
def mount(request):
    m = FakeMount(**getattr(request, "param", {}))
    yield m
    m.close()


BOTH = (Dev.AZM, Dev.ALT)


def run(m, serial=False, **kw):
    """Probe the fake mount over TCP, or through pyserial's socket:// URL (the serial code path)."""
    log = io.StringIO()
    kw.setdefault("axes", BOTH)
    if serial:
        ep = mount_probe.Endpoint(serial=f"socket://127.0.0.1:{m.port}")
    else:
        ep = mount_probe.Endpoint(host="127.0.0.1", port=m.port)
    res = mount_probe.probe(ep, log, **kw)
    return res, log.getvalue()


def moves(m):
    return [p for p in m.received if p.cmd in (Cmd.MOVE_POS, Cmd.MOVE_NEG) and p.data != b"\x00"]


def test_read_only_sends_no_motion(mount):
    res, log = run(mount)
    assert res.aborted is None
    assert res.versions["AZM"] == "7.11.5000" and res.versions["WIFI"] == "1.02.3"
    assert "MB" not in res.versions                       # no reply -> left out
    assert res.model == "0x1687"
    assert res.position_deg["AZM"] == pytest.approx(10.0, abs=1e-4)
    assert res.position_deg["ALT"] == pytest.approx(20.0, abs=1e-4)
    assert moves(mount) == []
    assert res.echoes > 0 and res.other_packets > 0 and res.skipped_bytes > 0
    assert "TX 3B 03 20 10 01 CC" in log                  # byte log


def test_move_nudges_each_axis_and_returns(mount):
    res, _ = run(mount, move=True, rate=7, secs=0.4)
    assert res.aborted is None
    assert [(n.axis, n.rate) for n in res.nudges] == [("AZM", 7), ("AZM", -7), ("ALT", 7), ("ALT", -7)]
    for n in res.nudges:
        assert abs(n.moved_deg) == pytest.approx(0.4, abs=0.25)
        assert n.stopped
    assert res.nudges[0].moved_deg > 0 and res.nudges[1].moved_deg < 0
    # forward and reverse nudges differ by timing jitter, so check the bookkeeping, not a round trip
    for ax, start in ((Dev.AZM, 10.0), (Dev.ALT, 20.0)):
        net = sum(n.moved_deg for n in res.nudges if n.axis == ax.name)
        assert mount.deg(ax) == pytest.approx(start + net, abs=0.01)
        assert abs(net) < 0.4
    assert not mount.moving()
    last = mount.received[-4:]                             # final stop to both axes
    assert {p.dst for p in last} == {Dev.AZM, Dev.ALT}


def test_secs_are_capped(mount, monkeypatch):
    monkeypatch.setattr(mount_probe, "MAX_SECS", 0.3)
    res, _ = run(mount, move=True, rate=7, secs=60)
    assert all(n.secs < 1.0 for n in res.nudges)


@pytest.mark.parametrize("mount", [{"direction": {Dev.ALT: -1}}], indirect=True)
def test_alt_drop_aborts_and_stops(mount):
    res, _ = run(mount, move=True, rate=9, secs=3, alt_drop=0.5)
    assert res.aborted and "altitude fell" in res.aborted
    assert [n.axis for n in res.nudges] == ["AZM", "AZM"]  # ALT nudge never completed
    assert not mount.moving()
    assert mount.deg(Dev.ALT) > 20.0 - 1.0                  # stopped soon after the limit


@pytest.mark.parametrize("mount", [{"die_on_first_move": True}], indirect=True)
def test_link_loss_stops_on_new_link(mount):
    res, log = run(mount, move=True, rate=7, secs=0.4)
    assert "stop on a new link confirmed" in res.aborted
    assert not mount.moving()
    assert log.count("connected 127.0.0.1") >= 2


def test_ctrl_c_stops(mount, monkeypatch):
    real_sleep = mount_probe.time.sleep

    def sleep(s):
        if mount.moving():
            raise KeyboardInterrupt
        real_sleep(s)

    monkeypatch.setattr(mount_probe.time, "sleep", sleep)
    res, _ = run(mount, move=True, rate=7, secs=1)
    assert res.aborted == "KeyboardInterrupt"
    assert not mount.moving()


@pytest.mark.parametrize("mount", [{"short_pos_while_moving": True}], indirect=True)
def test_malformed_reply_mid_move_aborts_and_stops(mount):
    res, _ = run(mount, move=True, rate=7, secs=0.6)
    assert res.aborted and res.aborted.startswith("unexpected reply")
    assert not mount.moving()


def test_ctrl_c_during_stop_still_stops_both_axes(mount, monkeypatch):
    real_request = mount_probe.Link.request
    fired = []

    def request(self, p, timeout=1.0):
        if p.cmd == Cmd.SET_POS_GUIDERATE and not fired:
            fired.append(p)
            raise KeyboardInterrupt
        return real_request(self, p, timeout)

    monkeypatch.setattr(mount_probe.Link, "request", request)
    res, _ = run(mount, move=True, rate=7, secs=0.3)
    assert fired
    assert res.aborted is None                    # interrupt during a stop is retried, not raised
    assert not mount.moving()
    stops = [p for p in mount.received if p.cmd == Cmd.MOVE_POS and p.data == b"\x00"]
    assert {p.dst for p in stops} == {Dev.AZM, Dev.ALT}


@pytest.mark.parametrize("mount", [{"ack_data": b"\x01"}], indirect=True)
def test_acks_with_data_byte_are_accepted(mount):
    """The real SE over USB acks commands with one data byte 01 (2026-12-20)."""
    res, _ = run(mount, move=True, rate=7, secs=0.3)
    assert res.aborted is None and len(res.nudges) == 4


@pytest.mark.parametrize("mount", [{"echo": False, "ack_data": b"\x01"}], indirect=True)
def test_serial_path_like_the_hand_control_usb_port(mount):
    """Serial transport (pyserial) against a bus without echoes, acking with 01, as measured over USB."""
    res, log = run(mount, serial=True, move=True, rate=7, secs=0.3)
    assert res.aborted is None and len(res.nudges) == 4
    assert res.echoes == 0
    assert "connected socket://127.0.0.1" in log
    assert not mount.moving()


@pytest.mark.parametrize("mount", [{"die_on_first_move": True}], indirect=True)
def test_serial_link_loss_closes_then_stops_on_new_link(mount):
    res, log = run(mount, serial=True, move=True, rate=7, secs=0.4)
    assert "stop on a new link confirmed" in res.aborted
    assert not mount.moving()


@pytest.mark.parametrize("mount", [{"ignore_stop": True}], indirect=True)
def test_axis_still_moving_after_stop_aborts(mount):
    res, _ = run(mount, move=True, rate=7, secs=0.3)
    assert res.aborted and "still moving after stop" in res.aborted
    assert res.nudges == []                       # the first nudge never reported success
    last_stops = [p for p in mount.received[-4:] if p.cmd in (Cmd.MOVE_POS, Cmd.SET_POS_GUIDERATE)]
    assert {p.dst for p in last_stops} == {Dev.AZM, Dev.ALT}   # final stop to both axes after the abort


def test_cli_rejects_bad_axes_before_logging(tmp_path):
    with pytest.raises(SystemExit):
        mount_probe.main(["--axes", "FOCUS", "--captures", str(tmp_path / "cap")])
    assert not (tmp_path / "cap").exists()


def test_default_moves_azimuth_only(mount):
    log = io.StringIO()
    res = mount_probe.probe(mount_probe.Endpoint(host="127.0.0.1", port=mount.port), log,
                            move=True, rate=7, secs=0.3)
    assert [n.axis for n in res.nudges] == ["AZM", "AZM"]
    assert all(p.dst == Dev.AZM for p in moves(mount))


def test_bad_axes_rejected(mount):
    with pytest.raises(ValueError):
        run(mount, move=True, axes=(Dev.FOCUS,))


def test_rate_out_of_range(mount):
    with pytest.raises(ValueError):
        run(mount, move=True, rate=0)


def test_main_unreachable(tmp_path, capsys):
    rc = mount_probe.main(["--host", "127.0.0.1", "--port", "1", "--captures", str(tmp_path)])
    assert rc == 2
    assert "cannot reach the mount" in capsys.readouterr().out


# ---- through the hand control's NexStar protocol (--mode hc) ----

@pytest.fixture
def hc(request):
    m = FakeHandControl(**getattr(request, "param", {}))
    yield m
    m.close()


def run_hc(m, **kw):
    log = io.StringIO()
    kw.setdefault("axes", BOTH)
    ep = mount_probe.Endpoint(serial=f"socket://127.0.0.1:{m.port}", hand_control=True)
    return mount_probe.probe(ep, log, **kw), log.getvalue()


def test_hc_read_only(hc):
    res, log = run_hc(hc)
    assert res.aborted is None and moves(hc) == []
    assert res.versions == {"HC": "5.31", "AZM": "7.11", "ALT": "7.11"}
    assert res.position_deg["AZM"] == pytest.approx(10.0, abs=1e-4)
    assert "TX 50 01 10 01 00 00 00 03" in log             # position query, as sent to the real mount


def test_hc_position_containing_the_terminator_byte(hc):
    hc.pos[Dev.AZM] = 0x232323                             # "###" is data here, not the end
    res, _ = run_hc(hc)
    assert res.aborted is None
    assert res.position_deg["AZM"] == pytest.approx(aux.steps_to_deg(0x232323))


def test_hc_nudges_and_stops(hc):
    res, _ = run_hc(hc, move=True, rate=7, secs=0.3)
    assert res.aborted is None and len(res.nudges) == 4
    assert res.nudges[0].moved_deg > 0 > res.nudges[1].moved_deg
    assert not hc.moving()
    assert {p.dst for p in hc.received[-4:]} == {Dev.AZM, Dev.ALT}


def move_to_stop_s(m):
    """Seconds from the first real move to the first "move at rate 0" on that axis."""
    t0, first = next((t, p) for t, p in m.log if p.cmd in (Cmd.MOVE_POS, Cmd.MOVE_NEG) and p.data != b"\x00")
    return next(t for t, p in m.log if t > t0 and p.dst == first.dst and p.cmd == Cmd.MOVE_POS and p.data == b"\x00") - t0


@pytest.mark.parametrize("hc", [{"mute_after_move": True}], indirect=True)
def test_hc_silent_after_move_stops_fast_and_says_unconfirmed(hc, monkeypatch, capsys):
    monkeypatch.setattr(mount_probe, "HC_REPLY_S", 0.2)
    monkeypatch.setattr(mount_probe, "STOP_ROUNDS", 1)
    res, _ = run_hc(hc, move=True, rate=7, secs=5, axes=(Dev.AZM,))
    assert not hc.moving() and move_to_stop_s(hc) < 1.5
    assert "NOT CONFIRMED: switch the mount off" in res.aborted and res.nudges == []
    assert "switch it off now" in capsys.readouterr().out


@pytest.mark.parametrize("hc", [{"mute_after_move": True}], indirect=True)
def test_hc_warns_within_one_echo_wait(hc, monkeypatch):
    """The warning comes after one unanswered echo, not after one per packet."""
    monkeypatch.setattr(mount_probe, "HC_REPLY_S", 0.5)
    said = []
    monkeypatch.setattr("builtins.print", lambda *a, **k: said.append(mount_probe.time.monotonic()))
    link = mount_probe.HandControlLink(mount_probe.Endpoint(serial=f"socket://127.0.0.1:{hc.port}"), io.StringIO())
    link.request(aux.move(Dev.AZM, 7), timeout=0.1)
    t0 = mount_probe.time.monotonic()
    assert mount_probe.send_stop_all(link) is False
    link.close()
    assert said and said[0] - t0 < 1.0 and not hc.moving()


def test_hc_new_link_does_not_trust_a_late_reply(hc):
    """A '#' owed to the previous connection must not acknowledge a stop that got lost."""
    class Port:
        name, q = "scripted", b"#"

        def write(self, raw):
            self.q += (raw[1:] + b"#") if raw[:1] == b"K" else b""     # motor commands get lost

        def read(self, timeout):
            out, self.q = self.q[:1], self.q[1:]
            return out

        def close(self):
            pass

    class Ep:
        def open(self, timeout):
            return Port()
    link = mount_probe.HandControlLink(Ep(), io.StringIO())
    assert link.request(aux.move(Dev.AZM, 0), timeout=0.1) is None


@pytest.mark.parametrize("hc", [{"direction": {Dev.ALT: -1}}], indirect=True)
def test_hc_slow_replies_stop_within_the_ack_limit(hc):
    link = mount_probe.HandControlLink(mount_probe.Endpoint(serial=f"socket://127.0.0.1:{hc.port}"), io.StringIO())
    real = hc._apply

    def slow_from_the_move_on(p):
        if p.cmd == Cmd.MOVE_POS and p.data != b"\x00":
            hc.reply_delay = 1.3
        elif p.cmd == Cmd.MOVE_POS:                        # the stop: answers are quick again
            hc.reply_delay = 0.0
        return real(p)
    hc._apply = slow_from_the_move_on
    with pytest.raises(mount_probe.ProbeAbort, match="no answer to the ALT move"):
        mount_probe.nudge(link, Dev.ALT, 9, 5, 3.0)
    link.close()
    assert not hc.moving()
    assert hc.deg(Dev.ALT) > 20 - 4.0 * 1.6               # 4 deg/s for the ack limit plus one reply in progress


@pytest.mark.parametrize("hc", [{"dead_motors": True}], indirect=True)
def test_hc_motor_that_never_answers_is_not_a_confirmed_stop(hc):
    ep = mount_probe.Endpoint(serial=f"socket://127.0.0.1:{hc.port}", hand_control=True)
    link = mount_probe.open_link(ep, io.StringIO())
    assert mount_probe.send_stop_all(link) is False
    link.close()
    assert mount_probe.emergency_stop(ep, io.StringIO(), tries=1) is False


def test_hc_late_terminator_is_not_the_next_ack():
    """The motor-did-not-answer form arriving in two pieces: 00, then '#' 2 ms later."""
    class Port:
        name, q = "scripted", b""

        def write(self, raw):
            self.q = (raw[1:] + b"#") if raw[:1] == b"K" else b"\x00#"

        def read(self, timeout):
            out, self.q = self.q[:1], self.q[1:]
            return out

        def close(self):
            pass

    class Ep:
        def open(self, timeout):
            return Port()
    link = mount_probe.HandControlLink(Ep(), io.StringIO())
    assert [link.request(p) for p in aux.stop_all()] == [None] * 4


def test_ctrl_c_twice_on_the_same_stop_packet_still_stops(hc, monkeypatch):
    real, hits = mount_probe.HandControlLink.request, []

    def request(self, p, timeout=1.0):
        if p.cmd == Cmd.MOVE_POS and p.data == b"\x00" and len(hits) < 2:
            hits.append(1)
            raise KeyboardInterrupt
        return real(self, p, timeout)
    link = mount_probe.HandControlLink(mount_probe.Endpoint(serial=f"socket://127.0.0.1:{hc.port}"), io.StringIO())
    link.request(aux.move(Dev.AZM, 7))
    monkeypatch.setattr(mount_probe.HandControlLink, "request", request)
    assert mount_probe.send_stops(link, aux.stop(Dev.AZM)) is True
    link.close()
    assert len(hits) == 2 and not hc.moving()


def test_real_ctrl_c_is_held_back_while_stopping():
    import signal
    with mount_probe.deferred_interrupt() as pressed:
        signal.raise_signal(signal.SIGINT)
    assert pressed
    with pytest.raises(KeyboardInterrupt):
        signal.raise_signal(signal.SIGINT)


@pytest.mark.parametrize("hc", [{"die_on_first_move": True}], indirect=True)
def test_hc_link_loss_stops_on_new_link(hc):
    res, _ = run_hc(hc, move=True, rate=7, secs=0.3)
    assert "stop on a new link confirmed" in res.aborted
    assert not hc.moving()


@pytest.mark.parametrize("hc", [{"reply_delay": 0.15}], indirect=True)
def test_hc_ctrl_c_while_waiting_for_the_move_reply(hc, monkeypatch):
    """The late move reply must not be taken for the stop's, and both axes must stop."""
    real, fired = mount_probe.HandControlLink._collect, []

    def collect(self, n, timeout):
        if hc.moving() and not fired:
            fired.append(1)
            raise KeyboardInterrupt
        return real(self, n, timeout)
    monkeypatch.setattr(mount_probe.HandControlLink, "_collect", collect)
    real_write = mount_probe.SerialPort.write

    def write(self, raw):
        real_write(self, raw)
        mount_probe.time.sleep(0.05)                       # let the fake start moving first
    monkeypatch.setattr(mount_probe.SerialPort, "write", write)
    res, log = run_hc(hc, move=True, rate=7, secs=0.5)
    assert fired and res.aborted == "KeyboardInterrupt"
    assert not hc.moving()
    assert "in step again" in log and "NOT CONFIRMED" not in log


def test_detect_mode(hc, mount, monkeypatch):
    monkeypatch.setattr(mount_probe, "HC_REPLY_S", 0.3)
    found = mount_probe.detect_mode(f"socket://127.0.0.1:{hc.port}", io.StringIO())
    assert found.hand_control and found.baud == 9600
    raw = mount_probe.detect_mode(f"socket://127.0.0.1:{mount.port}", io.StringIO())
    assert not raw.hand_control and raw.baud == 115200
    assert moves(hc) == [] and moves(mount) == []
