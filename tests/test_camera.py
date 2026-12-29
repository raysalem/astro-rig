"""astro_rig.camera: parsing, setting text, the WPD transfer logic and SonyCamera against a fake body."""
import io
import struct
import threading

import pytest
from PIL import Image

from astro_rig.camera import CameraError, IncompleteShot, SonyCamera, read_shot, ptp, values, wpd
from camera_guard import no_hardware  # noqa: F401  (autouse)

U8, U16, U32, I8 = 0x2, 0x4, 0x6, 0x1
FMT = {I8: "b", U8: "B", U16: "H", U32: "I"}


def ptp_str(s: str) -> bytes:
    return bytes([len(s) + 1]) + (s + "\x00").encode("utf-16-le") if s else b"\x00"


def prop(code, dt, current, enabled=1, choices=None, second=None) -> bytes:
    f = FMT[dt]
    out = struct.pack(f"<HHBB{f}{f}", code, dt, 1, enabled, 0, current)
    if choices is None:
        return out + b"\x00"
    out += b"\x02"
    for values_ in (choices, second):
        if values_ is not None:
            out += struct.pack(f"<H{len(values_)}{f}", len(values_), *values_)
    return out


def object_info(name: str, size: int, fmt: int = 0x3801) -> bytes:
    return struct.pack("<IHHIHIIIIIIIHII", 0x10001, fmt, 0, size, 0, 0, 0, 0, 0, 0, 24, 0, 0, 0, 0) + ptp_str(name)


def jpeg_with_exif(tags: dict) -> bytes:
    exif = Image.Exif()
    exif.get_ifd(0x8769).update(tags)
    out = io.BytesIO()
    Image.new("L", (16, 8)).save(out, "JPEG", exif=exif)
    return out.getvalue()


class FakeBody:
    """Transport stand-in. Answers OK to every write, like the real body; applies it only if `obeys`."""

    def __init__(self):
        self.props = {      # code: [type, current, enabled, choices]
            0x500A: [U16, 0x8005, 1, [1, 2, 0x8004, 0x8005, 0x8006]],
            0xD21E: [U32, 0xFFFFFF, 1, [0xFFFFFF, 100, 1600, 0x01000064]],
            0xD20D: [U32, 0x100FA, 1, [0, 1 << 16 | 250, 20 << 16 | 10]],
            0x5007: [U16, 280, 1, [280, 400]],
            0x5005: [U16, 2, 1, [2, 4, 6, 0x8001]],
            0xD203: [U8, 1, 1, [1, 2, 3]],
            0xD253: [U8, 3, 1, [1, 2, 3]],
            0xD252: [U8, 2, 1, [1, 2, 3]],
            0x500E: [U32, 1, 2, None],
            0xD218: [I8, 98, 2, None],
            0xD215: [U16, 0, 2, None],
            0xD213: [U8, 1, 2, None],
        }
        self.obeys, self.fires, self.locked_reads = True, True, 0
        self.writes, self.closed = [], False
        self.live = (ptp.RC_OK, b"\x88\x00head" + b"\xff\xd8\xffframe\xff\xd9")
        self.photo = jpeg_with_exif({})

    def read(self, op, *params):
        if op == ptp.OC_SONY_GET_ALL_EXT_PROPS:
            locked = self.locked_reads > 0
            self.locked_reads -= 1
            blob = struct.pack("<Q", len(self.props))
            for code, (dt, cur, enabled, choices) in self.props.items():
                blob += prop(code, dt, cur, 2 if locked else enabled, choices)
            return ptp.RC_OK, blob
        if op == ptp.OC_GET_OBJECT_INFO:
            return ptp.RC_OK, object_info("DSC00001.JPG", len(self.photo))
        if op == ptp.OC_GET_OBJECT and params == (ptp.LIVE_HANDLE,):
            return self.live
        if op == ptp.OC_GET_OBJECT:
            self.props[0xD215][1] = 0
            return ptp.RC_OK, self.photo
        if op == ptp.OC_GET_DEVICE_INFO:
            info = struct.pack("<HIH", 100, 6, 100) + ptp_str("") + struct.pack("<H", 0)
            info += struct.pack("<IH", 1, 0x1001) + struct.pack("<I", 0) * 4
            return ptp.RC_OK, info + ptp_str("Sony Corporation") + ptp_str("ILCE-7RM4")
        return ptp.RC_OK, b"\x2c\x01"

    def write(self, op, payload, *params):
        self.writes.append((op, params[0], payload))
        if op == ptp.OC_SONY_SET_EXT_PROP and params[0] in self.props and self.obeys:
            dt = self.props[params[0]][0]
            assert len(payload) == struct.calcsize(FMT[dt])
            self.props[params[0]][1] = struct.unpack("<" + FMT[dt], payload)[0]
        if op == ptp.OC_SONY_CONTROL_DEVICE and params[0] == ptp.DPC_SHUTTER_FULL and payload == b"\x02\x00":
            if self.fires:
                self.props[0xD215][1] = 0x8001
        return ptp.RC_OK

    def note(self, _s):
        pass

    def close(self):
        self.closed = True

    def sets(self):
        return [code for op, code, _ in self.writes if op == ptp.OC_SONY_SET_EXT_PROP and code != 0xD25A]


