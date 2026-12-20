import io

import pytest

from spikes import auxproto as aux, mount_probe
from spikes.auxproto import Cmd, Dev
from tests.fake_aux import FakeMount


@pytest.fixture
def mount(request):
    m = FakeMount(**getattr(request, "param", {}))
    yield m
    m.close()


def run(m, **kw):
    log = io.StringIO()
    res = mount_probe.probe("127.0.0.1", m.port, log, **kw)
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
    assert mount.deg(Dev.AZM) == pytest.approx(10.0, abs=0.2)
    assert mount.deg(Dev.ALT) == pytest.approx(20.0, abs=0.2)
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
    assert "stop on a new link sent" in res.aborted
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


def test_rate_out_of_range(mount):
    with pytest.raises(ValueError):
        run(mount, move=True, rate=0)


def test_main_unreachable(tmp_path, capsys):
    rc = mount_probe.main(["--host", "127.0.0.1", "--port", "1", "--captures", str(tmp_path)])
    assert rc == 2
    assert "cannot reach the mount" in capsys.readouterr().out
