"""Pure parsing in spikes/camera_probe.py; the WPD transport needs the camera and is not tested here."""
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


def test_truncated_value_raises():
    blob = struct.pack("<Q", 1) + struct.pack("<HHBB", 0xD215, 0x6, 1, 1) + b"\x00\x00"
    with pytest.raises(cp.CameraError):
        cp.parse_sony_props(blob)
