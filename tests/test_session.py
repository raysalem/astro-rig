import shutil
import threading
import time
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_ports import FakeCamera, FakeMount, make_session, solved, wait_until

from astro_rig.session.runs import lowest_for
from astro_rig.session.place import Place, Site
from astro_rig.session.session import HOLD_TIMEOUT_S, sharp_stars_s
from astro_rig.session import storage
from astro_rig.session.storage import photo_folder, save_parts, save_photo
from astro_rig.session.worker import SessionError

PAGE = object()


@pytest.fixture
def make(tmp_path):
    made = []

    def build(**kw):
        made.append(make_session(tmp_path, **kw))
        return made[-1]
    yield build
    for s in made:
        s.fm.gate.set()
        s.fm.stop_gate.set()
        s.fc.shutter_open.set()
        s.close()


# -- stop and hold ------------------------------------------------------------------------------------

def test_stop_does_not_wait_for_a_busy_mount_and_drops_queued_motion(make):
    s = make()
    s.fm.in_status.clear()
    s.fm.gate.clear()
    s.mount.wake()
    assert s.fm.in_status.wait(2)                 # the owner thread now hangs in status()
    s.hold(PAGE, 1, 1, 0, "slow")                 # waits in the queue
    began = time.monotonic()
    assert s.stop().result(1) is True
    assert time.monotonic() - began < 0.3
    s.fm.gate.set()
    s.position().result(2)                        # the queue has been worked off
    assert s.fm.count("jog") == 0


def test_stop_that_arrives_while_a_jog_is_starting_is_sent_again(make):
    class SlowJog(FakeMount):
        starting, go = threading.Event(), threading.Event()

        def jog(self, *a):
            self.starting.set()
            self.go.wait(2)
            super().jog(*a)
    m = SlowJog()
    s = make(mount=m)
    s.hold(PAGE, 1, 1, 0, "slow")
    assert m.starting.wait(2)
    s.stop().result(1)
    m.go.set()
    wait_until(lambda: m.count("jog") == 1 and m.log[-1] == "stop")
    assert not m.moving


def test_hold_keeps_alive_only_on_heartbeats_and_stops_without_them(make):
    s = make()
    s.hold(PAGE, 1, 0, -1, "medium")
    wait_until(lambda: s.fm.count("jog"))
    time.sleep(0.1)
    assert s.fm.count("keep_alive") == 0
    s.held(object(), 1)                              # another page cannot keep it moving
    s.held(PAGE, 1)
    wait_until(lambda: s.fm.count("keep_alive") == 1)
    began = time.monotonic()
    wait_until(lambda: not s.fm.moving)
    assert HOLD_TIMEOUT_S - 0.1 < time.monotonic() - began < HOLD_TIMEOUT_S + 0.3
    assert s.snapshot()["mount"]["held"] is None
    s.held(PAGE, 1)                                  # a late heartbeat does not start it again
    time.sleep(0.05)
    assert s.fm.count("jog") == 1 and s.fm.count("keep_alive") == 1


def test_a_heartbeat_extends_only_its_own_press(make):
    s = make()
    s.hold(PAGE, 1, 1, 0, "slow")
    wait_until(lambda: s.fm.moving)
    s.release(PAGE).result(1)
    s.hold(PAGE, 2, 1, 0, "slow")
    wait_until(lambda: s.fm.moving)
    s.held(PAGE, 1)                               # late, from the first press
    s.held(PAGE, 2)
    wait_until(lambda: s.fm.count("keep_alive"))
    assert [x for x in s.fm.log if x[0] == "keep_alive"] == [("keep_alive", "press2")]


def test_a_position_jump_asks_to_connect_and_level_again(make):
    s = make()
    s.fm.note, s.fm.needs_reconnect = "The position jumped. Check the cables, then connect again.", True
    s.mount.wake()
    wait_until(lambda: s.mount.state == "lost")
    snap = s.snapshot()
    assert "position jumped" in snap["mount"]["error"] and snap["reasons"]["jog"] == "Connect the mount first."
    s.fm.note, s.fm.needs_reconnect = "", False    # whatever it says later, this connection is over
    s.mount.wake()
    time.sleep(0.05)
    with pytest.raises(SessionError, match="not connected"):
        s.mount.submit(lambda port: None).result(1)
    assert s.mount.state == "lost" and "position jumped" in s.mount.error
    with pytest.raises(SessionError):
        s.confirm_level()
    s.connect("mount").result(3)
    assert "close" in s.fm.log                    # a new connection, not the old one coming back
    assert "confirm how the mount stood" in s.snapshot()["reasons"]["jog"]


def test_motion_waits_for_the_level_question_after_every_connection(make):
    s = make(level=False)
    for ask in (lambda: s.hold(PAGE, 1, 1, 0, "slow"), lambda: s.goto(1, 1, threading.Event()).result(1)):
        with pytest.raises(SessionError, match="confirm how the mount stood"):
            ask()
    assert not s.fm.count("jog") and not s.fm.count("goto")
    s.confirm_level()
    assert s.snapshot()["reasons"]["jog"] == ""
    good, s.fm.status = s.fm.status, lambda: (_ for _ in ()).throw(OSError("gone"))
    s.mount.wake()
    wait_until(lambda: s.mount.state == "lost")
    s.fm.status = good
    s.mount.wake()
    wait_until(lambda: s.mount.state == "ready")
    assert "confirm" in s.snapshot()["reasons"]["jog"]


def test_release_stops_and_only_the_holder_can_release(make):
    s = make()
    s.hold(PAGE, 1, 1, 0, "fast")
    wait_until(lambda: s.fm.moving)
    assert s.release(object()) is None and s.fm.moving
    assert s.release(PAGE).result(1) is True and not s.fm.moving


