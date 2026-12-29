"""Fakes that fit session/ports.py, just enough for the session and web tests. No hardware."""
import io
import threading
import time
from types import SimpleNamespace

from PIL import Image

from astro_rig.session.place import Place, Site
from astro_rig.session.session import Parts, Session
from astro_rig.session.worker import SessionError


def wait_until(check, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.005)
    raise AssertionError("timed out waiting")


def jpeg(size=(60, 40)):
    out = io.BytesIO()
    Image.new("RGB", size, "navy").save(out, "JPEG")
    return out.getvalue()


class FakeMount:
    """Logs calls. `gate` cleared = status() hangs like a slow serial line."""

    def __init__(self):
        self.log, self.threads = [], set()
        self.az, self.alt, self.moving, self.note = 0.0, 0.0, False, ""
        self.stop_ok, self.stop_unconfirmed = True, False
        self.needs_reconnect = False
        self.gate = threading.Event()
        self.gate.set()
        self.stop_gate = threading.Event()       # cleared = a stop takes until it is set
        self.stop_gate.set()
        self.in_status = threading.Event()
        self.goto_error = ""
        self.goto_waits = False
        self.on_stop_unconfirmed = None

    def status(self):
        self.threads.add(threading.get_ident())
        self.in_status.set()
        self.gate.wait(5)
        return SimpleNamespace(az_deg=self.az, alt_deg=self.alt, cable_travel_deg=0.0,
                               needs_reconnect=self.needs_reconnect, moving=self.moving, link="fake",
                               activity="jog" if self.moving else "idle",
                               firmware={"AZM": "5.20"}, stop_unconfirmed=self.stop_unconfirmed, note=self.note,
                               off_deg=None, off_kind="")

    def jog(self, az, alt, speed):
        self.threads.add(threading.get_ident())
        self.log.append(("jog", az, alt, speed))
        self.moving = True
        return f"press{self.count('jog')}"

    def keep_alive(self, press=None):
        self.log.append(("keep_alive", press))

    def goto(self, az_deg, alt_deg, cancel):
        self.log.append(("goto", az_deg, alt_deg))
        if self.goto_error:
            raise SessionError(self.goto_error)
        if self.goto_waits:
            cancel.wait(5)
            raise SessionError("cancelled")
        self.az, self.alt = az_deg, alt_deg

    def stop(self):
        self.log.append("stop")
        self.stop_gate.wait(5)
        self.moving = False
        return self.stop_ok

    def close(self):
        self.log.append("close")

    def count(self, what):
        return sum(1 for x in self.log if x == what or x[0] == what)


class FakeCamera:
    def __init__(self):
        self.now = {"shutter": "2", "iso": "1600", "fnumber": "2.8", "wb": "auto", "focus": "mf", "size": "L",
                    "format": "jpeg", "quality": "fine"}
        self.log, self.shots = [], 0
        self.shoot_error = ""
        self.shutter_open = threading.Event()
        self.shutter_open.set()
        self.shooting = threading.Event()
        self.refuse = None             # setting that apply() fails on

    def status(self):
        return {"model": "Fake", "mode": "M", "battery_pct": 78, "focus": "mf", "busy": False}

    def settings(self):
        return dict(self.now)

    def choices(self):
        return {"shutter": ["1/250", "2", "30"], "iso": ["auto", "1600"], "fnumber": ["2.8", "4"],
                "wb": ["auto", "daylight"], "focus": ["mf", "af-s"], "size": ["L", "M", "S"],
                "format": ["raw", "raw+jpeg", "jpeg"], "quality": ["extra fine", "fine", "standard"]}

    def apply(self, changes):
        self.log.append(dict(changes))
        for key, value in changes.items():
            if key == self.refuse:
                raise SessionError(f"{key} is locked by the camera")
            self.now[key] = value
        return dict(self.now)

    def live_frame(self):
        self.log.append("live")
        return jpeg()

    def shoot(self):
        self.shooting.set()
        self.shutter_open.wait(5)
        self.shooting.clear()
        if self.shoot_error:
            raise SessionError(self.shoot_error)
        self.shots += 1
        self.log.append("shoot")
        raw = b"raw" if self.now["format"] == "raw+jpeg" else None
        return SimpleNamespace(jpeg=jpeg(), name="DSC001.JPG", lens="Fake 24-70mm", focal_mm=24.0, fnumber=2.8,
                               exposure_s=2.0, iso=1600, taken_at=None, raw=raw, raw_name=raw and "DSC001.ARW")

    def close(self):
        self.log.append("close")


