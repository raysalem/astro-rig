"""The photo stack beside the sequence, on fakes: it never delays or fails the photos."""
import io
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from fake_ports import FakeCamera, FakeStack, jpeg, make_session, solved, wait_until

from astro_rig.session.storage import PhotoStore
from astro_rig.session.worker import SessionError


@pytest.fixture
def make(tmp_path):
    made = []

    def build(*stacks, **kw):
        kw.setdefault("solve", lambda jpeg, shot, cancel, limit_s: solved())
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
    s = make(FakeStack(), solve=lambda picture, shot, cancel, limit_s: solves.append(1) or solved())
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


def test_a_last_pass_that_had_to_leave_trails_in_says_so(make):
    stack = FakeStack()
    stack.note = "Satellites and planes were not taken out: there was not enough memory."
    s = make(stack)
    run(s, 2)
    assert view(s)["files"] and "not enough memory" in view(s)["message"]


def test_photos_that_do_not_solve_are_stacked_and_say_why_they_have_no_names(make):
    solves = []

    def solve(picture, shot, cancel, limit_s):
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
    def solve(picture, shot, cancel, limit_s):
        raise SessionError("The star catalogue is missing.")
    s = make(FakeStack(), solve=solve)
    run(s, 2)
    assert "catalogue is missing" in view(s)["message"] and view(s)["photo"]


def test_the_finished_stack_is_solved_itself_or_uses_the_solution_of_its_first_photo(make):
    seen = []

    def solve(picture, shot, cancel, limit_s):
        seen.append(picture == jpeg((90, 60)))
        return solved(not seen[-1], "too few stars")
    s = make(FakeStack(), solve=solve)
    run(s, 2)
    assert seen == [False]
    assert s.photos.get(view(s)["labelled"]) and seen == [False, True]


def test_close_does_not_wait_for_somebody_looking_at_names(make):
    asked = threading.Event()

    def solve(picture, shot, cancel, limit_s):
        asked.set()
        cancel.wait(5)
        return solved(False)
    s = make(solve=solve)
    s.start_photos(None, 1)
    wait_until(lambda: s.sequence.state == "done")

    def look():
        with pytest.raises(SessionError, match="stopped"):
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
    stack.gate.clear()                            # the stacker stays on photo 1 until the choice is in (GitHub #3):
    s.start_photos(None, 3)                       # else the choice can come after the first finish and save
    wait_until(lambda: s.sequence.taken >= 1 and stack.working.is_set())
    s.stacking.choose(1, True)
    stack.gate.set()
    wait_until(lambda: view(s)["state"] == "done")
    assert view(s)["used"] == 3 and view(s)["files"] == ["DSC001-stack-1.jpg"]
    passes = stack.log.count(("finish",))
    assert passes == 1, stack.log
    s.stacking.choose(2, False)
    assert view(s)["state"] == "finishing"
    wait_until(lambda: view(s)["state"] == "done")
    assert view(s)["used"] == 2 and s.sequence.listing()["photos"][1]["reason"] == "You left it out."
    assert stack.log.count(("finish",)) == passes + 1 and view(s)["files"] == ["DSC001-stack-2.jpg"]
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


def test_a_second_sequence_goes_first_and_the_older_stack_is_still_finished(make, tmp_path):
    first, second = FakeStack(), FakeStack()
    first.gate.clear()
    s = make(first, second)
    s.start_photos(None, 3)
    wait_until(lambda: s.sequence.state == "done" and first.working.is_set())
    s.fc.shutter_open.clear()                     # the second sequence stays in its first photo for now
    s.start_photos(None, 2)
    first.gate.set()
    wait_until(lambda: len(first.seen) == 3)      # the older stack uses the gap
    time.sleep(0.1)
    assert ("finish",) not in first.log and "finished after it" in view(s)["message"]
    s.fc.shutter_open.set()
    wait_until(lambda: view(s)["state"] == "done" and first.log[-1][0] == "save")
    wait_until(lambda: view(s)["message"] == "")
    assert view(s)["used"] == 2 and len(list(tmp_path.rglob("*stack*"))) == 2