def test_hold_ends_when_the_mount_stops_by_itself(make):
    s = make()
    s.hold(PAGE, 1, 0, 1, "slow")
    wait_until(lambda: s.fm.moving)
    s.fm.moving, s.fm.note = False, "altitude ceiling 80 degrees"
    s.mount.wake()
    wait_until(lambda: s.snapshot()["mount"]["held"] is None)
    assert "altitude ceiling" in s.snapshot()["stop"]["reason"]


def test_unconfirmed_stop_blocks_motion_until_a_stop_is_confirmed(make):
    s = make()
    s.fm.stop_ok = False
    assert s.stop().result(1) is False
    assert s.snapshot()["stop"]["unconfirmed"]
    with pytest.raises(SessionError, match="not confirmed"):
        s.hold(PAGE, 1, 1, 0, "slow")
    s.fm.stop_ok = True
    assert s.stop().result(1) is True
    assert not s.snapshot()["stop"]["unconfirmed"]


def test_mount_callback_and_flag_raise_the_warning(make):
    s = make()
    s.fm.stop_ok = False
    s.fm.on_stop_unconfirmed()
    assert s.snapshot()["stop"]["unconfirmed"]
    s.fm.stop_ok = True
    assert s.stop().result(1) is True
    s.fm.stop_ok, s.fm.stop_unconfirmed = False, True
    s.mount.wake()
    wait_until(lambda: s.snapshot()["stop"]["unconfirmed"])


def test_a_stop_without_an_answer_counts_as_not_confirmed(make, monkeypatch):
    monkeypatch.setattr("astro_rig.session.session.STOP_ANSWER_S", 0.05)
    s = make()
    answer = threading.Event()
    monkeypatch.setattr(s.fm, "stop", lambda: answer.wait(3))
    fut = s.stop()
    wait_until(lambda: s.snapshot()["stop"]["unconfirmed"])
    answer.set()
    assert fut.result(1) is True and not s.snapshot()["stop"]["unconfirmed"]


def test_mount_calls_come_from_one_thread_and_close_stops_first(make):
    s = make()
    s.hold(PAGE, 1, 1, 0, "slow")
    wait_until(lambda: s.fm.moving)
    s.close()
    assert len(s.fm.threads) == 1
    assert s.fm.log[-2:] == ["stop", "close"]


# -- connection and errors ------------------------------------------------------------------------------

def test_arrows_are_frozen_during_a_goto_and_until_the_mount_is_idle(make):
    s = make()
    s.fm.goto_waits = True
    end = threading.Event()
    move = s.goto(10, 10, end)
    wait_until(lambda: s.fm.count("goto"))
    with pytest.raises(SessionError, match="GoTo running: press STOP"):
        s.hold(PAGE, 1, 1, 0, "slow")
    s.held(PAGE, 1)                               # the arrow is still held; that must not start anything
    s.fm.moving = True                            # still slowing down after the GoTo ended
    s.fm.stop = lambda: True
    end.set()
    with pytest.raises(SessionError):
        move.result(2)
    s.position().result(2)
    assert "GoTo running" in s.snapshot()["reasons"]["jog"]
    s.fm.moving = False
    s.mount.wake()
    wait_until(lambda: s.snapshot()["reasons"]["jog"] == "")
    s.held(PAGE, 1)
    time.sleep(0.1)
    assert s.fm.count("jog") == 0 and s.snapshot()["mount"]["held"] is None
    s.hold(PAGE, 2, 1, 0, "slow")              # a new press works
    wait_until(lambda: s.fm.count("jog") == 1)


def test_goto_asks_the_sun_check_and_is_refused_without_one(make):
    way = []
    s = make(sun_check=lambda *w: way.append(w) or "Not moved: the Sun.")
    with pytest.raises(SessionError, match="the Sun"):
        s.goto(10, 20, threading.Event()).result(1)
    assert way == [((0.0, 0.0, 0.0), 10, 20, None)] and not s.fm.count("goto")
    s = make(sun_check=None)
    with pytest.raises(SessionError, match="site is not known"):
        s.goto(10, 20, threading.Event()).result(1)
    assert not s.fm.count("goto")


def test_goto_is_refused_while_an_arrow_is_held(make):
    s = make()
    s.hold(PAGE, 1, 1, 0, "slow")
    wait_until(lambda: s.fm.moving)
    with pytest.raises(SessionError, match="Release the arrow first"):
        s.goto(10, 10, threading.Event()).result(1)
    assert s.fm.count("goto") == 0 and s.fm.moving
    assert s.snapshot()["reasons"]["jog"] == ""   # the refused GoTo does not freeze the pad


def test_errors_are_kept_per_device_and_a_lost_device_comes_back(make):
    s = make()
    good = s.fm.status

    def bad():
        raise OSError("lost the connection")
    s.fm.status = bad
    s.mount.wake()
    wait_until(lambda: s.snapshot()["mount"]["state"] == "lost")
    snap = s.snapshot()
    assert snap["mount"]["error"] == "Lost the connection." and snap["camera"]["error"] == ""
    assert snap["reasons"]["jog"] == "Connect the mount first."
    s.fm.status = good
    s.mount.wake()
    wait_until(lambda: s.snapshot()["mount"]["state"] == "ready")
    assert s.snapshot()["mount"]["error"] == ""


