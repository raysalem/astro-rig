"""The target queue on fakes: order, time, stop, skip and what survives a restart."""
import threading
import time

import pytest
from fake_ports import make_session, solved, wait_until

from astro_rig.session.queue import TargetQueue, folder_name
from astro_rig.session.worker import SessionError


class Objects:
    """Every name but "Low" can be reached."""

    def listing(self, text, fitted):
        return [{"name": n, "why": ""} for n in ("M1", "M42", "Vega", "Low") if text in n]

    def aim(self, name, fitted, now, seen):
        if name == "Low":
            raise SessionError("Too low now: 5° up.")
        return {"M1": 50.0, "M42": 60.0, "Vega": 70.0}[name], 40.0

    def off_centre(self, name, seen):
        return 0.02


class Model:
    error_deg, notes = 0.1, ()


@pytest.fixture
def make(tmp_path):
    made = []

    def build(align=True, **kw):
        s = make_session(tmp_path, solve=lambda *a, **k: solved(), fit_model=lambda pts: Model(), objects=Objects(), **kw)
        made.append(s)
        shoot = s.fc.shoot
        s.fc.shoot = lambda: (time.sleep(0.01), shoot())[1]
        if align:
            s.start_alignment()
            wait_until(lambda: s.alignment.state == "done" and not s.reasons()["align"])
        return s
    yield build
    for s in made:
        s.fc.shutter_open.set()
        s.close()


def rows(s):
    return [(t["name"], t["state"]) for t in s.snapshot()["queue"]["targets"]]


def gotos(s):
    return [x[1] for x in s.fm.log if x[0] == "goto"][5:]       # after the five of the alignment


def ended(s):
    wait_until(lambda: not s.queue.running, 10)


def test_targets_are_shot_in_order_each_for_its_time(make, tmp_path):
    s = make()
    s.add_target("M42", 0.01, "30")
    s.add_target("M1", 0.005, None)
    began = time.monotonic()
    s.start_queue()
    ended(s)
    assert time.monotonic() - began >= 0.9                       # 0.6 s and 0.3 s
    assert rows(s) == [("M42", "done"), ("M1", "done")] and gotos(s) == [60.0, 50.0]
    first, second = s.snapshot()["queue"]["targets"]
    assert first["taken"] > second["taken"] > 1
    assert len(list((tmp_path / "photos").glob("*/M42/*.JPG"))) == first["taken"]
    assert len(list((tmp_path / "photos").glob("*/M1/*.JPG"))) == second["taken"]
    assert {"shutter": "30"} in s.fc.log and s.fc.now["shutter"] == "2"          # put back
    assert s.queue.message == "2 done"


def test_a_target_out_of_reach_is_passed_over_with_its_reason(make):
    s = make()
    for name in ("Low", "M1"):
        s.add_target(name, 0.002, None)
    s.start_queue()
    ended(s)
    low, m1 = s.snapshot()["queue"]["targets"]
    assert (low["state"], low["reason"], m1["state"]) == ("failed", "Too low now: 5° up.", "done")
    assert s.queue.state == "done"


def test_stop_ends_the_queue_and_start_goes_on_from_there(make):
    s = make()
    s.add_target("M1", 5, None)
    s.add_target("Vega", 0.002, None)
    s.start_queue()
    wait_until(lambda: s.sequence.taken >= 3)
    s.stop("STOP was pressed.")
    ended(s)
    assert s.queue.state == "cancelled" and rows(s) == [("M1", "waiting"), ("Vega", "waiting")]
    assert s.queue.targets[0].taken >= 3 and s.queue.targets[0].spent_s > 0
    s.queue.targets[0].spent_s = 299.9
    before = s.queue.targets[0].taken
    wait_until(lambda: not s.reasons()["queue"])
    s.start_queue()
    ended(s)
    assert rows(s) == [("M1", "done"), ("Vega", "done")] and s.queue.targets[0].taken > before


def test_stop_on_the_way_does_not_start_the_photos(make):
    s = make()
    s.fm.goto_waits = True
    s.add_target("M1", 1, None)
    s.start_queue()
    wait_until(lambda: gotos(s))
    s.stop()
    ended(s)
    assert s.queue.state == "cancelled" and s.sequence.state == "idle" and rows(s) == [("M1", "waiting")]


@pytest.mark.parametrize("how", ["skip", "stop photos"])
def test_skip_goes_on_with_the_next_target(make, how):
    s = make()
    s.add_target("M1", 5, None)
    s.add_target("Vega", 0.002, None)
    s.start_queue()
    wait_until(lambda: s.sequence.taken >= 1)
    s.queue.skip() if how == "skip" else s.cancel_photos()
    ended(s)
    assert rows(s) == [("M1", "skipped"), ("Vega", "done")]