def test_a_new_sequence_interrupts_a_last_pass_which_comes_again(make):
    first, second = FakeStack(), FakeStack()
    first.finish_waits = True
    s = make(first, second)
    s.start_photos(None, 2)
    wait_until(lambda: ("finish",) in first.log)
    first.finish_waits, began = False, time.monotonic()      # the one that runs still waits for its cancel
    s.start_photos(None, 2)
    wait_until(lambda: view(s)["done"] == 2)
    assert time.monotonic() - began < 2
    wait_until(lambda: first.log[-1][0] == "save")
    assert first.log.count(("finish",)) == 2 and ("finish ended", True) in first.log
    assert second.log.count(("finish",)) == 1


def test_a_choice_interrupts_the_last_pass(make):
    stack = FakeStack(bad={1})
    stack.finish_waits = True
    s = make(stack)
    s.start_photos(None, 3)
    wait_until(lambda: ("finish",) in stack.log)
    stack.finish_waits = False
    s.stacking.choose(1, True)
    wait_until(lambda: view(s)["state"] == "done", 2)
    assert view(s)["used"] == 3 and stack.log.count(("finish",)) == 2 and len(view(s)["files"]) == 1


def test_an_engine_error_saves_what_was_combined_before(make, tmp_path):
    stack = FakeStack()
    s = make(stack)
    s.start_photos(None, 200)
    wait_until(lambda: len(stack.seen) >= 3)
    stack.add_error = "broken"
    wait_until(lambda: view(s)["state"] == "failed")
    s.sequence.cancel()
    v = view(s)
    assert "broken" in v["message"] and "until then is saved" in v["message"]
    assert [p.name for p in tmp_path.rglob("*stack*")] == v["files"] and v["photo"]


def test_a_full_disk_keeps_the_stack_and_a_later_choice_saves_it(make):
    stack = FakeStack()
    stack.save_error = "no space left"
    s = make(stack)
    run(s, 3)
    assert "could not be saved" in view(s)["message"] and view(s)["files"] == [] and view(s)["photo"]
    stack.save_error = ""
    s.stacking.choose(1, False)
    wait_until(lambda: view(s)["state"] == "done")
    assert view(s)["files"] and view(s)["message"] == ""


def test_a_photo_that_cannot_be_used_is_refused_with_the_reason(make):
    stack = FakeStack(unusable={2})
    s = make(stack)
    run(s, 3)
    assert [p["usable"] for p in s.sequence.listing()["photos"]] == [True, False, True]
    with pytest.raises(SessionError, match="cannot be used: Clouds"):
        s.stacking.choose(2, True)
    assert view(s)["state"] == "done"


@pytest.mark.parametrize("code,tries", [("timeout", 2), ("astap_failed", 2), ("error", 2), ("no_match", 1), ("cloud", 1)])
def test_only_a_real_not_recognised_is_remembered(make, code, tries):
    limits = []

    def solve(picture, shot, cancel, limit_s):
        limits.append(limit_s)
        return solved(False, "No position.", code)
    s = make(solve=solve)
    s.start_photos(None, 1)
    wait_until(lambda: s.sequence.state == "done")
    for _ in range(2):
        with pytest.raises(SessionError, match="No position"):
            s.photos.get(s.sequence.items[0].labelled)
    assert limits == [60.0] * tries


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


# ---- the real engine

class StarCamera(FakeCamera):
    """The same made-up stars in every photo, a little further each time. Photo 2 is out of focus."""

    def shoot(self):
        shot = super().shoot()
        w, h, rng = 1200, 800, np.random.default_rng(8)
        xs, ys, light = rng.uniform(20, w - 20, 350), rng.uniform(20, h - 20, 350), 60 * 10 ** rng.uniform(0, 1, 350)
        sigma = 4.5 if self.shots == 2 else 1.4
        img = np.random.default_rng(self.shots).normal(40, 3, (h, w))
        yy, xx = np.mgrid[-24:25, -24:25]
        for x, y, f in zip(xs + 3 * self.shots, ys - 2 * self.shots, light):
            x0, y0 = int(x), int(y)
            rows, cols = slice(max(0, y0 - 24), y0 + 25), slice(max(0, x0 - 24), x0 + 25)
            star = f * (1.4 / sigma) ** 2 * np.exp(-((xx - x + x0) ** 2 + (yy - y + y0) ** 2) / 2 / sigma ** 2)
            part = img[rows, cols]
            top, left = max(0, 24 - y0), max(0, 24 - x0)
            part += star[top:top + part.shape[0], left:left + part.shape[1]]
        out = io.BytesIO()
        Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).convert("RGB").save(out, "JPEG", quality=95)
        shot.jpeg = out.getvalue()
        return shot