def test_simulated_parts_move_stop_and_keep_a_setup(tmp_path):
    """The composition the page is started with by `serve --sim`, on the real mount code."""
    from astro_rig.session.compose import build_session, installed_parts
    s = build_session(installed_parts(True, tmp_path), tmp_path)
    try:
        s.connect("mount").result(5)
        s.connect("camera").result(5)
        s.confirm_level()
        s.hold(PAGE, 1, 1, 0, "fast")
        for _ in range(4):
            time.sleep(0.2)
            s.held(PAGE, 1)
        assert s.release(PAGE).result(3) is True
        assert s.position().result(3)[0] > 0.5
        gone = threading.Event()
        move = s.goto(90.0, 35.0, gone)
        wait_until(lambda: s.snapshot()["mount"]["alt_deg"] > 1)        # position is live during a GoTo
        assert s.stop().result(3) is True
        with pytest.raises(SessionError, match="Stopped"):
            move.result(3)
        assert s.snapshot()["mount"]["error"] == ""                     # a wanted stop is not an error
        assert s.snapshot()["camera"]["settings"]["size"] == "L"
        s.save_setup("Moon", False)
        assert s.snapshot()["setups"]["current"] == "Moon"
    finally:
        s.close()


def test_missing_part_is_said_in_words(tmp_path):
    from astro_rig.session.session import Parts, Session
    s = Session(Parts(), tmp_path)
    with pytest.raises(SessionError):
        s.connect("mount").result(1)
    assert "not in this build" in s.snapshot()["mount"]["error"]
    assert s.stop().result(1) is None
    s.close()


# -- camera ---------------------------------------------------------------------------------------------

def test_live_view_pauses_during_a_shot(make):
    s = make()
    s.set_live(True)
    wait_until(lambda: s.live_frame())
    s.fc.shutter_open.clear()
    shot = s.shoot()
    assert s.snapshot()["camera"]["live"]["paused"]
    assert s.fc.shooting.wait(2)
    before = s.fc.log.count("live")
    time.sleep(0.15)
    assert s.fc.log.count("live") == before
    s.fc.shutter_open.set()
    shot.result(2)
    wait_until(lambda: s.fc.log.count("live") > before)
    assert s.snapshot()["camera"]["lens"]["lens"] == "Fake 24-70mm"


def test_half_applied_settings_are_read_again(make):
    s = make()
    s.fc.refuse = "iso"
    with pytest.raises(SessionError, match="iso is locked"):
        s.change_settings({"shutter": "30", "iso": "auto"}).result(1)
    now = s.snapshot()["camera"]["settings"]
    assert (now["shutter"], now["iso"]) == ("30", "1600")


def test_settings_the_camera_leaves_out_do_no_harm(make):
    s = make()
    del s.fc.now["wb"]
    s.read_settings().result(1)
    s.change_settings({"iso": "auto"}).result(1)
    assert "wb" not in s.snapshot()["camera"]["settings"]
    assert s.save_setup("Moon", False) == "Moon"


def test_setups_save_replace_apply_and_match(make):
    s = make()
    s.save_setup("Moon", False)
    assert s.snapshot()["setups"] == {"names": ["Moon"], "problems": [], "current": "Moon"}
    with pytest.raises(SessionError, match="already"):
        s.save_setup("moon", False)
    s.change_settings({"shutter": "30"}).result(1)
    assert s.snapshot()["setups"]["current"] is None
    s.apply_setup("Moon").result(1)
    assert s.fc.now["shutter"] == "2"


# -- photos ---------------------------------------------------------------------------------------------

def test_photo_sequence_saves_files_and_restores_the_shutter(make, tmp_path):
    s = make()
    s.start_photos("30", 2)
    wait_until(lambda: s.sequence.state == "done")
    assert sorted(p.name for p in tmp_path.rglob("*.JPG")) == ["DSC001-1.JPG", "DSC001.JPG"]
    assert s.fc.now["shutter"] == "2"
    assert s.photos.get(s.snapshot()["sequence"]["photos"][0]["id"])


def test_photo_failure_stops_the_sequence_and_restores_the_shutter(make):
    s = make()
    s.fc.shoot_error = "no focus"
    s.start_photos("30", 5)
    wait_until(lambda: s.sequence.state == "failed")
    assert "Photo 1 of 5 failed: no focus" in s.sequence.message
    assert s.fc.now["shutter"] == "2"


def test_cancel_keeps_the_photo_being_taken(make):
    s = make()
    s.fc.shutter_open.clear()
    s.start_photos(None, 5)
    assert s.fc.shooting.wait(2)
    assert s.snapshot()["reasons"]["jog"] == "Photos are being taken."
    s.sequence.cancel()
    s.fc.shutter_open.set()
    wait_until(lambda: s.sequence.state == "cancelled")
    assert s.sequence.taken == 1


def files_in(folder):
    return {p.name: p.read_bytes() for p in photo_folder(folder).iterdir()}


def test_raw_and_jpeg_are_saved_under_one_name_and_never_over_a_file(tmp_path):
    day = photo_folder(tmp_path)
    assert save_photo(tmp_path, "a.JPG", b"j1", b"r1", "a.ARW") == (day / "a.JPG", day / "a.ARW", "")
    assert save_photo(tmp_path, "a.JPG", b"j2", b"r2", "a.ARW") == (day / "a-1.JPG", day / "a-1.ARW", "")
    (day / "b.arw").write_bytes(b"another photo")
    assert save_photo(tmp_path, "B.JPG", b"j3").path == day / "B-1.JPG"       # else it would pass for that RAW's JPEG
    assert files_in(tmp_path) == {"a.JPG": b"j1", "a.ARW": b"r1", "a-1.JPG": b"j2", "a-1.ARW": b"r2",
                                  "b.arw": b"another photo", "B-1.JPG": b"j3"}


