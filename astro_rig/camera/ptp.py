"""PTP and Sony codes and dataset parsing. Pure: no device, no COM.

Protocol facts from libgphoto2 camlibs/ptp2 (LGPL; facts only, no code copied), by way of
the reviewed Phase 0 camera probe.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

OC_GET_DEVICE_INFO = 0x1001
OC_GET_OBJECT_INFO = 0x1008
OC_GET_OBJECT = 0x1009
OC_SONY_SDIO_CONNECT = 0x9201
OC_SONY_GET_EXT_DEVICE_INFO = 0x9202
OC_SONY_SET_EXT_PROP = 0x9205
OC_SONY_CONTROL_DEVICE = 0x9207
OC_SONY_GET_ALL_EXT_PROPS = 0x9209
DPC_WHITE_BALANCE = 0x5005
DPC_FNUMBER = 0x5007             # f-number x 100
DPC_FOCUS_MODE = 0x500A          # standard PTP; 1 = manual
DPC_EXPOSURE_MODE = 0x500E       # 1 = M
DPC_IMAGE_SIZE = 0xD203          # 1 = L, 3 = S
DPC_JPEG_QUALITY = 0xD252        # 1 = extra fine, 2 = fine, 3 = standard
DPC_FILE_TYPE = 0xD253           # 1 = RAW, 2 = RAW + JPEG, 3 = JPEG
DPC_SHUTTER_SPEED = 0xD20D       # numerator << 16 | denominator
DPC_FOCUS_FOUND = 0xD213         # Sony: 2 (or 3) = focus achieved
DPC_OBJECT_IN_MEMORY = 0xD215    # >= 0x8000: a photo is waiting
DPC_BATTERY = 0xD218             # UNVERIFIED: signed percent (read 98 once)
DPC_ISO = 0xD21E                 # 0xFFFFFF = Auto
DPC_PRIORITY_MODE = 0xD25A
DPC_SHUTTER_HALF = 0xD2C1
DPC_SHUTTER_FULL = 0xD2C2
SHOT_HANDLE = 0xFFFFC001
LIVE_HANDLE = 0xFFFFC002
SONY_PROTOCOL_3 = 0x12C
FORMAT_ARW = 0xB101              # ObjectInfo format of a Sony RAW; a JPEG is 0x3801
RC_OK = 0x2001
RC_ACCESS_DENIED = 0x200F        # on the live view handle: no new frame yet
ENABLED = 1                      # descriptor flag: settable now; 2 = locked

# PTP data type codes -> struct size (arrays and strings handled separately)
_DT_SIZE = {0x1: 1, 0x2: 1, 0x3: 2, 0x4: 2, 0x5: 4, 0x6: 4, 0x7: 8, 0x8: 8, 0x9: 16, 0xA: 16}
DT_FMT = {0x1: "<b", 0x2: "<B", 0x3: "<h", 0x4: "<H", 0x5: "<i", 0x6: "<I", 0x7: "<q", 0x8: "<Q"}


class CameraError(RuntimeError):
    pass


class IncompleteShot(CameraError):
    """The files of a shot are not the ones asked for. `files`, (name, bytes) each, did arrive and are nowhere else:
    whoever catches this saves them."""

    def __init__(self, text: str, files: tuple[tuple[str, bytes], ...]):
        super().__init__(text)
        self.files = files


@dataclass(frozen=True)
class PropDesc:
    dtype: int
    enabled: int
    current: object
    choices: tuple = ()          # the enumeration list; () for other forms


def ptp_string(buf: bytes, off: int) -> tuple[str, int]:
    n = buf[off]
    off += 1
    s = buf[off:off + 2 * n].decode("utf-16-le", errors="replace").rstrip("\x00")
    return s, off + 2 * n


def _value(buf: bytes, off: int, dt: int):
    if dt == 0xFFFF:                                    # string
        return ptp_string(buf, off)
    if dt & 0x4000:                                     # array: u32 count + elements
        count = struct.unpack_from("<I", buf, off)[0]
        off += 4
        size = _DT_SIZE[dt & 0xFF]
        vals = [buf[off + i * size: off + (i + 1) * size] for i in range(count)]
        return vals, off + count * size
    size = _DT_SIZE[dt]
    raw = buf[off:off + size]
    if len(raw) < size:
        raise CameraError("property blob ended inside a value")
    val = struct.unpack(DT_FMT[dt], raw)[0] if dt in DT_FMT else raw
    return val, off + size


def parse_sony_descs(blob: bytes) -> dict[int, PropDesc]:
    """Descriptors by property code, from a 0x9209 reply: u64 header, then Sony property descriptors.

    Descriptor: code u16, type u16, getset u8, enabled u8, default, current, form u8,
    form data (range: min,max,step; enum: u16 n + n values), and on newer bodies a
    second enum list. The second list is told apart from the next record by its
    leading u16 being < 0x200 (property codes are 0x5xxx or 0xDxxx).
    UNVERIFIED: the second list, when present and not empty, is taken as the values offered now.
    """
    out: dict[int, PropDesc] = {}
    off = 8
    try:
        while off + 6 <= len(blob):
            code, dt = struct.unpack_from("<HH", blob, off)
            enabled = blob[off + 5]
            _, p = _value(blob, off + 6, dt)                # default
            cur, p = _value(blob, p, dt)                    # current
            out[code] = PropDesc(dt, enabled, cur)
            if p >= len(blob):
                break
            form = blob[p]
            p += 1
            if form == 1:                                   # range
                for _ in range(3):
                    _, p = _value(blob, p, dt)
            elif form == 2:                                 # enumeration
                offered: tuple = ()
                for which in range(2):
                    if p + 2 > len(blob):
                        break
                    n = struct.unpack_from("<H", blob, p)[0]
                    if which == 1 and n >= 0x200:           # no second list: that was the next code
                        break
                    p += 2
                    values = []
                    for _ in range(n):
                        v, p = _value(blob, p, dt)
                        values.append(v)
                    offered = tuple(values) or offered
                out[code] = PropDesc(dt, enabled, cur, offered)
            off = p
    except (struct.error, IndexError, KeyError) as e:
        raise CameraError(f"cannot read the property list: {type(e).__name__}: {e}") from e
    return out


def parse_object_info(buf: bytes) -> dict:
    """The fields of a PTP ObjectInfo dataset we need."""
    (_storage, fmt, _prot, size, _tfmt, _tsize, _tw, _th, w, h, _depth,
     _parent, _assoc, _adesc, _seq) = struct.unpack_from("<IHHIHIIIIIIIHII", buf, 0)
    name, _ = ptp_string(buf, 52)
    return {"format": fmt, "size": size, "width": w, "height": h, "filename": name}


def parse_device_model(buf: bytes) -> str:
    """The model name from a PTP DeviceInfo dataset."""
    _, off = ptp_string(buf, 8)                          # after version, vendor id, vendor version
    off += 2                                             # functional mode
    for _ in range(5):                                   # operations, events, properties, two format lists
        off += 4 + 2 * struct.unpack_from("<I", buf, off)[0]
    _manufacturer, off = ptp_string(buf, off)
    return ptp_string(buf, off)[0]