@pytest.fixture
def body():
    return FakeBody()


@pytest.fixture
def camera(body):
    cam = SonyCamera(transport=body)
    cam.wait_s = 0.2
    yield cam


# ---- parsing and text ----------------------------------------------------

def test_parse_descs_keeps_the_offered_list():
    blob = struct.pack("<Q", 4)
    blob += prop(0x5005, U16, 2, choices=[2, 4, 6], second=[2, 4])     # newer bodies: a second list
    blob += prop(0x500A, U16, 1, choices=[1, 2])                       # then a code, not a list
    blob += prop(0xD215, U16, 7)
    blob += struct.pack("<HHBB", 0xD25A, I8, 1, 1) + b"\x00\x01" + b"\x01\x00\x01\x01"   # range form
    d = ptp.parse_sony_descs(blob)
    assert d[0x5005].choices == (2, 4) and d[0x500A].choices == (1, 2)
    assert d[0xD215] == ptp.PropDesc(U16, 1, 7) and d[0xD25A].current == 1 and d[0xD25A].choices == ()


def test_truncated_blob_raises():
    with pytest.raises(CameraError):
        ptp.parse_sony_descs(struct.pack("<Q", 1) + struct.pack("<HHBB", 0xD215, U32, 1, 1) + b"\x00\x00")


@pytest.mark.parametrize("name, text, code", [
    ("iso", "auto", 0xFFFFFF), ("iso", "800", 800), ("shutter", "1/250", 0x100FA), ("shutter", "2", 20 << 16 | 10),
    ("shutter", "0.5", 5 << 16 | 10), ("shutter", "1/10", 1 << 16 | 10), ("shutter", "30", 300 << 16 | 10),
    ("fnumber", "2.8", 280), ("fnumber", "4", 400), ("wb", "tungsten", 6), ("focus", "af-a", 0x8005),
    ("size", "L", 1), ("size", "S", 3), ("format", "raw", 1), ("format", "raw+jpeg", 2), ("format", "jpeg", 3),
    ("quality", "extra fine", 1), ("quality", "standard", 3)])
def test_text_and_code_go_both_ways(name, text, code):
    assert values.code_for(name, text) == code and values.text_for(name, code) == text


@pytest.mark.parametrize("name, text", [
    ("iso", "7"), ("shutter", "1/0"), ("shutter", "x"), ("shutter", "0.25"), ("shutter", "31"), ("shutter", "inf"),
    ("fnumber", "inf"), ("fnumber", "nan"), ("fnumber", "0"), ("wb", "purple"), ("focus", "manual?"),
    ("size", "XL"), ("zoom", "2")])