@pytest.fixture
def full_for(monkeypatch):
    """Files with these endings cannot be written: half of one arrives, then the disk is full."""
    bad = set()

    def opened(path, mode="r", *a, **kw):
        f = open(path, mode, *a, **kw)
        if Path(path).suffix in bad and "x" in mode:
            real = f.write

            class Full:
                def __enter__(self): return self
                def __exit__(self, *_): f.close()
                def write(self, data):
                    real(data[:1])
                    raise OSError("disk full")
            return Full()
        return f
    monkeypatch.setattr(storage, "open", opened, raising=False)
    return bad


def test_one_file_that_cannot_be_written_does_not_lose_the_other(tmp_path, full_for):
    full_for.add(".ARW")
    saved = save_photo(tmp_path, "a.JPG", b"jpeg", b"raw", "a.ARW")
    assert saved.raw is None and "disk full" in saved.problem and files_in(tmp_path) == {"a.JPG": b"jpeg"}
    full_for.clear()
    full_for.add(".JPG")
    with pytest.raises(SessionError, match="JPEG could not be saved: disk full. The RAW is saved as b.ARW"):
        save_photo(tmp_path, "b.JPG", b"jpeg", b"raw", "b.ARW")
    with pytest.raises(OSError, match="disk full"):
        save_photo(tmp_path, "c.JPG", b"jpeg")
    assert files_in(tmp_path) == {"a.JPG": b"jpeg", "b.ARW": b"raw"}


def test_parts_of_a_photo_are_saved_and_reported(tmp_path, full_for):
    full_for.add(".ARW")
    said = save_parts(tmp_path, [("a.ARW", b"r"), ("a.JPG", b"1"), ("a.JPG", b"2")])
    assert said == "a.ARW could not be saved: disk full. a.JPG is saved. a-1.JPG is saved."
    assert files_in(tmp_path) == {"a.JPG": b"1", "a-1.JPG": b"2"}


def test_a_sequence_saves_raw_beside_the_jpeg(make, tmp_path):
    s = make()
    s.change_settings({"format": "raw+jpeg"}).result(1)
    s.start_photos(None, 2)
    wait_until(lambda: s.sequence.state == "done")
    assert sorted(p.name for p in tmp_path.rglob("DSC*")) == ["DSC001-1.ARW", "DSC001-1.JPG", "DSC001.ARW", "DSC001.JPG"]
    assert [p["raw"] for p in s.snapshot()["sequence"]["photos"]] == [True, True]


def test_a_raw_that_cannot_be_saved_stops_the_sequence_and_keeps_the_jpeg(make, tmp_path, full_for):
    full_for.add(".ARW")
    s = make()
    s.change_settings({"format": "raw+jpeg"}).result(1)
    s.start_photos(None, 3)
    wait_until(lambda: s.sequence.state == "failed")
    assert s.sequence.message == "The RAW of photo 1 could not be saved: disk full. Its JPEG is saved."
    assert s.sequence.taken == 1 and [p.name for p in tmp_path.rglob("DSC*")] == ["DSC001.JPG"]


def test_a_raw_without_its_jpeg_is_saved_and_the_sequence_stops(make, tmp_path):
    from astro_rig.camera import IncompleteShot
    s = make()

    def shoot():
        raise IncompleteShot("the camera sent the RAW but not its JPEG", (("DSC7.ARW", b"raw"),))
    s.fc.shoot = shoot
    s.start_photos(None, 3)
    wait_until(lambda: s.sequence.state == "failed")
    assert s.sequence.message == ("Photo 1 of 3 failed: The camera sent the RAW but not its JPEG. DSC7.ARW is saved.")
    assert [p.read_bytes() for p in tmp_path.rglob("DSC*")] == [b"raw"]


def test_nothing_keeps_a_photo_with_its_raw_after_saving(make):
    s = make()
    s.change_settings({"format": "raw+jpeg"}).result(1)
    real, shots = s.fc.shoot, []

    class Shot(SimpleNamespace):             # a plain one takes no weak reference
        pass

    def shoot():
        assert not any(ref() for ref in shots)   # the one before is gone
        shot = Shot(**vars(real()))
        shots.append(weakref.ref(shot))
        return shot
    s.fc.shoot = shoot
    s.start_photos(None, 2)
    wait_until(lambda: s.sequence.state == "done")
    assert len(shots) == 2
    wait_until(lambda: not any(ref() for ref in shots), 1)
    assert s.snapshot()["camera"]["lens"]["focal_mm"] == 24.0


def test_raw_only_is_refused_before_the_first_photo(make):
    s = make()
    s.change_settings({"format": "raw"}).result(1)
    with pytest.raises(SessionError, match="RAW only"):
        s.start_photos(None, 1)
    assert "RAW \u002b JPEG or JPEG" in s.reasons()["shoot"] and s.reasons()["settings"] == ""


def test_a_sequence_that_does_not_fit_on_the_disk_is_refused(make, monkeypatch):
    s = make()
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(free=1.0e9))
    with pytest.raises(SessionError, match="23 photos can take 1.1 GB and 1.0 GB is free"):
        s.start_photos(None, 23)
    s.change_settings({"format": "raw+jpeg"}).result(1)
    with pytest.raises(SessionError, match="6 photos with RAW can take 1.1 GB"):
        s.start_photos(None, 6)
    assert s.sequence.state == "idle"
    s.start_photos(None, 5)
    wait_until(lambda: s.sequence.state == "done")


# -- alignment ------------------------------------------------------------------------------------------

def aligner(make, answers=(), **kw):
    """A session whose solver gives `answers` in turn, then only solved photos."""
    answers = iter(answers)
    fitted = []

    def fit(points):
        fitted.extend(points)
        return type("Model", (), {"error_deg": 0.12, "notes": ()})()
    s = make(solve=lambda jpeg, shot, cancel: next(answers, solved()), fit_model=fit, **kw)
    s.fitted = fitted
    return s


