"""The target queue on fakes: order, time, stop, skip and what survives a restart."""
import threading
import time

import pytest
from fake_ports import make_session, solved, wait_until

from astro_rig.mount import MountStopped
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

    def named(self, text):
        return next((n for n in ("M1", "M42", "Vega", "Low") if n.lower() == text.lower()), None)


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


def test_a_pasted_list_is_added_whole_or_not_at_all(make):
    s = make(align=False)
    assert s.add_targets("M1 5, vega 1 h\nM42", 10, "30") == 3
    assert [(t.name, t.minutes, t.shutter) for t in s.queue.targets] == [("M1", 5, "30"), ("Vega", 60, "30"), ("M42", 10, "30")]
    for text, minutes, why in (("M1, Moon", 5, "Not found: Moon"), ("M1 5, M42 601", 5, "M42: the time"), ("M1", 0, "M1: the time"),
                               ("M1," * 48, 5, "at most 50")):
        with pytest.raises(SessionError, match=why):
            s.add_targets(text, minutes, None)
        assert len(s.queue.targets) == 3


def test_own_objects_stay_as_they_are_while_the_queue_runs(make):
    s = make()
    s.parts.objects.set_own = lambda text: 1
    assert s.set_own_objects("a, 1, 2") == 1
    s.add_target("M1", 5, None)
    s.start_queue()
    with pytest.raises(SessionError, match="queue is running"):
        s.set_own_objects("a, 1, 2")
    s.stop()
    ended(s)


def test_own_objects_stay_as_they_are_during_a_goto(make):
    s = make()
    s.parts.objects.set_own = lambda text: 1
    s.fm.goto_waits = True
    s.start_centring("M1")
    with pytest.raises(SessionError, match="GoTo running"):
        s.set_own_objects("a, 1, 2")
    s.stop()
    wait_until(lambda: not s.centring.running)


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


def test_skip_goes_on_with_the_next_target(make):
    s = make()
    s.add_target("M1", 5, None)
    s.add_target("Vega", 0.002, None)
    s.start_queue()
    wait_until(lambda: s.sequence.taken >= 1)
    s.skip_target()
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
        s.skip_target()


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
    again = TargetQueue(s.centring, s.following, s.sequence, lambda start, moves: True, lambda *a: None,
                        threading.Event(), lambda: 0, tmp_path / "queue.json")
    assert [(t.name, t.minutes, t.shutter, t.state) for t in again.targets] == [("Vega", 180.0, "2", "waiting")]
    (tmp_path / "queue.json").write_text("{", encoding="utf-8")
    assert TargetQueue(s.centring, s.following, s.sequence, lambda start, moves: True, lambda *a: None,
                       threading.Event(), lambda: 0, tmp_path / "queue.json").targets == []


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
    assert folder_name("NGC 869/884") == "NGC_869_884" and folder_name("../..") == "target" and folder_name("Con") == "Con_"


def before_begin(s, act, nth):
    """Run act() in the gap just before the queue's nth begin: where a skip or a closing page could get lost."""
    begin, calls = s.queue._begin, []

    def late(start, moves):
        calls.append(moves)
        if len(calls) == nth:
            act()
        return begin(start, moves)
    s.queue._begin = late


def test_a_skip_between_the_move_and_the_photos_counts(make):
    s = make()
    s.add_target("M1", 5, None)
    s.add_target("Vega", 0.002, None)
    before_begin(s, s.skip_target, 2)
    s.start_queue()
    ended(s)
    assert rows(s) == [("M1", "skipped"), ("Vega", "done")] and s.queue.targets[0].taken == 0


def test_a_page_that_closes_just_before_the_move_holds_it_back(make):
    s = make()
    s.add_target("M1", 0.002, None)
    before_begin(s, lambda: (s.set_page_open(False), s.stop(photos=False)), 1)
    s.start_queue()
    time.sleep(0.4)
    assert gotos(s) == [] and s.queue.running
    s.set_page_open(True)
    ended(s)
    assert rows(s) == [("M1", "done")] and gotos(s) == [50.0]


