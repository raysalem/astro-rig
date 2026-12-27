"""The queue and following together: each target is followed while its photos are taken, and never longer."""
import dataclasses
import threading
import time
from types import SimpleNamespace

import pytest
from fake_ports import FakeMount, make_session, solved, wait_until
from test_queue import Model, Objects, ended, gotos, rows
from test_sim_alignment import ideal  # noqa: F401 (a fixture)

from astro_rig.mount import MountError, MountStopped
from astro_rig.session import session as session_module
from astro_rig.session.queue import exposure_s
from astro_rig.session.worker import SessionError


class Mount(FakeMount):
    """Can follow; `fault` ends that with an error of the mount."""

    def __init__(self):
        super().__init__()
        self.tracking, self.fault, self._stopped = False, "", threading.Event()
        self.refuse = ""

    def status(self):
        s = super().status()
        if self.tracking:
            s.activity, s.off_deg, s.off_kind = "track", 0.001, "track"
        return s

    def goto(self, *a):
        assert not self.tracking, "a GoTo while the mount still follows"
        super().goto(*a)

    def track(self, path, cancel):
        self.log.append(("track", self.az))
        if self.refuse:
            raise MountError(self.refuse)
        self._stopped.clear()
        self.tracking = True
        try:
            while not (cancel.wait(0.01) or self._stopped.is_set()):
                path(0.0)
                if self.fault:
                    fault, self.fault = self.fault, ""
                    raise MountError(fault)
            time.sleep(0.1)                      # the motors take a moment to stand still
            raise MountStopped("stopped")
        finally:
            self.tracking = False
            self.log.append("track ended")

    def stop(self):
        self._stopped.set()
        return super().stop()


@pytest.fixture
def make(tmp_path):
    made = []

    def build(**kw):
        follow = lambda now, fitted: SimpleNamespace(path=lambda s: (now.az_deg, now.alt_deg), sharp_s=lambda: 9.0)
        s = make_session(tmp_path, mount=Mount(), solve=lambda *a, **k: solved(), fit_model=lambda pts: Model(),
                         objects=Objects(), follow=follow, **kw)
        made.append(s)
        shoot = s.fc.shoot

        def slow():
            time.sleep(0.01)
            if s.sequence.running:
                s.followed.append(s.fm.tracking)
            return shoot()
        s.fc.shoot, s.followed = slow, []
        if kw.get("calibrate"):
            s.calibration.state, s._camera_on = "done", True
        s.start_alignment()
        wait_until(lambda: s.alignment.state == "done" and not s.reasons()["align"])
        return s
    yield build
    for s in made:
        s.close()


def fill(s, first=0.01):
    s.add_target("M1", first, None)
    s.add_target("Vega", 0.01, None)


def shooting(s, photos=1):
    wait_until(lambda: s.sequence.running and s.sequence.taken >= photos)


def tracks(s):
    return [x[1] for x in s.fm.log if x[0] == "track"]


def still(s):
    assert not s.following.running and not s.fm.tracking


def test_every_photo_is_taken_while_the_mount_follows_that_target(make):
    s = make()
    fill(s)
    s.start_queue()
    shooting(s)
    assert s.snapshot()["following"]["state"] == "running" and s.snapshot()["following"]["name"] == "M1"
    ended(s)
    assert rows(s) == [("M1", "done"), ("Vega", "done")]
    assert tracks(s) == gotos(s) == [50.0, 70.0] and len(s.followed) > 4 and all(s.followed)
    still(s)                                                      # nothing turns after the last target
    assert not s.reasons()["follow"]


def test_stop_ends_the_queue_and_following(make):
    s = make()
    fill(s, 5)
    s.start_queue()
    shooting(s)
    assert s.stop("STOP was pressed.").result(3) is True
    ended(s)
    assert s.queue.state == "cancelled" and rows(s) == [("M1", "waiting"), ("Vega", "waiting")] and tracks(s) == [50.0]
    still(s)