def points(s):
    return [p["state"] for p in s.snapshot()["alignment"]["points"]]


def test_alignment_needs_a_solver(make):
    s = make()
    assert s.snapshot()["reasons"]["align"] == "Star solving is not in this build yet."
    with pytest.raises(SessionError, match="Star solving"):
        s.start_alignment()


def test_alignment_runs_at_size_s_and_restores_it(make):
    s = aligner(make)
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "done")
    assert points(s) == ["solved"] * 5 and len(s.fitted) == 5
    assert s.fc.log[:1] == [{"size": "S"}] and s.fc.now["size"] == "L"
    assert s.snapshot()["alignment"]["error_deg"] == 0.12


def test_alignment_says_how_long_it_still_takes(make):
    s = aligner(make)
    real = s.alignment._take
    s.alignment._take = lambda p: (time.sleep(0.1), real(p))[1]
    s.start_alignment()
    seen = []
    wait_until(lambda: seen.append((s.alignment.view(), time.monotonic())) or not s.alignment.running)
    assert s.alignment.state == "done" and seen[-1][0]["left_s"] is None
    left = [v["left_s"] for v, _ in seen if v["left_s"] is not None]
    assert 100 < left[0] <= 5 * 28 + 12 and left[-1] <= 1                 # a guess first, then what the points really took


@pytest.mark.parametrize("own", ["raw+jpeg", "raw"])
def test_alignment_takes_jpeg_only_and_puts_the_file_type_back(make, own):
    s = aligner(make)
    s.change_settings({"format": own}).result(1)
    s.fc.log.clear()
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "done")
    sets = [x for x in s.fc.log if isinstance(x, dict)]
    assert sets == [{"format": "jpeg"}, {"size": "S"}, {"format": own, "size": "L"}]
    assert all(p.shot.raw is None for p in s.fitted)


def test_photos_that_do_not_solve_are_left_out_without_asking(make):
    bad = solved(False, "too few stars")
    s = aligner(make, [bad, solved(), bad])
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "done")
    first = s.snapshot()["alignment"]["points"][0]
    assert (first["state"], first["reason"]) == ("failed", "too few stars") and first["photo"]
    assert points(s) == ["failed", "solved", "failed", "solved", "solved"] and len(s.fitted) == 3


def test_the_mount_moves_on_while_a_photo_is_solved(make):
    s, go = aligner(make), threading.Event()
    s.alignment._solve = lambda jpeg, shot, cancel: go.wait(5) and solved()
    s.start_alignment()
    wait_until(lambda: points(s) == ["solving"] * 5)     # all photos are taken, none is solved
    assert s.fm.count("goto") == 5 and s.alignment.state == "running"
    go.set()
    wait_until(lambda: s.alignment.state == "done")
    assert len(s.fitted) == 5


def test_a_goto_that_fails_waits_then_retry_and_skip(make):
    s = aligner(make)
    s.fm.goto_error = "no answer"
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "waiting")
    s.alignment.answer("skip")
    wait_until(lambda: points(s)[1] == "failed" and s.alignment.state == "waiting")
    s.fm.goto_error = None
    s.alignment.answer("retry")
    wait_until(lambda: s.alignment.state == "done")
    assert points(s) == ["skipped", "solved", "solved", "solved", "solved"]


def test_the_lowest_photo_suits_the_lens_or_is_what_the_user_says(make):
    lows = []
    s = aligner(make, plan=lambda now, low: lows.append(low) or [(0, 60), (90, 60), (180, 60)])
    assert s.snapshot()["alignment"]["lowest_deg"] == 50
    for wanted in (None, 40.0, None):            # the lens is known after the first photo: 24 mm
        s.start_alignment(wanted)
        wait_until(lambda: s.alignment.state == "done")
    assert lows == [50, 40, 47] and s.snapshot()["alignment"]["lowest_deg"] == 47
    for wrong in (10, 70, float("nan")):
        with pytest.raises(SessionError, match="30 to 65"):
            s.start_alignment(wrong)
    assert [lowest_for(f) for f in (None, 0, 14, 20, 50, 400)] == [50, 50, 62, 52, 30, 30]
    with pytest.raises(SessionError):
        s.alignment.answer("retry")


def test_too_few_solved_points_is_a_failure(make):
    s = aligner(make, [solved(False, "cloud")] * 5)
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "failed")
    assert "3 are needed" in s.alignment.message and s.fc.now["size"] == "L"


def test_stop_cancels_a_running_alignment_and_restores_settings(make):
    s = aligner(make)
    s.fm.goto_waits = True
    s.start_alignment()
    wait_until(lambda: s.fm.count("goto"))
    assert "GoTo running" in s.snapshot()["reasons"]["jog"]
    assert s.stop().result(1) is True
    wait_until(lambda: s.alignment.state == "cancelled")
    assert s.fc.now["size"] == "L" and s.fm.count("goto") == 1


def test_stop_while_waiting_for_the_user_and_while_solving(make):
    s = aligner(make)
    s.fm.goto_error = "no answer"
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "waiting")
    s.stop()
    wait_until(lambda: s.alignment.state == "cancelled")
    s.fm.goto_error = None
    never = threading.Event()
    told = []                                     # the solver's own cancel event, so its program ends too
    s.alignment._solve = lambda jpeg, shot, cancel: told.append(cancel) or never.wait(3)
    s.start_alignment()
    wait_until(lambda: told)
    s.stop()
    wait_until(lambda: s.alignment.state == "cancelled", timeout=1)
    assert told[0].is_set()
    never.set()