def test_bad_text_never_reaches_the_camera(camera, body, name, text):
    with pytest.raises(CameraError, match=name):
        camera.apply({"iso": "100", name: text} if name != "iso" else {name: text})
    assert body.sets() == []


# ---- settings -----------------------------------------------------------

def test_settings_and_choices_are_text(camera):
    assert camera.settings() == {"focus": "af-a", "iso": "auto", "shutter": "1/250", "fnumber": "2.8",
                                 "wb": "auto", "format": "jpeg", "quality": "fine", "size": "L"}
    assert camera.choices() == {"focus": ["mf", "af-s", "af-c", "af-a"], "iso": ["auto", "100", "1600"],
                                "shutter": ["1/250", "2"], "fnumber": ["2.8", "4"],
                                "wb": ["auto", "daylight", "tungsten"], "size": ["L", "M", "S"],
                                "format": ["raw", "raw+jpeg", "jpeg"], "quality": ["extra fine", "fine", "standard"]}


def test_a_value_without_text_is_left_out(camera, body):
    body.props[0xD20D][1] = 0                                          # bulb
    del body.props[0xD203]
    assert set(camera.settings()) == {"focus", "iso", "fnumber", "wb", "format", "quality"}
    assert camera.choices()["size"] == []


def test_apply_writes_every_setting_and_reads_back(camera, body):
    want = {"size": "S", "wb": "daylight", "fnumber": "4", "shutter": "2", "iso": "1600", "focus": "mf",
            "quality": "extra fine", "format": "raw+jpeg"}
    assert camera.apply(want) == want
    assert body.sets() == [0x500A, 0xD21E, 0xD20D, 0x5007, 0x5005, 0xD253, 0xD252, 0xD203]


def test_raw_only_is_set_after_what_it_may_lock(camera, body):
    camera.apply({"format": "raw", "size": "S", "quality": "standard"})
    assert body.sets() == [0xD252, 0xD203, 0xD253]
    body.writes.clear()
    camera.apply({"format": "jpeg", "size": "L"})
    assert body.sets() == [0xD253, 0xD203]


class StartingBody(FakeBody):
    """As the real body on 2026-12-22: for a moment after the connection it reports values that are not its own."""

    def __init__(self, reads):
        super().__init__()
        self.reads = reads

    def read(self, op, *params):
        if op == ptp.OC_SONY_GET_ALL_EXT_PROPS and self.reads > 0:
            self.reads -= 1
            real = {code: p[1] for code, p in self.props.items()}
            self.props[0x500A][1], self.props[0xD20D][1] = 1, 0xFFFFFFFF
            try:
                return super().read(op, *params)
            finally:
                for code, value in real.items():
                    self.props[code][1] = value
        return super().read(op, *params)


def test_a_new_connection_waits_for_the_real_values():
    body = StartingBody(reads=10)
    camera = SonyCamera(transport=body)
    assert body.reads == 0 and camera.settings()["focus"] == "af-a"


def test_manual_focus_is_set_although_the_starting_body_says_it_already_is():
    body = StartingBody(reads=10)
    assert SonyCamera(transport=body).apply({"focus": "mf"})["focus"] == "mf"
    assert body.sets() == [0x500A] and body.props[0x500A][1] == 1


def test_a_body_that_never_gets_ready_connects_but_sets_nothing(monkeypatch):
    monkeypatch.setattr(SonyCamera, "wait_s", 0.1)
    body = StartingBody(reads=10**6)
    camera = SonyCamera(transport=body)
    assert "shutter" not in camera.settings()
    with pytest.raises(CameraError, match="does not report its settings yet"):
        camera.apply({"focus": "mf"})
    assert body.sets() == []


