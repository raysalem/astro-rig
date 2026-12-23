"""The photo stack beside the sequence, on fakes: it never delays or fails the photos."""
import threading
import time

import pytest
from fake_ports import FakeCamera, FakeStack, jpeg, make_session, solved, wait_until

from astro_rig.session.storage import PhotoStore
from astro_rig.session.worker import SessionError


@pytest.fixture
def make(tmp_path):
    made = []

    def build(*stacks, **kw):
        kw.setdefault("solve", lambda jpeg, shot, cancel: solved())
        kw.setdefault("label", lambda point: jpeg((70, 50)))
        waiting = list(stacks)

        def new_stack(solve):
            stack = waiting.pop(0)
            stack.solve = solve
            return stack
        s = make_session(tmp_path, new_stack=new_stack, **kw)
        made.append((s, stacks))
        return s
    yield build
    for s, stacks in made:
        s.fc.shutter_open.set()
        for stack in stacks:
            stack.gate.set()
        s.close()


def view(s):
    return s.snapshot()["stack"]


def run(s, count):
    s.start_photos(None, count)
    wait_until(lambda: s.sequence.state == "done")
    wait_until(lambda: view(s)["state"] == "done")


def test_the_stack_shows_counts_and_saves_beside_the_photos(make, tmp_path):
    stack = FakeStack(bad={2})
    s = make(stack)
    run(s, 3)
    v = view(s)
    assert (v["done"], v["used"], v["left_out"], v["message"]) == (3, 2, 1, "")
    assert s.photos.get(v["photo"]) == jpeg((90, 60)) and s.photos.get(v["labelled"]) == jpeg((70, 50))
    photos = s.sequence.listing()["photos"]
    assert [(p["state"], p["reason"]) for p in photos] == [("used", ""), ("left_out", "Clouds."), ("used", "")]
    assert s.photos.get(photos[1]["labelled"]) == jpeg((70, 50))
    assert [p.name for p in tmp_path.rglob("*stack*")] == v["files"] == ["DSC001-stack-1.jpg"]


def test_one_photo_is_no_stack_but_gets_names(make):
    s = make(FakeStack())
    s.start_photos(None, 1)
    wait_until(lambda: s.sequence.state == "done")
    assert view(s)["state"] == "idle"
    assert s.photos.get(s.sequence.listing()["photos"][0]["labelled"]) == jpeg((70, 50))


def test_a_photo_is_solved_only_when_needed_and_only_once(make):
    solves = []
    s = make(FakeStack(), solve=lambda picture, shot, cancel: solves.append(1) or solved())
    run(s, 4)
    assert len(solves) == 1                       # the engine's
    photos = s.sequence.listing()["photos"]
    s.photos.get(photos[0]["labelled"])
    assert len(solves) == 1
    for _ in range(2):
        s.photos.get(photos[2]["labelled"])
    assert len(solves) == 2


def test_a_slow_stack_delays_neither_photos_nor_stop(make):
    stack = FakeStack()
    stack.gate.clear()
    s = make(stack)
    s.start_photos(None, 5)
    wait_until(lambda: s.sequence.state == "done")
    assert stack.working.is_set() and view(s)["done"] == 0
    began = time.monotonic()
    assert s.stop().result(1) is True
    s.snapshot()
    assert time.monotonic() - began < 0.3
    stack.gate.set()
    wait_until(lambda: view(s)["state"] == "done")
    assert view(s)["used"] == 5                   # STOP ends the photos, not the stack of those already taken


@pytest.mark.parametrize("where", ["engine", "add"])
def test_a_stack_problem_never_fails_the_photos(make, where):
    stack = FakeStack()
    stack.add_error = "broken"
    s = make(*[stack] if where == "add" else [])   # without one, new_stack raises
    s.start_photos(None, 3)
    wait_until(lambda: s.sequence.state == "done")
    wait_until(lambda: view(s)["state"] == "failed")
    assert s.sequence.taken == 3 and view(s)["message"]
    wait_until(lambda: all(p["labelled"] and not p["state"] for p in s.sequence.listing()["photos"]))
    with pytest.raises(SessionError, match="no stack"):
        s.stacking.choose(1, False)


def test_a_failed_last_pass_still_saves_and_says_so(make):
    stack = FakeStack()
    stack.finish_error = "memory"
    s = make(stack)
    run(s, 2)
    assert view(s)["files"] and "not removed" in view(s)["message"]


def test_photos_that_do_not_solve_are_stacked_and_say_why_they_have_no_names(make):
    solves = []

    def solve(picture, shot, cancel):
        solves.append(1)
        return solved(False, "too few stars")
    s = make(FakeStack(), solve=solve)
    run(s, 2)
    assert view(s)["used"] == 2 and view(s)["photo"]
    photo = s.sequence.listing()["photos"][1]
    for _ in range(2):
        with pytest.raises(SessionError, match="not recognised: too few stars"):
            s.photos.get(photo["labelled"])
    assert len(solves) == 2                       # not tried again for a photo that failed
    with pytest.raises(SessionError, match="not recognised"):
        s.photos.get(view(s)["labelled"])