def test_failed_goto_is_followed_by_a_confirmed_stop(make):
    s = aligner(make)
    s.fm.goto_error = "outside the altitude limits"
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "waiting")
    assert s.fm.log[-1] == "stop"
    assert "altitude limits" in s.snapshot()["alignment"]["points"][0]["reason"]


def test_settings_that_cannot_be_restored_are_reported(make):
    s = aligner(make)
    s.fm.goto_error = "no answer"
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "waiting")
    s.fc.refuse = "size"
    s.stop()
    wait_until(lambda: s.alignment.state == "cancelled")
    assert "could not be set back to size L" in s.snapshot()["alignment"]["settings_error"]


def test_connecting_the_mount_again_forgets_the_alignment(make):
    s = aligner(make)
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "done")
    s.mount.state = "lost"                       # a poll may bring it back first: that counts as new too
    s.connect("mount").result(2)
    assert s.alignment.state == "idle" and "new alignment" in s.alignment.message
    assert "confirm how the mount stood" in s.reasons()["jog"]


def test_site_is_saved_in_the_data_folder_only_and_time_needs_a_yes(tmp_path, make, caplog):
    s = make(place=Place(tmp_path / "site.json"))
    assert s.reasons()["align"] != "" and s.place.view()["site"] is None
    s.set_site(Site(12.345678, -45.678901, 7))
    assert Place(tmp_path / "site.json").site == Site(12.345678, -45.678901, 7)      # read again after a restart
    assert not Place(tmp_path / "site.json").time_ok                                 # but the time is asked every time
    assert s.place.missing() == "Confirm the time first."
    s.confirm_time()
    assert s.place.missing() == "" and "12.34" not in caplog.text and "45.67" not in caplog.text


@pytest.mark.parametrize("bad", [(91, 0, 0), (0, 181, 0), (0, 0, 99999), (float("nan"), 0, 0)])
def test_impossible_sites_are_refused(bad):
    with pytest.raises(SessionError):
        Site(*bad)


def test_unreadable_site_file_asks_again_and_the_simulated_site_is_fixed(tmp_path):
    (tmp_path / "site.json").write_text("{")
    place = Place(tmp_path / "site.json")
    assert place.site is None and "Enter it again" in place.problem
    with pytest.raises(SessionError, match="fixed"):
        Place(site=Site(40, 0)).change(Site(1, 2))


def test_a_new_site_needs_a_new_alignment(tmp_path, make):
    place = Place(tmp_path / "site.json")
    place.change(Site(1, 2))
    place.time_ok = True
    s = aligner(make, place=place)
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "done")
    s.set_site(Site(1, 2))
    assert s.alignment.state == "done"
    s.set_site(Site(1, 3))
    assert s.alignment.model is None and "site was changed" in s.alignment.message


def test_longest_exposure_without_trails():
    assert sharp_stars_s(20, 1.8) == pytest.approx(8.8, abs=0.1) and sharp_stars_s(200, 2.8) < 1.1
    assert sharp_stars_s(None, 2.8) is None


class FakeObjects:
    """The object sits at mount angles (50, 40); `off` is what each photo in turn shows."""

    def __init__(self, *off):
        self.off, self.aims = iter(off), []

    def listing(self, text, fitted):
        return [{"name": "M1", "why": ""}]

    def aim(self, name, fitted, now, seen):
        if name != "M1":
            raise SessionError("Too low now.")
        self.aims.append(seen)
        return 50.0, 40.0

    def off_centre(self, name, seen):
        return next(self.off)


def pointed(make, *off, answers=(), **kw):
    s = aligner(make, [solved()] * 5 + list(answers), objects=FakeObjects(*off), **kw)
    assert s.reasons()["object"] == "Align first."
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "done" and not s.reasons()["object"])
    return s


def test_centring_corrects_until_it_is_close_enough(make):
    s = pointed(make, 0.4, 0.05)
    s.start_centring("M1")
    assert s.reasons()["jog"] and s.reasons()["align"] and s.reasons()["shoot"]
    wait_until(lambda: not s.centring.running)
    view = s.snapshot()["centring"]
    assert view["state"] == "done" and view["centred"] and [p["off_deg"] for p in view["points"]] == [0.4, 0.05]
    assert s.parts.objects.aims[-2] is None and s.parts.objects.aims[-1] is s.centring.points[0].result
    assert s.fc.now["size"] == "L"


@pytest.mark.parametrize("off, state", [(0.3, "done"), (2.0, "failed")])
def test_a_check_photo_that_fails_when_it_was_near_does_not_spoil_the_way_there(make, off, state):
    s = pointed(make, off, answers=[solved(), solved(False, "cloud")])
    s.start_centring("M1")
    wait_until(lambda: not s.centring.running)
    view = s.snapshot()["centring"]
    assert view["state"] == state and not view["centred"]
    assert ("could not be solved" if state == "done" else "cloud") in view["message"]


def test_centring_takes_jpeg_only_and_puts_the_file_type_back(make):
    s = pointed(make, 0.05)
    s.change_settings({"format": "raw+jpeg"}).result(1)
    s.start_centring("M1")
    wait_until(lambda: not s.centring.running)
    assert s.centring.state == "done" and s.centring.points[0].result.shot.raw is None
    assert (s.fc.now["format"], s.fc.now["size"]) == ("raw+jpeg", "L")


def test_centring_gives_up_after_three_photos_and_says_how_far_it_is(make):
    s = pointed(make, 0.4, 0.3, 0.2, 0.0)
    s.start_centring("M1")
    wait_until(lambda: not s.centring.running)
    view = s.snapshot()["centring"]
    assert view["state"] == "done" and not view["centred"] and view["off_deg"] == 0.2 and len(view["points"]) == 3