def test_apply_sets_again_what_the_body_changed_back(camera, body, monkeypatch):
    real, undone = body.write, []

    def write(op, payload, *params):
        rc = real(op, payload, *params)
        if params[0] == 0xD21E and not undone:             # setting ISO puts the focus back, once
            undone.append(1)
            body.props[0x500A][1] = 0x8005
        return rc
    monkeypatch.setattr(body, "write", write)
    assert camera.apply({"focus": "mf", "iso": "1600"})["focus"] == "mf"


def test_apply_reports_a_setting_that_does_not_stay(camera, body, monkeypatch):
    real_read, real_write, left = body.read, body.write, []

    def write(op, payload, *params):
        if params[0] == 0x500A:
            left[:] = [1]                                  # the read-back still sees the new value, then it is gone
        return real_write(op, payload, *params)

    def read(op, *params):
        answer = real_read(op, *params)
        if op == ptp.OC_SONY_GET_ALL_EXT_PROPS and left:
            left.clear()
            body.props[0x500A][1] = 0x8005
        return answer
    monkeypatch.setattr(body, "write", write)
    monkeypatch.setattr(body, "read", read)
    with pytest.raises(CameraError, match="focus: asked for mf, the camera went back to af-a"):
        camera.apply({"focus": "mf"})
    assert body.sets() == [0x500A, 0x500A]


def test_ok_response_without_change_fails(camera, body):
    body.obeys = False
    with pytest.raises(CameraError, match="iso: asked for 1600.*still reports auto"):
        camera.apply({"iso": "1600"})


def test_apply_waits_for_the_lock_after_a_shot(camera, body):
    body.locked_reads = 2
    assert camera.apply({"iso": "1600"})["iso"] == "1600"


def test_apply_gives_up_on_a_lock_without_writing(camera, body):
    body.props[0xD21E][2] = 2
    camera.wait_s = 0
    with pytest.raises(CameraError, match="iso is locked"):
        camera.apply({"iso": "1600"})
    assert body.sets() == []


def test_status(camera, body):
    assert camera.status() == {"model": "ILCE-7RM4", "mode": "M", "battery_pct": 98, "focus": "af-a",
                               "busy": False}
    body.props[0x500E][1], body.props[0xD218][1], body.props[0xD215][1] = 0x48000, -1, 0x8001
    s = camera.status()
    assert (s["mode"], s["battery_pct"], s["busy"]) == ("0x48000", None, True)


# ---- pictures -------------------------------------------------------------

def test_live_frame(camera, body):
    assert camera.live_frame() == b"\xff\xd8\xffframe\xff\xd9"
    body.live = (0x200F, b"")
    assert camera.live_frame() is None
    body.live = (0x2002, b"")
    with pytest.raises(CameraError, match="live view"):
        camera.live_frame()


def test_shoot_returns_the_photo_and_its_data(camera, body):
    body.props[0x500A][1] = 1
    body.photo = jpeg_with_exif({0xA434: "FE 24-70mm F2.8 GM", 0x920A: 24.0, 0x829D: 2.8, 0x829A: 2.0,
                                 0x8827: 1600, 0x9003: "2026:12:21 20:15:30"})
    shot = camera.shoot()
    assert (shot.name, shot.jpeg) == ("DSC00001.JPG", body.photo)
    assert (shot.lens, shot.focal_mm, shot.iso, shot.taken_at) == \
        ("FE 24-70mm F2.8 GM", 24.0, 1600, "2026-12-21T20:15:30")
    assert shot.fnumber == pytest.approx(2.8) and shot.exposure_s == 2.0
    buttons = [(c, p) for op, c, p in body.writes if op == ptp.OC_SONY_CONTROL_DEVICE]
    assert buttons == [(0xD2C1, b"\x02\x00"), (0xD2C2, b"\x02\x00"), (0xD2C2, b"\x01\x00"), (0xD2C1, b"\x01\x00")]


def test_exif_without_a_lens():
    shot = read_shot(jpeg_with_exif({0xA434: "----", 0x920A: 0.0, 0x829D: 0.0, 0x8827: 65535, 0x8832: 102400}), "a")
    assert (shot.lens, shot.focal_mm, shot.fnumber, shot.exposure_s, shot.iso) == (None, None, None, None, 102400)
    assert read_shot(b"not a picture", "b").jpeg == b"not a picture"