def test_nothing_else_may_use_the_rig_meanwhile(make):
    s = make()
    s.add_target("M1", 5, None)
    s.start_queue()
    wait_until(lambda: s.sequence.taken >= 1)
    assert all(s.reasons().values())
    for act in (s.start_queue, s.start_alignment, lambda: s.start_photos(None, 1), lambda: s.start_centring("M1"),
                lambda: s.hold(object(), 1, 1, 0, "slow"), lambda: s.queue.remove(1), lambda: s.queue.move(1, 1)):
        with pytest.raises(SessionError):
            act()
    s.add_target("Vega", 0.002, None)                             # but the list may grow
    assert rows(s)[-1] == ("Vega", "waiting")


def test_without_a_page_photos_go_on_but_the_mount_waits(make):
    s = make()
    s.add_target("M1", 0.01, None)
    s.add_target("Vega", 0.002, None)
    s.start_queue()
    wait_until(lambda: s.sequence.taken >= 1)
    s.set_page_open(False)
    s.stop(photos=False)                                          # what the server does when the page closes
    wait_until(lambda: rows(s)[0] == ("M1", "done"))
    time.sleep(0.3)
    assert gotos(s) == [50.0] and s.snapshot()["queue"]["waits_for_page"]
    s.set_page_open(True)
    ended(s)
    assert gotos(s) == [50.0, 70.0] and rows(s)[1] == ("Vega", "done")


def test_a_page_loaded_again_on_the_way_does_not_lose_the_target(make):
    s = make()
    s.fm.goto_waits = True
    s.add_target("M1", 0.002, None)
    s.start_queue()
    wait_until(lambda: gotos(s))
    s.set_page_open(False)
    s.stop(photos=False)
    wait_until(lambda: not s.centring.running)
    s.fm.goto_waits = False
    s.set_page_open(True)
    ended(s)
    assert rows(s) == [("M1", "done")] and gotos(s) == [50.0, 50.0]


def test_losing_the_alignment_ends_the_queue_and_keeps_the_targets(make):
    s = make()
    s.add_target("M1", 0.01, None)
    s.add_target("Vega", 1, None)
    s.start_queue()
    wait_until(lambda: s.sequence.taken >= 1)
    s.alignment.forget("new zero")
    ended(s)
    assert (s.queue.state, s.queue.message) == ("failed", "The alignment was lost. Align again.")
    assert rows(s) == [("M1", "done"), ("Vega", "waiting")]


def test_editing_and_refusals(make):
    s = make(align=False)
    assert s.reasons()["queue"] == "Align first."
    for name in ("M1", "M42", "Vega"):
        s.add_target(name, 10, None)
    s.queue.move(3, -1)
    s.queue.move(1, -1)                                           # already first
    s.queue.remove(1)
    assert [n for n, _ in rows(s)] == ["Vega", "M42"]
    for bad in (0, -1, 601, float("nan")):
        with pytest.raises(SessionError):
            s.add_target("M1", bad, None)
    with pytest.raises(SessionError):
        s.add_target("Nibiru", 10, None)
    with pytest.raises(SessionError):
        s.queue.remove(99)
    with pytest.raises(SessionError):
        s.queue.skip()


def test_an_exposure_the_camera_lacks_is_said_before_the_start(make):
    s = make()
    s.add_target("M1", 1, "1/7")
    with pytest.raises(SessionError, match="1/7"):
        s.start_queue()


def test_what_is_left_survives_a_restart_and_a_broken_file_does_not_hurt(make, tmp_path):
    s = make()
    s.add_target("M1", 0.002, None)
    s.start_queue()
    ended(s)
    s.add_target("Vega", 180, "2")
    again = TargetQueue(s.centring, s.sequence, lambda start: None, threading.Event(), tmp_path / "queue.json")
    assert [(t.name, t.minutes, t.shutter, t.state) for t in again.targets] == [("Vega", 180.0, "2", "waiting")]
    (tmp_path / "queue.json").write_text("{", encoding="utf-8")
    assert TargetQueue(s.centring, s.sequence, lambda start: None, threading.Event(), tmp_path / "queue.json").targets == []


def test_again_and_clear(make):
    s = make()
    s.add_target("M1", 0.002, None)
    s.start_queue()
    ended(s)
    assert s.reasons()["queue"] == "Add a target first."
    s.queue.again(1)
    assert rows(s) == [("M1", "waiting")] and s.queue.targets[0].taken == 0
    s.queue.clear_ended()
    assert len(rows(s)) == 1


def test_folder_names_are_safe():
    assert folder_name("NGC 869/884") == "NGC_869_884" and folder_name("../..") == "target"
