"""Defaults per mount and camera: kept, checked, and used."""
import json

import pytest

from astro_rig.session.defaults import Defaults
from astro_rig.session.worker import SessionError
from fake_ports import FakeCamera, FakeMount, make_session, wait_until


def test_they_are_kept_per_mount_and_camera(tmp_path):
    file = tmp_path / "defaults.json"
    d = Defaults(file)
    assert d.view()["camera_points"] == "forward" and not d.view()["saved"]
    with pytest.raises(SessionError, match="Connect the mount"):
        d.save({"camera_points": "up"})
    d.found("M", "A")
    d.save({"camera_points": "up", "lowest_deg": 55})
    d.found(camera="B")
    assert not d.camera_up
    d.remember_focal(20.0)
    again = Defaults(file)                       # the ones used last count until something is connected
    assert again.key == "M + B" and again.values["focal_mm"] == 20.0
    again.found("M", "A")
    assert again.camera_up and again.values["lowest_deg"] == 55 and again.view()["ready"]


@pytest.mark.parametrize("wrong", [{"camera_points": "down"}, {"lowest_deg": 10}, {"lowest_deg": float("nan")},
                                   {"lowest_deg": True}, {"focal_mm": -1}, {"photos": 6}, {"photos": 5.0}, {"lowest_by_lens": {"20": 5}}, {"lowest_by_lens": 3}, {"stood": {"lean_deg": 1}}, {"stood": 5}, {"setup": 3}])
def test_wrong_values_are_refused_and_change_nothing(tmp_path, wrong):
    d = Defaults(tmp_path / "d.json")
    d.found("M", "A")
    with pytest.raises(SessionError):
        d.save(wrong)
    assert not d.view()["saved"] and not (tmp_path / "d.json").exists()


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"last": "x", "hardware": {"x": {"camera_points": "sideways"}}}', '{"last": 1, "hardware": 2}'])
def test_a_broken_file_is_reported_and_does_not_stop_the_program(tmp_path, text):
    (tmp_path / "d.json").write_text(text)
    d = Defaults(tmp_path / "d.json")
    assert "could not be read" in d.problem and not d.camera_up


def test_every_lens_keeps_its_own_lowest_photo(tmp_path):
    d = Defaults(tmp_path / "d.json")
    d.found("M", "A")
    d.remember_focal(20.0)
    d.save({"lowest_deg": 60})
    d.remember_focal(85.0)
    assert d.values["lowest_deg"] is None            # automatic for a lens that is new here
    d.save({"lowest_deg": 35})
    d.remember_focal(20.0)
    assert Defaults(tmp_path / "d.json").values["lowest_deg"] == 60
    d.remember_focal(85.0)
    assert d.values["lowest_deg"] == 35


def test_the_session_uses_them(tmp_path):
    s = make_session(tmp_path)
    try:
        assert s.snapshot()["defaults"]["hardware"].startswith("Simulated mount + ") and s.snapshot()["alignment"]["lowest_deg"] == 50
        with pytest.raises(SessionError, match="no saved camera setup"):
            s.save_defaults({"setup": "nothing"})
        s.alignment.state = "running"
        with pytest.raises(SessionError, match="STOP"):
            s.save_defaults({"lowest_deg": 40})
        s.alignment.state = "done"
        s.save_defaults({"lowest_deg": 40})
        assert s.alignment.state == "done" and s.snapshot()["alignment"]["lowest_deg"] == 40
        s.save_defaults({"camera_points": "up", "lowest_deg": None})
        assert s.alignment.state == "idle" and "another way" in s.alignment.message
        s.start_photos(None, 1)
        wait_until(lambda: s.sequence.state == "done")
        assert s.snapshot()["defaults"]["focal_mm"] == 24.0 and s.snapshot()["alignment"]["lowest_deg"] == 47
    finally:
        s.close()
    kept = json.loads((tmp_path / "defaults.json").read_text())
    assert kept["hardware"][kept["last"]]["camera_points"] == "up"


def test_the_default_camera_setup_is_applied_when_the_camera_is_connected(tmp_path):
    s = make_session(tmp_path)
    s.change_settings({"iso": "3200"}).result(1)
    s.save_setup("night", False)
    s.save_defaults({"setup": "night"})
    setups = s.parts.setups
    s.close()
    camera = FakeCamera()
    assert camera.now["iso"] != "3200"
    s = make_session(tmp_path, FakeMount(), camera, setups=setups)
    try:
        assert camera.now["iso"] == "3200" and s.snapshot()["camera"]["settings"]["iso"] == "3200"
    finally:
        s.close()


def test_five_photos_of_the_old_factory_become_four_once(tmp_path):
    file = tmp_path / "defaults.json"
    file.write_text(json.dumps({"last": "a + b", "hardware": {"a + b": {"photos": 5}, "c + d": {"photos": 7}}}), encoding="utf-8")
    d = Defaults(file)
    d.found("a", "b")
    assert d.photos == 4
    d.save({"photos": 5})
    again = Defaults(file)
    assert again.photos == 5 and again._all["c + d"]["photos"] == 7