def test_shoot_releases_the_buttons_when_no_image_comes(camera, body):
    body.fires = False
    with pytest.raises(CameraError, match="no image"):
        camera.shoot(wait_s=0, focus_s=0)
    assert [p for op, _c, p in body.writes if op == ptp.OC_SONY_CONTROL_DEVICE][-2:] == [b"\x01\x00"] * 2


def test_shoot_refuses_while_an_image_waits(camera, body):
    body.props[0xD215][1] = 0x8001
    with pytest.raises(CameraError, match="previous image"):
        camera.shoot()
    assert not [w for w in body.writes if w[0] == ptp.OC_SONY_CONTROL_DEVICE]


class PairBody(FakeBody):
    """As the real body on 2026-12-23: the files of a shot come one after the other through one handle, RAW first.
    `gap` = reads of the properties that say "nothing there" between two files."""

    def __init__(self, *files, gap=0, file_type=2):
        super().__init__()
        self.props[0xD253][1] = file_type
        self.waiting, self.gap, self.quiet, self.fetched = list(files), gap, 0, 0
        self.fail = {}                                     # number of the GetObject -> what it raises

    def read(self, op, *params):
        if op == ptp.OC_SONY_GET_ALL_EXT_PROPS and self.fetched and self.waiting:
            self.quiet -= 1
            self.props[0xD215][1] = 1 if self.quiet >= 0 else 0x8001
        if op == ptp.OC_GET_OBJECT_INFO:
            name, fmt, data = self.waiting[0]
            return ptp.RC_OK, object_info(name, len(data), fmt)
        if op == ptp.OC_GET_OBJECT and params == (ptp.SHOT_HANDLE,):
            self.fetched += 1
            if self.fetched in self.fail:
                raise self.fail[self.fetched]
            data = self.waiting.pop(0)[2]
            self.quiet = self.gap
            self.props[0xD215][1] = 0x8001 if self.waiting and not self.gap else 0
            return ptp.RC_OK, data
        return super().read(op, *params)


RAW = ("DSC00001.ARW", 0xB101, b"II*\x00 raw")
JPG = ("DSC00001.JPG", 0x3801, jpeg_with_exif({0x8827: 800}))


def pair_camera(body, gap_s=0.3):
    camera = SonyCamera(transport=body)
    camera.wait_s, camera.gap_s = 0.2, gap_s
    return camera


@pytest.mark.parametrize("gap", [0, 2])
def test_raw_and_jpeg_of_one_shot_are_both_fetched(gap):
    body = PairBody(RAW, JPG, gap=gap)
    shot = pair_camera(body, gap_s=5).shoot(focus_s=0)
    assert (shot.name, shot.jpeg, shot.iso) == ("DSC00001.JPG", JPG[2], 800)
    assert (shot.raw_name, shot.raw) == ("DSC00001.ARW", RAW[2])
    assert body.props[0xD215][1] == 0 and "raw=" not in repr(shot)


def test_a_failed_download_is_tried_again():
    body = PairBody(RAW, JPG)
    body.fail = {2: OSError("busy")}
    shot = pair_camera(body, gap_s=5).shoot(focus_s=0)
    assert shot.jpeg == JPG[2] and shot.raw == RAW[2]


@pytest.mark.parametrize("came, text", [(RAW, "RAW but not its JPEG"), (JPG, "JPEG but not its RAW")])
def test_a_missing_second_file_does_not_lose_the_first(came, text):
    with pytest.raises(IncompleteShot, match=text) as e:
        pair_camera(PairBody(came)).shoot(focus_s=0)
    assert e.value.files == ((came[0], came[2]),)