def test_centring_failure_and_stop_end_the_run_and_restore_the_camera(make):
    s = pointed(make, 0.0, answers=[solved(False, "cloud")])
    s.start_centring("M1")
    wait_until(lambda: not s.centring.running)
    assert (s.centring.state, s.centring.message, s.fc.now["size"]) == ("failed", "cloud", "L")
    wait_until(lambda: not s.reasons()["object"])
    s.fm.goto_waits = True
    s.start_centring("M1")
    before = s.fm.count("goto")
    wait_until(lambda: s.fm.count("goto") > before - 1 and s.centring.points and s.centring.points[-1].state == "moving")
    s.stop()
    wait_until(lambda: s.centring.state == "cancelled", timeout=1)
    wait_until(lambda: s.fc.now["size"] == "L")


def test_every_centring_slew_asks_the_sun_check_with_the_model(make):
    asked = []
    s = pointed(make, 0.4, 0.05, sun_check=lambda now, az, alt, fitted: asked.append(fitted) or "")
    s.start_centring("M1")
    wait_until(lambda: not s.centring.running)
    assert asked == [None] * 5 + [s.alignment.model] * 2


# ---- from the review of the first two parts

def test_watchdog_survives_every_error_and_motion_needs_it(make, monkeypatch):
    s = make()
    monkeypatch.setattr(s, "_read_mount", lambda port: 1 / 0)
    s._going = True
    time.sleep(0.2)
    s._going = False
    monkeypatch.undo()
    assert s._watchdog.is_alive()
    s.hold(PAGE, 1, 1, 0, "slow")
    wait_until(lambda: s.fm.moving)
    wait_until(lambda: not s.fm.moving, timeout=HOLD_TIMEOUT_S + 0.5)       # and still does its work
    dead = threading.Thread(target=lambda: None)
    dead.start()
    dead.join()
    s._watchdog = dead
    with pytest.raises(SessionError, match="safety watch"):
        s.hold(PAGE, 2, 1, 0, "slow")
    wait_until(lambda: not s._stops_running)
    with pytest.raises(SessionError, match="safety watch"):
        s.goto(1, 1, threading.Event()).result(2)


def test_jump_during_a_goto_ends_the_connection_and_not_the_watchdog(make):
    class Jumps(FakeMount):
        def goto(self, az, alt, cancel):
            self.note, self.needs_reconnect = "the position jumped: check the cables, then connect again", True
            time.sleep(0.6)
            self.note, self.needs_reconnect = "", False
            raise SessionError("position jumped")
    s = make(mount=Jumps())
    with pytest.raises(SessionError):
        s.goto(10, 10, threading.Event()).result(3)
    assert s._watchdog.is_alive() and s.mount.state == "lost" and "check the cables" in s.mount.error


def test_a_short_loss_cancels_an_alignment_that_waits(make):
    s = aligner(make)
    s.fm.goto_error = "no answer"
    s.start_alignment()
    wait_until(lambda: s.alignment.state == "waiting")
    good, s.fm.status = s.fm.status, lambda: (_ for _ in ()).throw(OSError("gone"))
    s.mount.wake()
    wait_until(lambda: s.mount.state == "lost")
    s.fm.status = good
    s.mount.wake()
    wait_until(lambda: s.mount.state == "ready")
    wait_until(lambda: not s.alignment.running)
    assert "new alignment" in s.alignment.message and not s.fitted
    with pytest.raises(SessionError):
        s.alignment.answer("retry")


def test_connect_on_a_lost_link_opens_a_new_port_even_when_the_old_one_answers_again(make):
    s = make()
    good, s.fm.status = s.fm.status, lambda: (_ for _ in ()).throw(OSError("gone"))
    s.mount.wake()
    wait_until(lambda: s.mount.state == "lost")
    slow_stop = s.fm.stop

    def stop():
        s.fm.status = good                       # it answers again while the old link is being stopped
        s.mount.wake()
        time.sleep(0.2)
        return slow_stop()
    s.fm.stop = stop
    s.connect("mount").result(3)
    assert s.fm.count("close") == 1 and s.mount.state == "ready"


def test_a_failed_reconnect_shows_the_new_reason(make):
    s = make()
    s.fm.status = lambda: (_ for _ in ()).throw(OSError("gone"))
    s.mount.wake()
    wait_until(lambda: s.mount.error == "Gone.")
    s.mount._opener = lambda: (_ for _ in ()).throw(OSError("no hand control found"))
    with pytest.raises(SessionError):
        s.connect("mount").result(3)
    assert s.snapshot()["mount"]["error"] == "No hand control found."


def test_close_waits_for_the_photo_and_puts_the_shutter_back(make):
    s = make()
    s.fc.shutter_open.clear()
    s.start_photos("30", 3)
    assert s.fc.shooting.wait(2)
    threading.Timer(1.5, s.fc.shutter_open.set).start()
    s.close()
    assert s.fc.now["shutter"] == "2" and s.sequence.taken == 1 and s.fc.log[-1] == "close"


def test_close_gives_up_at_the_limit_and_says_what_stays_changed(make, monkeypatch, caplog):
    monkeypatch.setattr("astro_rig.session.session.CLOSE_WAIT_S", 0.2)
    s = make()
    s.fc.shutter_open.clear()
    s.start_photos("30", 1)
    assert s.fc.shooting.wait(2)
    threading.Timer(2.0, s.fc.shutter_open.set).start()
    s.close()
    assert "shutter" in caplog.text and "not set back" in caplog.text