def test_stop_following_is_a_stop_of_the_queue(make):
    s = make()
    fill(s, 5)
    s.start_queue()
    shooting(s)
    assert s.reasons()["follow"].startswith("The queue is running")
    s.stop_following()
    ended(s)
    assert s.queue.state == "cancelled" and gotos(s) == [50.0]
    still(s)


def test_skip_ends_following_and_goes_on(make):
    s = make()
    fill(s, 5)
    s.start_queue()
    shooting(s)
    s.skip_target()
    ended(s)
    assert rows(s) == [("M1", "skipped"), ("Vega", "done")] and tracks(s) == [50.0, 70.0]
    still(s)


@pytest.mark.parametrize("why", ["stopped at the altitude ceiling 80 degrees", "this is too close to straight overhead to follow",
                                 "stopped at the cable limit, 270 degrees from the start"])
def test_a_limit_costs_only_its_own_target(make, why):
    s = make()
    fill(s, 5)
    s.start_queue()
    shooting(s)
    s.fm.fault = why
    ended(s)
    m1, vega = s.snapshot()["queue"]["targets"]
    assert (m1["state"], vega["state"]) == ("failed", "done") and why[10:] in m1["reason"] and m1["taken"] >= 1
    still(s)


@pytest.mark.parametrize("why", ["the mount did not answer", "the mount is 1.2 degrees from where it should be"])
def test_any_other_end_of_following_ends_the_queue_and_keeps_the_list(make, why):
    s = make()
    fill(s, 5)
    s.start_queue()
    shooting(s)
    s.fm.fault = why
    ended(s)
    assert s.queue.state == "failed" and why[4:] in s.queue.message
    assert rows(s) == [("M1", "waiting"), ("Vega", "waiting")] and gotos(s) == [50.0]
    assert not s.sequence.running and s.queue.targets[0].spent_s > 0
    still(s)


@pytest.mark.parametrize("why,after", [("the mount did not answer", ["waiting", "waiting"]),
                                       ("stopped at the altitude ceiling 80 degrees", ["failed", "done"])])
def test_following_that_ends_during_the_last_photo_counts_too(make, why, after):
    s = make()
    fill(s, 0.005)
    opened, release, shoot = threading.Event(), threading.Event(), s.fc.shoot

    def long_photo():
        if s.sequence.running and not opened.is_set():
            opened.set()
            release.wait(10)
        return shoot()
    s.fc.shoot = long_photo
    s.start_queue()
    assert opened.wait(10)
    time.sleep(0.4)                                               # the target's time is over now
    s.fm.fault = why
    wait_until(lambda: not s.following.running)
    release.set()
    ended(s)
    assert [state for _, state in rows(s)] == after
    assert gotos(s) == ([50.0] if after[0] == "waiting" else [50.0, 70.0])
    still(s)


@pytest.mark.parametrize("lose", [lambda s: setattr(s, "_camera_on", False), lambda s: setattr(s.calibration, "state", "idle")])
def test_the_gates_hold_between_targets_too(make, lose):
    s = make(calibrate=True)
    fill(s, 0.02)
    s.start_queue()
    shooting(s)
    lose(s)
    ended(s)
    assert s.queue.state == "failed" and gotos(s) == [50.0] and rows(s)[1] == ("Vega", "waiting")
    still(s)


def test_a_limit_with_a_stop_that_was_not_confirmed_ends_the_queue(make):
    s = make()
    fill(s, 5)
    s.start_queue()
    shooting(s)
    s.fm.stop_ok = False
    s.fm.fault = "stopped at the altitude ceiling 80 degrees"
    ended(s)
    assert [state for _, state in rows(s)] == ["waiting", "waiting"] and gotos(s) == [50.0]
    s.fm.stop_ok = True


def test_following_that_cannot_start_takes_no_photos(make):
    s = make()
    fill(s, 5)
    s.fm.refuse = "the safety watch is not running: connect again"
    s.start_queue()
    ended(s)
    assert s.queue.state == "failed" and "safety watch" in s.queue.message and s.sequence.state == "idle"