def test_a_camera_failure_ends_the_queue_and_keeps_every_target(make, tmp_path):
    s = make()
    s.add_target("M1", 5, None)
    s.add_target("Vega", 5, None)
    s.start_queue()
    wait_until(lambda: s.sequence.taken >= 2)
    s.fc.shoot_error = "The camera does not answer."
    ended(s)
    assert s.queue.state == "failed" and "does not answer" in s.queue.message
    assert rows(s) == [("M1", "waiting"), ("Vega", "waiting")] and gotos(s) == [50.0]
    assert s.queue.targets[0].taken >= 2 and "Vega" in (tmp_path / "queue.json").read_text(encoding="utf-8")


def test_a_camera_failure_while_centring_keeps_every_target_too(make):
    s = make()
    for name in ("M1", "Vega", "M42"):
        s.add_target(name, 5, None)
    s.fc.shoot_error = "The photo did not arrive."
    s.start_queue()
    ended(s)
    assert (s.queue.state, s.queue.message) == ("failed", "The photo did not arrive.")
    assert [state for _, state in rows(s)] == ["waiting"] * 3 and gotos(s) == [50.0]


@pytest.mark.parametrize("what", ["camera setting", "goto", "turned by hand", "solver", "no focal length"])
def test_any_other_failure_keeps_every_target(make, what):
    s = make()
    for name in ("M1", "Vega", "M42"):
        s.add_target(name, 5, None)
    if what == "camera setting":
        s.fc.refuse = "size"
    elif what == "goto":
        s.fm.goto_error = "The motor did not answer."
    elif what == "no focal length":
        s.centring._solve = lambda *a, **k: solved(False, "The focal length of the lens is unknown.", "no_focal")
    elif what == "solver":
        s.centring._solve = lambda *a, **k: solved(False, "The disk is full.", "error")
    else:
        s.parts.objects.off_centre = lambda name, seen: 40.0
    s.start_queue()
    ended(s)
    assert s.queue.state == "failed" and s.queue.message
    assert [state for _, state in rows(s)] == ["waiting"] * 3 and len(gotos(s)) <= 1


def test_the_sun_in_the_way_only_costs_its_own_target(make):
    s = make()
    s.add_target("M1", 5, None)
    s.add_target("Vega", 0.002, None)
    s.parts.__dict__["sun_check"] = lambda now, az, alt, fitted: "Too near the Sun." if az == 50.0 else ""
    s.start_queue()
    ended(s)
    assert rows(s) == [("M1", "failed"), ("Vega", "done")]


def test_a_photo_that_cannot_be_solved_only_costs_its_own_target(make):
    s = make()
    s.add_target("M1", 5, None)
    s.add_target("Vega", 0.002, None)
    answers = iter([solved(False, "Clouds.")])
    s.centring._solve = lambda *a, **k: next(answers, solved())
    s.start_queue()
    ended(s)
    assert rows(s) == [("M1", "failed"), ("Vega", "done")]


def test_a_slow_disk_does_not_hold_up_the_status(make):
    s = make(align=False)
    with s.queue._writing:
        adding = threading.Thread(target=s.add_target, args=("M1", 1, None))
        adding.start()
        wait_until(lambda: s.queue.targets)
        began = time.monotonic()
        s.snapshot()
        s.stop().result(3)
        assert time.monotonic() - began < 1 and adding.is_alive()
    adding.join(3)
    assert not adding.is_alive()


def test_a_move_the_mount_ends_itself_is_not_tried_for_ever(make):
    s = make()
    s.add_target("M1", 1, None)

    def stopped(az, alt, cancel):
        s.fm.log.append(("goto", az, alt))
        raise MountStopped("stopped")
    s.fm.goto = stopped
    s.start_queue()
    ended(s)
    assert s.queue.state == "failed" and gotos(s) == [50.0] and rows(s) == [("M1", "waiting")]


def test_stop_photos_stops_the_queue_and_moves_nothing(make):
    s = make()
    s.add_target("M1", 5, None)
    s.add_target("Vega", 5, None)
    s.start_queue()
    wait_until(lambda: s.sequence.taken >= 1)
    s.cancel_photos()
    ended(s)
    assert s.queue.state == "cancelled" and gotos(s) == [50.0]


def test_ids_are_not_used_twice(make):
    s = make(align=False)
    s.add_target("M1", 1, None)
    s.queue.remove(1)
    s.add_target("Vega", 1, None)
    assert s.queue.targets[0].id == 2