def test_sun_warning_follows_site_and_time(make, tmp_path):
    height = [20.0]
    s = make(place=Place(tmp_path / "site.json"), sun_alt=lambda site, when: height[0])
    assert s.snapshot()["sun"] == "unknown"
    s.set_site(Site(1, 2))
    time.sleep(0.05)
    assert s.snapshot()["sun"] == "unknown"      # the time is not confirmed yet
    s.confirm_time()
    wait_until(lambda: s.snapshot()["sun"] == "up")
    height[0] = -5.0
    s.confirm_time()
    wait_until(lambda: s.snapshot()["sun"] == "down")


def test_the_photo_folder_shown_is_where_the_files_are(make):
    s = make()
    before = s.sequence.view()["folder"]
    s.start_photos(None, 1)
    wait_until(lambda: s.sequence.state == "done")
    view = s.sequence.view()
    assert (Path(view["folder"]) / view["photos"][0]["name"]).exists() and before == view["folder"]


def test_simulated_runs_have_their_own_folder_and_say_so(monkeypatch, capsys):
    from astro_rig import cli, web
    seen = {}
    monkeypatch.setattr("astro_rig.session.compose.installed_parts", lambda sim, data: seen.setdefault(sim, data))
    monkeypatch.setattr("astro_rig.session.compose.build_session", lambda parts, data: None)
    monkeypatch.setattr(web, "serve", lambda *a: 0)
    assert cli.main(["serve", "--sim"]) == cli.main(["serve"]) == 0
    assert seen[True].name == "astro-rig-simulated" and seen[False].name == "astro-rig"


# ---- the mount is lost while a finished run is only putting the camera size back

class SlowRestore(FakeCamera):
    def __init__(self):
        super().__init__()
        self.restoring, self.go_on = threading.Event(), threading.Event()
        self.go_on.set()

    def apply(self, changes):
        if changes.get("size") == "L":
            self.restoring.set()
            self.go_on.wait(5)
        return super().apply(changes)


def lose_and_recover(s):
    good, s.fm.status = s.fm.status, lambda: (_ for _ in ()).throw(OSError("gone"))
    s.mount.wake()
    wait_until(lambda: s.mount.state == "lost")
    s.fm.status = good
    s.mount.wake()
    wait_until(lambda: s.mount.state == "ready")


def test_loss_during_the_restore_after_an_alignment_drops_the_model(make):
    camera = SlowRestore()
    camera.go_on.clear()
    s = aligner(make, camera=camera, objects=FakeObjects())
    s.start_alignment()
    assert camera.restoring.wait(3) and s.alignment.model is not None
    lose_and_recover(s)
    camera.go_on.set()
    wait_until(lambda: not s.alignment.busy)
    s.confirm_level()
    assert s.alignment.model is None and s.alignment.state == "cancelled" and "new alignment" in s.alignment.message
    assert s.reasons()["object"] == "Align first." and camera.now["size"] == "L"


def test_loss_during_the_restore_after_centring_drops_the_result(make):
    camera = SlowRestore()
    s = pointed(make, 0.05, camera=camera)
    camera.restoring.clear()
    camera.go_on.clear()
    s.start_centring("M1")
    assert camera.restoring.wait(3) and s.centring.points
    lose_and_recover(s)
    camera.go_on.set()
    wait_until(lambda: not s.centring.busy)
    view = s.snapshot()["centring"]
    assert view["state"] == "cancelled" and view["off_deg"] is None and "new alignment" in view["message"]
    assert s.alignment.model is None


# ---- both motors at once

@pytest.mark.parametrize("az,alt", [(1, 1), (-1, -1), (1, -1), (-1, 1)])
def test_diagonal_reaches_the_mount_as_one_move(make, az, alt):
    s = make()
    s.hold(PAGE, 1, az, alt, "slow")
    wait_until(lambda: s.fm.moving)
    assert [x for x in s.fm.log if x[0] == "jog"] == [("jog", az, alt, "slow")]
    assert s.snapshot()["mount"]["held"] == {"az": az, "alt": alt}
    s.held(PAGE, 1)
    wait_until(lambda: ("keep_alive", "press1") in s.fm.log)
    assert s.release(PAGE).result(1) is True


@pytest.mark.parametrize("bad", [(0, 0, "slow"), (2, 0, "slow"), (True, 0, "slow"), (1.0, 0, "slow"), ("1", 0, "slow"),
                                 (None, 1, "slow"), (1, 0, "faster"), (1, 0, None)])
def test_unknown_moves_are_refused(make, bad):
    s = make()
    with pytest.raises(SessionError, match="Unknown direction"):
        s.hold(PAGE, 1, *bad)
    assert not s.fm.count("jog")


def test_change_of_direction_waits_for_the_stop_and_a_release_cancels_it(make):
    s = make()
    for let_go in (False, True):
        s.fm.log.clear()
        s.hold(PAGE, 1, 0, 1, "slow")
        wait_until(lambda: s.fm.count("jog") == 1)
        s.fm.stop_gate.clear()
        s.release(PAGE)
        s.hold(PAGE, 2, 1, 1, "slow")
        time.sleep(0.1)
        assert s.fm.count("jog") == 1                # the first stop is not confirmed yet
        if let_go:
            s.release(PAGE)
        s.fm.stop_gate.set()
        if let_go:
            wait_until(lambda: not s._stops_running)
            time.sleep(0.1)
            assert s.fm.count("jog") == 1 and not s.fm.moving
        else:
            wait_until(lambda: s.fm.count("jog") == 2)
            assert s.fm.log.index("stop") < s.fm.log.index(("jog", 1, 1, "slow"))
            s.release(PAGE).result(1)