def test_the_sun_coming_too_close_costs_only_its_own_target(make, monkeypatch):
    monkeypatch.setattr(session_module, "SUN_AGAIN_S", 0.2)
    s = make()
    fill(s, 5)
    s.start_queue()
    shooting(s)
    s.parts = dataclasses.replace(s.parts, sun_check=lambda now, az, alt, fitted: "Too near the Sun." if az == 50.0 else "")
    ended(s)
    assert rows(s) == [("M1", "failed"), ("Vega", "done")]
    assert s.snapshot()["queue"]["targets"][0]["reason"] == "Too near the Sun."


def test_a_closed_page_ends_nothing_but_holds_back_the_next_move(make):
    s = make()
    fill(s, 0.02)
    s.start_queue()
    shooting(s)
    s.set_page_open(False)
    s.page_gone()                                                 # as the server does
    taken = s.sequence.taken
    assert s.following.running
    wait_until(lambda: s.sequence.taken > taken + 2 or rows(s)[0][1] == "done")
    wait_until(lambda: rows(s)[0] == ("M1", "done"))
    time.sleep(0.3)
    assert gotos(s) == [50.0] and s.snapshot()["queue"]["waits_for_page"] and all(s.followed)
    still(s)
    s.set_page_open(True)
    ended(s)
    assert rows(s)[1] == ("Vega", "done") and gotos(s) == [50.0, 70.0]


def test_the_queue_needs_calibration_the_camera_on_and_a_jpeg(make):
    s = make(calibrate=True)
    fill(s)
    assert not s.reasons()["queue"]
    s._camera_on = False
    assert "Attach the camera" in s.reasons()["queue"]
    s.calibration.state = "idle"
    assert "Calibrate" in s.reasons()["queue"]
    s.calibration.state, s._camera_on = "done", True
    s.change_settings({"format": "raw"}).result(3)
    assert "RAW only" in s.reasons()["queue"]
    with pytest.raises(SessionError, match="RAW only"):
        s.start_queue()


def test_raw_files_go_into_the_folder_of_the_target(make, tmp_path):
    s = make()
    s.change_settings({"format": "raw+jpeg"}).result(3)
    s.add_target("M42", 0.005, None)
    s.start_queue()
    ended(s)
    assert rows(s) == [("M42", "done")] and s.fc.now["format"] == "raw+jpeg"
    names = lambda kind: sorted(p.stem for p in (tmp_path / "photos").glob(f"*/M42/*.{kind}"))
    assert names("JPG") == names("ARW") and names("JPG") and not list((tmp_path / "photos").glob("*/*.ARW"))


def test_a_full_disk_is_found_before_the_mount_moves(make, monkeypatch):
    s = make()
    fill(s, 60)
    monkeypatch.setattr("astro_rig.session.storage.shutil.disk_usage", lambda _p: SimpleNamespace(free=5e9))
    s.start_queue()
    ended(s)
    assert s.queue.state == "failed" and "Not enough room" in s.queue.message and gotos(s) == []
    assert rows(s) == [("M1", "waiting"), ("Vega", "waiting")]


def test_exposure_texts():
    assert [exposure_s(t) for t in ("1/250", "0.5", "30", None, "bulb")] == [0.004, 0.5, 30.0, 0.0, 0.0]


def test_two_targets_on_the_simulated_mount(ideal):  # noqa: F811
    s = ideal
    s.stop().result(5)
    wait_until(lambda: not s.reasons()["object"], 5)
    for name in ("Regulus", "M44"):
        s.add_target(name, 0.05, None)
    seen = set()
    s.start_queue()
    until = time.monotonic() + 90
    while s.queue.running and time.monotonic() < until:
        if s.sequence.running and s.sequence.taken:
            seen.add((s.sequence.running, s.mount.port.status().activity, s.following.name))
        time.sleep(0.05)
    assert [r for r in rows(s)] == [("Regulus", "done"), ("M44", "done")], s.queue.message
    assert {("track", "Regulus"), ("track", "M44")} <= {(a, n) for _, a, n in seen}
    wait_until(lambda: s.mount.port.status().activity == "idle", 5)
    assert not s.following.running and not s.mount.port.status().moving
