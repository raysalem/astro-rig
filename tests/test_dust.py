"""The dust check beside the alignment, on fakes, and the adapter over astro-id on drawn photos."""
import io
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from fake_ports import jpeg, make_session, solved, wait_until
from PIL import Image

from astro_rig.session.worker import SessionError


def dust(*spots, text="Dust check: found."):
    return SimpleNamespace(text=text, spots=spots, enough=True, unsure=())


@pytest.fixture
def make(tmp_path):
    made = []

    def build(check, answers=(), mark=lambda photo, found: jpeg((50, 30))):
        answers = iter(answers)
        made.append(make_session(tmp_path, solve=lambda photo, shot, cancel: next(answers, solved()), check_dust=check,
                                 mark_dust=mark, fit_model=lambda points: SimpleNamespace(error_deg=0.1, notes=())))
        return made[-1]
    yield build
    for s in made:
        s.close()


def seen(s):
    return s.snapshot()["alignment"]["dust"]


def align(s):
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "done")


def test_spots_are_told_and_shown_and_a_new_alignment_forgets_them(make):
    got = []
    s = make(lambda jpegs, stop: got.append(jpegs) or dust("a spot"))
    align(s)
    wait_until(lambda: seen(s) and seen(s)["state"] == "done")
    assert got == [[[jpeg()]] * 5] and seen(s)["text"] == "Dust check: found."   # each point a view of its own
    old = seen(s)["photo"]
    assert s.photos.get(old) == jpeg((50, 30))
    s.fm.goto_waits = True
    s.start_alignment()
    assert seen(s) is None and s.photos.get(old) is None


def test_without_spots_there_is_no_picture(make):
    s = make(lambda jpegs, stop: dust(), mark=None)
    align(s)
    wait_until(lambda: seen(s) and seen(s)["state"] == "done")
    assert seen(s)["photo"] is None


def test_an_error_is_one_line_and_the_alignment_stays(make):
    def check(jpegs, stop):
        raise SessionError("no memory")
    s = make(check)
    align(s)
    wait_until(lambda: seen(s) and seen(s)["state"] == "failed")
    assert seen(s)["text"] == "Dust check did not work: No memory."
    assert s.alignment.state == "done" and s.alignment.model


def test_nothing_waits_for_a_slow_check_and_a_forgotten_one_leaves_nothing(make):
    go, ended = threading.Event(), threading.Event()

    def check(jpegs, stop):
        go.wait(5)
        ended.set()
        return dust("a spot")
    s = make(check)
    align(s)
    wait_until(lambda: seen(s))
    assert seen(s)["state"] == "running" and s.alignment.model and s.fc.now["size"] == "L"
    began = time.monotonic()
    assert s.stop().result(1) is True
    s.alignment.forget("The site was changed.")
    assert time.monotonic() - began < 0.3 and seen(s) is None
    go.set()
    assert ended.wait(2)
    time.sleep(0.1)
    assert seen(s) is None and s.alignment.state == "idle"


def test_a_slow_check_of_an_older_alignment_does_not_reach_the_new_one(make):
    calls = []

    def check(jpegs, stop):
        calls.append(1)
        if len(calls) == 1:
            stop.wait(5)                         # ends when its alignment is forgotten
            return dust("a spot", text="old")
        return dust(text="new")
    s = make(check)
    align(s)
    wait_until(lambda: calls)
    s.start_alignment()
    wait_until(lambda: seen(s) and seen(s)["state"] == "done")
    time.sleep(0.1)
    assert seen(s)["text"] == "new" and seen(s)["photo"] is None


def test_a_new_alignment_stops_the_old_check_and_only_one_runs_at_a_time(make):
    """GitHub #2: the old check asks before each photo whether it is still wanted; a second one waits."""
    gate, count, running, most, looked = threading.Event(), threading.Lock(), [0], [0], []

    def check(jpegs, stop=None):
        with count:
            running[0] += 1
            most[0] = max(most[0], running[0])
        try:
            for n in range(len(jpegs)):
                if stop is not None and stop.is_set():
                    return dust(text="stopped")
                looked.append(n)
                if len(looked) == 1:
                    gate.wait(5)                 # the first photo of the first check is slow
            return dust(text=f"checked {len(jpegs)}")
        finally:
            with count:
                running[0] -= 1
    s = make(check)
    align(s)
    wait_until(lambda: looked)
    s.start_alignment()
    wait_until(lambda: seen(s))                  # the new alignment is done and wants its own check
    time.sleep(0.1)
    gate.set()
    wait_until(lambda: seen(s)["state"] == "done")
    assert most[0] == 1
    assert looked == [0, 0, 1, 2, 3, 4]          # the old one stopped after its first photo
    assert seen(s)["text"] == "checked 5"


def test_closing_does_not_wait_for_it_and_stops_it(make):
    go, stops = threading.Event(), []

    def check(jpegs, stop):
        stops.append(stop)
        return go.wait(8) and dust()
    s = make(check)
    align(s)
    wait_until(lambda: seen(s) and stops)
    began = time.monotonic()
    s.close()
    assert stops[0].is_set(), "a check still running stops before its next photo"
    go.set()
    assert time.monotonic() - began < 3


def test_uncertain_places_alone_get_a_picture(make):
    s = make(lambda jpegs, stop: SimpleNamespace(text="Trees or a roof in the picture.", spots=(), enough=True,
                                                  unsure=("a place",)))
    align(s)
    wait_until(lambda: seen(s) and seen(s)["state"] == "done")
    assert seen(s)["photo"] is not None and seen(s)["text"] == "Trees or a roof in the picture."