def test_a_second_file_that_cannot_be_read_says_why():
    body = PairBody(RAW, JPG)
    body.fail = dict.fromkeys(range(2, 99), OSError("unplugged"))
    with pytest.raises(IncompleteShot, match="not its JPEG .*unplugged") as e:
        pair_camera(body).shoot(focus_s=0)
    assert e.value.files == ((RAW[0], RAW[2]),)


def test_a_first_file_that_cannot_be_read_fails_the_shot():
    body = PairBody(RAW, JPG)
    body.fail = dict.fromkeys(range(1, 99), OSError("unplugged"))
    with pytest.raises(CameraError, match="unplugged"):
        pair_camera(body).shoot(focus_s=0)


def test_more_files_than_one_shot_has_are_handed_over_up_to_a_limit():
    files = [(f"DSC0000{n}.JPG", 0x3801, b"%d" % n) for n in range(6)]
    with pytest.raises(IncompleteShot, match="4 files for one photo.*single shooting") as e:
        pair_camera(PairBody(*files, file_type=3)).shoot(focus_s=0)
    assert [name for name, _ in e.value.files] == [f[0] for f in files[:4]]


def test_raw_only_is_refused_before_the_shutter_opens(camera, body):
    body.props[0xD253][1] = 1
    with pytest.raises(CameraError, match="RAW only: set the file type to RAW \\+ JPEG or JPEG"):
        camera.shoot()
    assert not [w for w in body.writes if w[0] == ptp.OC_SONY_CONTROL_DEVICE]


# ---- thread, close, errors ------------------------------------------------

def test_one_thread_only(camera):
    got = []

    def use():
        for call in (camera.status, camera.close):
            try:
                call()
            except CameraError as e:
                got.append(str(e))
    t = threading.Thread(target=use)
    t.start()
    t.join()
    assert len(got) == 2 and all("another thread" in m for m in got)


def test_close_and_transport_errors(camera, body):
    body.read = lambda *a: (_ for _ in ()).throw(OSError("unplugged"))
    with pytest.raises(CameraError, match="unplugged"):
        camera.settings()
    camera.close()
    camera.close()
    assert body.closed
    with pytest.raises(CameraError, match="closed"):
        camera.settings()


def test_failed_connect_closes_the_transport(body):
    body.read = lambda *a: (0x2002, b"")
    with pytest.raises(CameraError, match="SDIO connect 1"):
        SonyCamera(transport=body)
    assert body.closed


# ---- WPD transfer logic ----------------------------------------------------

class FakeWpd(wpd.Wpd):
    """Wpd with the COM calls replaced: scripted chunks, records END_DATA_TRANSFER."""

    def __init__(self, total, chunks, fail_at=None):           # no COM, no device
        self.log, self.total, self.chunks, self.fail_at = None, total, list(chunks), fail_at
        self.ended = []

    def _start(self, op, params, cmd, total=None):
        return "ctx", (self.total if total is None else total)

    def _read_chunk(self, ctx, want):
        if self.fail_at is not None and not self.chunks:
            raise CameraError("READ_DATA failed")
        return self.chunks.pop(0) if self.chunks else b""

    def _write_chunk(self, ctx, payload):
        raise CameraError("WRITE_DATA failed")

    def _end(self, ctx, op):
        self.ended.append(op)
        return ptp.RC_OK


def test_wpd_transfers():
    w = FakeWpd(6, [b"abc", b"def"])
    assert w.read(0x1009, 1) == (ptp.RC_OK, b"abcdef") and w.ended == [0x1009]
    for w, match, call in (
            (FakeWpd(6, [b"abc"]), "got 3 of 6", lambda w: w.read(0x1009, 1)),
            (FakeWpd(6, [], fail_at=0), "READ_DATA", lambda w: w.read(0x1009, 1)),
            (FakeWpd(2, []), "WRITE_DATA", lambda w: w.write(0x9207, b"\x02\x00", 0xD2C1))):
        with pytest.raises(CameraError, match=match):
            call(w)
        assert len(w.ended) == 1                               # the transfer is closed all the same