def real(tmp_path):
    from astro_rig.stacking import new_stack
    return make_session(tmp_path, camera=StarCamera(), new_stack=new_stack, label=lambda point: point.shot.jpeg,
                        solve=lambda photo, shot, cancel, limit_s: solved(False, "too few stars"))


def test_the_real_engine_stacks_culls_takes_a_choice_and_saves(tmp_path):
    s = real(tmp_path)
    try:
        s.start_photos(None, 5)                   # with four good ones the last pass has something to compare
        wait_until(lambda: view(s)["state"] == "done", 60)
        states = [p["state"] for p in s.sequence.listing()["photos"]]
        assert states == ["used", "left_out", "used", "used", "used"], s.sequence.listing()
        assert "focus" in s.sequence.items[1].reason and s.sequence.items[1].usable
        assert Image.open(io.BytesIO(s.photos.get(view(s)["photo"]))).size == (1200, 800)
        first = view(s)["files"]
        assert sorted(Path(f).suffix for f in first) == [".fits", ".jpg"]
        s.stacking.choose(3, False)
        wait_until(lambda: view(s)["state"] == "done", 60)
        assert view(s)["used"] == 3 and view(s)["message"] == ""
        assert sorted(p.name for p in tmp_path.rglob("*stack*")) == sorted(view(s)["files"]) != sorted(first)
    finally:
        s.close()


def test_an_error_inside_the_real_engine_keeps_what_it_had(tmp_path, monkeypatch):
    from astro_rig.stacking._astro_id import PhotoStack
    plain_add = PhotoStack.add

    def add(self, key, path, cancel=None):
        if key == 4:
            raise MemoryError("not enough memory")
        plain_add(self, key, path, cancel)
    monkeypatch.setattr(PhotoStack, "add", add)
    s = real(tmp_path)
    try:
        s.start_photos(None, 4)
        wait_until(lambda: view(s)["state"] == "failed", 60)
        assert "not enough memory" in view(s)["message"] and "is saved" in view(s)["message"]
        assert len(view(s)["files"]) == 2 == len(list(tmp_path.rglob("*stack*"))) and s.sequence.state == "done"
    finally:
        s.close()


# ---- RAW

class MixedCamera(FakeCamera):
    """`raws`: the photos that come with a RAW, whatever the setting."""

    def __init__(self, raws):
        super().__init__()
        self.raws = raws

    def shoot(self):
        shot = super().shoot()
        shot.raw, shot.raw_name = (b"raw", "DSC001.ARW") if self.shots in self.raws else (None, None)
        return shot


@pytest.mark.parametrize("raws, kinds, raw", [
    ({1, 2, 3}, [".ARW", ".ARW", ".ARW"], True), ({1, 3}, [".ARW", ".JPG", ".ARW"], True),
    ({2, 3}, [".JPG", ".JPG", ".JPG"], False), ((), [".JPG", ".JPG", ".JPG"], False)])
def test_the_first_photo_decides_whether_the_stack_is_made_from_raw(make, raws, kinds, raw):
    stack = FakeStack()
    s = make(stack, camera=MixedCamera(raws))
    assert view(s)["raw"] is False
    run(s, 3)
    assert [p.suffix for p in stack.paths] == kinds and view(s)["raw"] is raw
    assert [p["raw"] for p in s.sequence.listing()["photos"]] == [n in raws for n in (1, 2, 3)]
    assert all(p["name"].endswith(".JPG") for p in s.sequence.listing()["photos"])


def test_a_raw_photo_is_solved_and_shown_from_its_jpeg(make):
    solves = []
    stack = FakeStack()
    s = make(stack, camera=MixedCamera({1, 2}),
             solve=lambda picture, shot, cancel, limit_s: solves.append(picture) or solved())
    run(s, 2)
    assert stack.paths[0].read_bytes() == b"raw" and solves == [jpeg()]        # asked with the RAW's path
    photo = s.sequence.listing()["photos"][0]
    assert s.photos.get(photo["id"]) == jpeg() and s.photos.get(photo["labelled"]) and len(solves) == 1