def test_too_few_solved_photos_are_not_checked(make):
    called = []
    s = make(lambda jpegs, stop: called.append(1) or dust(), [solved(False, "cloud")] * 3)
    s.start_alignment()
    for n in range(3):
        wait_until(lambda: s.alignment.state == "waiting" and s.alignment.points[n].state == "failed")
        s.alignment.answer("skip")
    wait_until(lambda: s.alignment.state == "failed")
    time.sleep(0.05)
    assert not called and seen(s) is None


# ---- the adapter over astro-id

W, H, SPOTS = 1200, 800, [(300, 200), (850, 300), (640, 560)]


def sky(seed, spots=SPOTS):
    """A sky with a slope, noise and stars, another one for every seed, and spots that stay."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:H, 0:W]
    light = (70 + 30 * np.sin(x / W * rng.uniform(1, 3) + rng.uniform(0, 6))
             + 25 * np.cos(y / H * rng.uniform(1, 3) + rng.uniform(0, 6)))
    for sx, sy in spots:
        light *= 1 - 0.05 * np.clip((18 - np.hypot(x - sx, y - sy)) / 5, 0, 1)
    light += rng.normal(0, 4, light.shape)
    for px, py in rng.integers((2, 2), (W - 2, H - 2), (300, 2)):
        light[py:py + 2, px:px + 2] = 250
    out = io.BytesIO()
    Image.fromarray(np.uint8(np.clip(light, 0, 255))).convert("RGB").save(out, "JPEG", quality=95)
    return out.getvalue()


def test_the_real_check_finds_circles_and_words():
    pytest.importorskip("astro_id.dust", reason="this astro-id in vendor/ has no dust check yet")
    from astro_rig import dust as D
    photos = [sky(n) for n in range(4)]
    found = D.check([*photos, b"not a photo"])
    assert found.enough and len(found.spots) == 3
    assert all(min(np.hypot(s.x * W - x, s.y * H - y) for x, y in SPOTS) < 6 for s in found.spots)
    for words in ("Probably dust on the sensor", "another lens would confirm", "front of the lens is not detected"):
        assert words in found.text
    marked = Image.open(io.BytesIO(D.mark(photos[0], found)))
    assert marked.width == 1000
    r, g, b = np.asarray(marked).astype(int).transpose(2, 0, 1)
    yellow = (r > 180) & (g > 150) & (b < 90)
    for s in found.spots:
        x, y = int(s.x * marked.width), int(s.y * marked.height)
        assert yellow[max(0, y - 40):y + 40, max(0, x - 40):x + 40].sum() > 30
    few = D.check(photos[:2])
    assert not few.enough and not few.spots and "front of the lens" not in few.text
    assert not D.check([sky(n, ()) for n in range(4)]).spots


def test_the_adapter_says_which_photo_starts_a_view(monkeypatch):
    """astro-id 0.17.1: the first photo used of each place is a new view, more of that place are not."""
    from astro_rig import dust as D
    told = []

    class Check:
        def add(self, photo, new_view=None):
            told.append(new_view)
            return "it is too small" if photo.size == (8, 8) else ""

        def report(self):
            return SimpleNamespace(text="Dust check: 2 views.", spots=(), enough=False, unsure=())
    monkeypatch.setattr(D, "DustCheck", Check)
    tiny = jpeg((8, 8))
    found = D.check([jpeg(), [jpeg(), jpeg()], [tiny, jpeg(), jpeg()], b"not a photo"])
    assert told == [True, True, False, True, True, False]   # a photo left out starts nothing: the next one does
    assert found.unsure == () and not found.enough


def test_the_mark_circles_uncertain_places_in_blue():
    from astro_rig import dust as D
    place = SimpleNamespace(x=0.5, y=0.5, width=0.05)
    marked = Image.open(io.BytesIO(D.mark(sky(1, ()), D.Dust("x", (), True, (place,)))))
    r, g, b = np.asarray(marked).astype(int).transpose(2, 0, 1)
    blue = (r < 90) & (g > 150) & (b > 180)
    assert marked.size == (1000, 667) and blue[290:380, 450:560].sum() > 30 and ((r > 180) & (g > 150) & (b < 90)).sum() < 30


def test_the_real_check_counts_a_place_whose_first_photo_was_left_out():
    pytest.importorskip("astro_id.dust", reason="this astro-id in vendor/ has no dust check yet")
    from astro_rig import dust as D
    found = D.check([[b"not a photo", sky(0)], [sky(1), sky(1)], sky(2), [sky(3)]])
    assert found.enough and len(found.spots) == 3, found.text   # four places, so four views


def test_the_real_check_asks_before_each_photo_whether_it_is_still_wanted(monkeypatch):
    pytest.importorskip("astro_id.dust", reason="this astro-id in vendor/ has no dust check yet")
    from astro_rig import dust as D
    stop, opened = threading.Event(), []
    real = D.open_image

    def open_and_count(f):
        opened.append(1)
        stop.set()                               # forgotten while the first photo is looked at
        return real(f)
    monkeypatch.setattr(D, "open_image", open_and_count)
    found = D.check([sky(n) for n in range(4)], stop)
    assert opened == [1] and found.text == D.STOPPED and not found.enough and not found.spots