def test_a_solver_that_does_not_work_is_shown(make):
    def solve(picture, shot, cancel):
        raise SessionError("The star catalogue is missing.")
    s = make(FakeStack(), solve=solve)
    run(s, 2)
    assert "catalogue is missing" in view(s)["message"] and view(s)["photo"]


def test_the_finished_stack_is_solved_itself_or_uses_the_solution_of_its_first_photo(make):
    seen = []

    def solve(picture, shot, cancel):
        seen.append(picture == jpeg((90, 60)))
        return solved(not seen[-1], "too few stars")
    s = make(FakeStack(), solve=solve)
    run(s, 2)
    assert seen == [False]
    assert s.photos.get(view(s)["labelled"]) and seen == [False, True]


def test_close_does_not_wait_for_somebody_looking_at_names(make):
    asked = threading.Event()

    def solve(picture, shot, cancel):
        asked.set()
        cancel.wait(5)
        return solved(False)
    s = make(solve=solve)
    s.start_photos(None, 1)
    wait_until(lambda: s.sequence.state == "done")

    def look():
        with pytest.raises(SessionError, match="closing"):
            s.photos.get(s.sequence.items[0].labelled)
    looking = threading.Thread(target=look)
    looking.start()
    assert asked.wait(2)
    began = time.monotonic()
    s.close()
    looking.join(1)
    assert not looking.is_alive() and time.monotonic() - began < 2


def test_choose_during_and_after_the_sequence(make, tmp_path):
    stack, camera = FakeStack(bad={1}), FakeCamera()
    s = make(stack, camera=camera)
    s.start_photos(None, 3)
    wait_until(lambda: s.sequence.taken >= 1)
    s.stacking.choose(1, True)
    wait_until(lambda: view(s)["state"] == "done")
    assert view(s)["used"] == 3 and stack.log.count(("finish",)) == 1
    s.stacking.choose(2, False)
    assert view(s)["state"] == "finishing"
    wait_until(lambda: view(s)["state"] == "done")
    assert view(s)["used"] == 2 and s.sequence.listing()["photos"][1]["reason"] == "You left it out."
    assert stack.log.count(("finish",)) == 2 and view(s)["files"] == ["DSC001-stack-2.jpg"]
    assert len(list(tmp_path.rglob("*stack*"))) == 1             # the older version is replaced
    s.stacking.choose(1, None)
    wait_until(lambda: view(s)["state"] == "done" and view(s)["used"] == 1)
    assert view(s)["message"] == "Only one photo could be used." and view(s)["files"] == []
    with pytest.raises(SessionError, match="not in this stack"):
        s.stacking.choose(9, True)


def test_close_in_the_middle_saves_what_there_is(make, tmp_path):
    stack = FakeStack()
    s = make(stack)
    s.fc.shutter_open.set()
    s.start_photos(None, 4)
    wait_until(lambda: len(stack.seen) >= 2)
    stack.gate.clear()
    threading.Timer(0.3, stack.gate.set).start()
    began = time.monotonic()
    s.close()
    assert time.monotonic() - began < 3 and list(tmp_path.rglob("*stack*"))


def test_a_second_sequence_finishes_the_first_stack_before_its_own(make, tmp_path):
    first, second = FakeStack(), FakeStack()
    first.gate.clear()
    s = make(first, second)
    s.start_photos(None, 2)
    wait_until(lambda: s.sequence.state == "done")
    s.start_photos(None, 3)
    wait_until(lambda: s.sequence.state == "done")
    assert view(s)["done"] == 0 and "before this one" in view(s)["message"]
    first.gate.set()
    wait_until(lambda: view(s)["state"] == "done")
    assert view(s)["used"] == 3 and first.log[-1][0] == "save"
    assert len(list(tmp_path.rglob("*stack*"))) == 2


def test_every_photo_of_a_long_sequence_can_still_be_looked_at(make):
    s = make(FakeStack())
    s.photos._keep = 10
    s.start_photos(None, 70)
    wait_until(lambda: s.sequence.state == "done", 20)
    assert len(s.snapshot()["sequence"]["photos"]) == 50
    photos = s.sequence.listing()["photos"]
    assert [p["n"] for p in photos] == list(range(1, 71)) and all(s.photos.get(p["id"]) for p in photos)
    assert len(s.photos._cache) <= 10


def test_a_photo_is_made_once_when_two_ask_and_outside_the_lock():
    store, made, go = PhotoStore(), [], threading.Event()

    def make_it():
        made.append(1)
        go.wait(3)
        return jpeg()
    pid = store.add_lazy(make_it)
    askers = [threading.Thread(target=store.get, args=(pid,)) for _ in range(2)]
    for a in askers:
        a.start()
    wait_until(lambda: made)
    assert store.get(store.add(jpeg())) == jpeg()                 # others do not wait
    go.set()
    for a in askers:
        a.join(3)
    assert store.get(pid) == jpeg() and made == [1]


def test_names_that_cannot_be_drawn_say_why_and_the_photo_stays(make):
    def label(point):
        raise SessionError("The list of names is missing.")
    s = make(FakeStack(), label=label)
    run(s, 2)
    photo = s.sequence.listing()["photos"][0]
    with pytest.raises(SessionError, match="names is missing"):
        s.photos.get(photo["labelled"])
    assert s.photos.get(photo["id"])
