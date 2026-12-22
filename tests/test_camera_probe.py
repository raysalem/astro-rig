"""Pure parsing in spikes/camera_probe.py; the WPD transport needs the camera and is not tested here."""
import io
import struct

import pytest

from spikes import camera_probe as cp


def ptp_str(s: str) -> bytes:
    if not s:
        return b"\x00"
    enc = (s + "\x00").encode("utf-16-le")
    return bytes([len(s) + 1]) + enc


def object_info(name: str, size: int = 1234, w: int = 0, h: int = 0) -> bytes:
    head = struct.pack("<IHHIHIIIIIIIHII", 0x10001, 0x3801, 0, size, 0, 0, 0, 0, w, h, 24, 0, 0, 0, 0)
    assert len(head) == 52
    return head + ptp_str(name) + ptp_str("") + ptp_str("") + ptp_str("")


def test_parse_object_info():
    info = cp.parse_object_info(object_info("DSC00001.JPG", size=14415103))
    assert info == {"format": 0x3801, "size": 14415103, "width": 0, "height": 0, "filename": "DSC00001.JPG"}


def prop(code: int, dt: int, default: bytes, current: bytes, form: bytes = b"") -> bytes:
    return struct.pack("<HHBB", code, dt, 1, 1) + default + current + form


def test_parse_sony_props_ranges_enums_and_second_list():
    u16 = lambda v: struct.pack("<H", v)  # noqa: E731
    blob = struct.pack("<Q", 3)
    # 0xD215 objects in memory: uint16, no form
    blob += prop(0xD215, 0x4, u16(0), u16(0x8001), b"\x00")
    # 0xD2C1 half press: uint16 enum [1, 2] then a second list [1, 2] (newer bodies)
    blob += prop(0xD2C1, 0x4, u16(1), u16(1), b"\x02" + u16(2) + u16(1) + u16(2) + u16(2) + u16(1) + u16(2))
    # 0xD25A priority: int8 range 0..1 step 1
    blob += prop(0xD25A, 0x1, b"\x00", b"\x01", b"\x01" + b"\x00" + b"\x01" + b"\x01")
    props = cp.parse_sony_props(blob)
    assert props[cp.DPC_OBJECT_IN_MEMORY] == 0x8001
    assert props[cp.DPC_SHUTTER_HALF] == 1
    assert props[cp.DPC_PRIORITY_MODE] == 1


def test_parse_sony_props_enum_without_second_list():
    u16 = lambda v: struct.pack("<H", v)  # noqa: E731
    blob = struct.pack("<Q", 2)
    blob += prop(0xD2C2, 0x4, u16(1), u16(2), b"\x02" + u16(2) + u16(1) + u16(2))
    blob += prop(0xD215, 0x4, u16(0), u16(7), b"\x00")    # next code 0xD215 >= 0x200: not a list
    props = cp.parse_sony_props(blob)
    assert props == {0xD2C2: 2, 0xD215: 7}


def test_parse_sony_props_string_value():
    blob = struct.pack("<Q", 1) + prop(0xD2A0, 0xFFFF, ptp_str(""), ptp_str("ILCE-7RM4"))
    assert cp.parse_sony_props(blob)[0xD2A0] == "ILCE-7RM4"


class FakeWpd(cp.Wpd):
    """Wpd with the COM calls replaced: scripted chunks, records END_DATA_TRANSFER."""

    def __init__(self, total, chunks, fail_at=None):           # no COM, no device
        self.log = io.StringIO()
        self.total, self.chunks, self.fail_at = total, list(chunks), fail_at
        self.ended = []

    def _start(self, op, params, cmd, total=None):
        return "ctx", (self.total if total is None else total)

    def _read_chunk(self, ctx, want):
        if self.fail_at is not None and len(self.ended) == 0 and not self.chunks:
            raise cp.CameraError("READ_DATA failed")
        return self.chunks.pop(0) if self.chunks else b""

    def _write_chunk(self, ctx, payload):
        raise cp.CameraError("WRITE_DATA failed")

    def _end(self, ctx, op):
        self.ended.append(op)
        return cp.RC_OK


def test_read_whole_transfer():
    w = FakeWpd(6, [b"abc", b"def"])
    assert w.read(0x1009, 1) == (cp.RC_OK, b"abcdef")
    assert w.ended == [0x1009]


def test_short_read_raises_and_closes_transfer():
    w = FakeWpd(6, [b"abc"])                                    # camera stops after 3 of 6 bytes
    with pytest.raises(cp.CameraError, match="got 3 of 6"):
        w.read(0x1009, 1)
    assert w.ended == [0x1009]


def test_failed_chunk_still_closes_transfer():
    w = FakeWpd(6, [], fail_at=0)
    with pytest.raises(cp.CameraError, match="READ_DATA failed"):
        w.read(0x1009, 1)
    assert w.ended == [0x1009]


def test_failed_write_still_closes_transfer():
    w = FakeWpd(2, [])
    with pytest.raises(cp.CameraError, match="WRITE_DATA failed"):
        w.write(0x9207, b"\x02\x00", 0xD2C1)
    assert w.ended == [0x9207]


def test_setting_values():
    assert cp.iso_value("auto") == 0xFFFFFF and cp.iso_value("800") == 800
    assert cp.shutter_value("1/250") == 0x100FA            # read from the A7R IV
    assert cp.shutter_value("2") == 20 << 16 | 10
    assert cp.fnumber_value("5.6") == 560


@pytest.mark.parametrize("args", [["--iso", "7"], ["--shutter", "1/0"], ["--shutter", "x"],
                                  ["--fnumber", "0"], ["--wb", "purple"], ["--focus", "manual?"]])
def test_bad_setting_is_a_usage_error(args, tmp_path):
    with pytest.raises(SystemExit) as e:                   # before any camera access
        cp.main([*args, "--captures", str(tmp_path / "c")])
    assert e.value.code == 2 and not (tmp_path / "c").exists()


class FakeBody:
    """Answers OK to every write, like the real body; applies it only if `obeys`."""

    def __init__(self, enabled=1, obeys=True):
        self.enabled, self.obeys, self.iso, self.writes = enabled, obeys, 0xFFFFFF, []

    def read(self, op, *params):
        return cp.RC_OK, struct.pack("<QHHBBIIB", 1, cp.DPC_ISO, 0x6, 1, self.enabled, 0, self.iso, 0)

    def write(self, op, payload, *params):
        self.writes.append((op, payload, params))
        if self.obeys:
            self.iso = struct.unpack("<I", payload)[0]
        return cp.RC_OK


def test_set_prop_writes_typed_value_and_returns_old():
    body = FakeBody()
    assert cp.Sony(body).set_prop(cp.DPC_ISO, 800, "iso") == 0xFFFFFF
    assert body.writes == [(0x9205, b"\x20\x03\x00\x00", (0xD21E,))]


def test_set_prop_refuses_a_locked_property():
    body = FakeBody(enabled=2)
    with pytest.raises(cp.CameraError, match="locked"):
        cp.Sony(body).set_prop(cp.DPC_ISO, 800, "iso")
    assert body.writes == []


def test_set_prop_ok_response_without_change_fails():
    with pytest.raises(cp.CameraError, match="still reports"):
        cp.Sony(FakeBody(obeys=False)).set_prop(cp.DPC_ISO, 800, "iso", wait_s=0)


def test_truncated_value_raises():
    blob = struct.pack("<Q", 1) + struct.pack("<HHBB", 0xD215, 0x6, 1, 1) + b"\x00\x00"
    with pytest.raises(cp.CameraError):
        cp.parse_sony_props(blob)