class FakeSetups:
    def __init__(self):
        self.files = {}

    def list(self):
        return sorted(self.files)

    def load(self, name):
        return dict(self.files[name])

    def save(self, name, settings, overwrite=False):
        self.files[name] = dict(settings)


class FakeStack:
    """Fits StackPort. `gate` cleared = the next step hangs like heavy work; `bad` are the photos it leaves out."""

    def __init__(self, bad=(), unusable=()):
        self.log, self.bad, self.choices, self.seen, self.solutions = [], set(bad), {}, [], {}
        self.solve, self.paths = None, []        # solve is given by the session
        self.gate, self.working = threading.Event(), threading.Event()
        self.gate.set()
        self.unusable, self.finish_waits = set(unusable), False
        self.add_error = self.finish_error = self.save_error = self.note = ""

    def _work(self, *what):
        self.log.append(what)
        self.working.set()
        self.gate.wait(5)

    def add(self, key, path, cancel):
        self._work("add", key)
        if self.add_error:
            raise ValueError(self.add_error)
        assert path.exists()
        self.seen.append(key)
        self.paths.append(path)
        if not any(self.solutions.values()):     # only the first good photo
            self.solutions[key] = self.solve(path, cancel)

    def solution(self, key):
        return self.solutions.get(key)

    @property
    def reference_solution(self):
        return next(filter(None, self.solutions.values()), None)

    def choose(self, key, use, cancel=None):
        self._work("choose", key, use)
        self.choices[key] = use

    def verdicts(self):
        out = {}
        for key in self.seen:
            use = self.choices.get(key)
            used = key not in self.unusable and (key not in self.bad if use is None else use)
            out[key] = SimpleNamespace(used=used, reason="" if used else "Clouds." if use is None else "You left it out.",
                                       quality=None, usable=key not in self.unusable)
        return out

    @property
    def reference(self):
        return next((k for k, v in self.verdicts().items() if v.used), None)

    def finish(self, cancel):
        self._work("finish")
        if self.finish_waits:
            cancel.wait(5)
            self.log.append(("finish ended", cancel.is_set()))
        if self.finish_error:
            raise ValueError(self.finish_error)

    def picture(self):
        return jpeg((90, 60)) if self.reference else None

    def save(self, folder, stem):
        if self.save_error:
            raise OSError(self.save_error)
        self.log.append(("save", stem))
        n = sum(x[0] == "save" for x in self.log)
        path = folder / f"{stem}-{n}.jpg"
        path.write_bytes(jpeg())
        return [path]


def solved(ok=True, reason="", code="no_match"):
    return SimpleNamespace(ok=ok, reason=reason, code="" if ok else code, ra_deg=1.0, dec_deg=2.0, rotation_deg=0.0, width_deg=20.0,
                           solution="where it looked" if ok else None)


def make_session(tmp_path, mount=None, camera=None, connect=True, level=True, **parts):
    """A session on fakes; .fm and .fc are the fake devices."""
    mount, camera = mount or FakeMount(), camera or FakeCamera()

    def open_mount(on_stop_unconfirmed):
        mount.on_stop_unconfirmed = on_stop_unconfirmed
        return mount
    parts.setdefault("setups", FakeSetups())
    parts.setdefault("settle_s", 0.0)
    parts.setdefault("plan", lambda now, low: [(270, 35), (0, 35), (90, 35), (180, 35), (180, 60)])
    parts.setdefault("place", Place(site=Site(40.0, 0.0)))
    parts.setdefault("sun_check", lambda *way: "")
    s = Session(Parts(open_mount, lambda: camera, simulated=True, **parts), tmp_path)
    s.fm, s.fc = mount, camera
    if connect:
        s.connect("mount").result(3)
        s.connect("camera").result(3)
        if level:
            s.confirm_level()
    return s
