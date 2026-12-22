"""Phase 0 camera probe: shoot and download one frame from a Sony body over USB, no SDK.

Windows only. The camera must be in PC Remote mode over USB (A7R IV: MENU >
Network > PC Remote Function > PC Remote On, PC Remote Cnct Method USB).
Dial on M: ISO, shutter, f-number, white balance and focus mode can then be set from here.

Sony's PTP vendor commands go through the Windows MTP driver's extension
passthrough (WPD "MTP_EXT" commands). Protocol facts from libgphoto2
camlibs/ptp2 (LGPL; facts only, no code copied):
  connect: 0x9201 SDIO_Connect phases 1, 2; 0x9202 GetExtDeviceInfo; 0x9201 phase 3
  shutter: 0x9207 ControlDevice on 0xD2C1 (half) / 0xD2C2 (full), uint16 2 = press, 1 = release
  ready:   0x9209 GetAllExtDevicePropInfo, property 0xD215 >= 0x8000
  fetch:   GetObjectInfo 0x1008 / GetObject 0x1009 on handle 0xFFFFC001

Run from the repo root:
  uv run --offline python -m spikes.camera_probe            (info only, no shot)
  uv run --offline python -m spikes.camera_probe --shoot    (one frame into captures/)
  uv run --offline python -m spikes.camera_probe --iso 1600 --shutter 2 --fnumber 2.8 --focus mf --shoot
"""
from __future__ import annotations

import argparse
import ctypes
import struct
import sys
import time
from pathlib import Path

WPD_DEVICE_IFACE = "{6ac27878-a6fa-4155-ba85-f98f491d4f33}"

OC_GET_OBJECT_INFO = 0x1008
OC_GET_OBJECT = 0x1009
OC_SONY_SDIO_CONNECT = 0x9201
OC_SONY_GET_EXT_DEVICE_INFO = 0x9202
OC_SONY_SET_EXT_PROP = 0x9205
OC_SONY_CONTROL_DEVICE = 0x9207
OC_SONY_GET_ALL_EXT_PROPS = 0x9209
DPC_WHITE_BALANCE = 0x5005
DPC_FNUMBER = 0x5007             # f-number x 100
DPC_EXPOSURE_MODE = 0x500E       # 1 = M
DPC_SHUTTER_SPEED = 0xD20D       # numerator << 16 | denominator
DPC_ISO = 0xD21E                 # 0xFFFFFF = Auto
DPC_FOCUS_MODE = 0x500A          # standard PTP; 1 = manual
DPC_FOCUS_FOUND = 0xD213         # Sony: 2 (or 3) = focus achieved
DPC_OBJECT_IN_MEMORY = 0xD215
DPC_PRIORITY_MODE = 0xD25A
DPC_SHUTTER_HALF = 0xD2C1
DPC_SHUTTER_FULL = 0xD2C2
SHOT_HANDLE = 0xFFFFC001
SONY_PROTOCOL_3 = 0x12C
RC_OK = 0x2001

# PTP data type codes -> struct size (arrays and strings handled separately)
_DT_SIZE = {0x1: 1, 0x2: 1, 0x3: 2, 0x4: 2, 0x5: 4, 0x6: 4, 0x7: 8, 0x8: 8, 0x9: 16, 0xA: 16}
_DT_FMT = {0x1: "<b", 0x2: "<B", 0x3: "<h", 0x4: "<H", 0x5: "<i", 0x6: "<I", 0x7: "<q", 0x8: "<Q"}


class CameraError(RuntimeError):
    pass


# ---- PTP dataset parsing (pure, unit tested) -------------------------------

def _ptp_string(buf: bytes, off: int) -> tuple[str, int]:
    n = buf[off]
    off += 1
    s = buf[off:off + 2 * n].decode("utf-16-le", errors="replace").rstrip("\x00")
    return s, off + 2 * n


def _value(buf: bytes, off: int, dt: int):
    if dt == 0xFFFF:                                    # string
        return _ptp_string(buf, off)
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
    val = struct.unpack(_DT_FMT[dt], raw)[0] if dt in _DT_FMT else raw
    return val, off + size


def parse_sony_props(blob: bytes) -> dict[int, object]:
    """Current values by property code."""
    return {code: cur for code, (_dt, _enabled, cur) in parse_sony_descs(blob).items()}


def parse_sony_descs(blob: bytes) -> dict[int, tuple[int, int, object]]:
    """(PTP type, enabled flag, current value) by property code, from a 0x9209 reply: u64 header, then Sony property descriptors.

    Descriptor: code u16, type u16, getset u8, enabled u8, default, current, form u8,
    form data (range: min,max,step; enum: u16 n + n values), and on newer bodies a
    second enum list. The second list is told apart from the next record by its
    leading u16 being < 0x200 (property codes are 0x5xxx or 0xDxxx).
    """
    out: dict[int, tuple[int, int, object]] = {}
    off = 8
    while off + 6 <= len(blob):
        code, dt = struct.unpack_from("<HH", blob, off)
        p = off + 6
        _, p = _value(blob, p, dt)                     # default
        cur, p = _value(blob, p, dt)                   # current
        out[code] = (dt, blob[off + 5], cur)
        if p >= len(blob):
            break
        form = blob[p]
        p += 1
        if form == 1:                                   # range
            for _ in range(3):
                _, p = _value(blob, p, dt)
        elif form == 2:                                 # enumeration
            for _list in range(2):
                if p + 2 > len(blob):
                    break
                n = struct.unpack_from("<H", blob, p)[0]
                if _list == 1 and n >= 0x200:          # no second list: that was the next code
                    break
                p += 2
                for _ in range(n):
                    _, p = _value(blob, p, dt)
        off = p
    return out


def parse_object_info(buf: bytes) -> dict:
    """The fields of a PTP ObjectInfo dataset we need."""
    (storage, fmt, _prot, size, _tfmt, _tsize, _tw, _th, w, h, depth,
     _parent, _assoc, _adesc, _seq) = struct.unpack_from("<IHHIHIIIIIIIHII", buf, 0)
    name, _ = _ptp_string(buf, 52)
    return {"format": fmt, "size": size, "width": w, "height": h, "filename": name}


# ---- setting values (pure, unit tested) ---------------------------------------

ISO_AUTO = 0xFFFFFF
WHITE_BALANCE = {"auto": 2, "daylight": 4, "tungsten": 6}
FOCUS = {"mf": 1, "af-s": 2, "af-c": 0x8004, "af-a": 0x8005}


def iso_value(text: str) -> int:
    if text.lower() == "auto":
        return ISO_AUTO
    n = int(text)
    if not 50 <= n <= 102400:
        raise ValueError(f"ISO {n} out of range")
    return n


def shutter_value(text: str) -> int:
    """'1/250' -> 1<<16 | 250; seconds ('2', '0.5') -> tenths over 10."""
    if "/" in text:
        num, den = (int(x) for x in text.split("/"))
    else:
        tenths = float(text) * 10
        num, den = round(tenths), 10
        if abs(tenths - num) > 1e-6:                      # never expose for a different time than asked
            raise ValueError("seconds go in steps of 0.1; use the 1/4 form for fractions")
    if not (0 < num <= 0xFFFF and 0 < den <= 0xFFFF and num / den <= 30):   # 30 s: longest timed shutter
        raise ValueError(f"shutter {text} out of range")
    return num << 16 | den


def exposure_s(value: object) -> float:
    """Seconds for a 0xD20D value; 0 if unknown or bulb."""
    if not isinstance(value, int) or not value & 0xFFFF:
        return 0.0
    return (value >> 16) / (value & 0xFFFF)


def fnumber_value(text: str) -> int:
    n = round(float(text) * 100)
    if not 50 <= n <= 6400:
        raise ValueError(f"f-number {text} out of range")
    return n


# ---- WPD transport (Windows) -------------------------------------------------

def _key(types, fmtid: str, pid: int):
    from comtypes import GUID
    k = types._tagpropertykey()
    k.fmtid = GUID(fmtid)
    k.pid = pid
    return ctypes.pointer(k)                             # comtypes wants REFPROPERTYKEY


_COMMON = "{F0422A9C-5DC8-4440-B5BD-5DF28835658A}"
_MTP = "{4D545058-1A2E-4106-A357-771E0819FC56}"


class Wpd:
    """Raw PTP transactions through the Windows MTP driver's vendor-extension commands."""

    def __init__(self, device_id: str, log):
        import comtypes
        import comtypes.client as cc
        comtypes.CoInitialize()
        self.log = log
        self.api = cc.GetModule("portabledeviceapi.dll")
        # One set of struct/interface classes: SendCommand's results are typed by the API
        # module, so keys and values must come from it too (the types module has twins).
        self.lib = cc.GetModule("portabledevicetypes.dll")   # coclasses only
        self.ty = self.api
        K = lambda f, p: _key(self.ty, f, p)  # noqa: E731
        self.K_CAT, self.K_CMD = K(_COMMON, 1001), K(_COMMON, 1002)
        self.K_HR = K(_COMMON, 1003)
        self.K_OP, self.K_PARAMS = K(_MTP, 1001), K(_MTP, 1002)
        self.K_RC, self.K_RPARAMS = K(_MTP, 1003), K(_MTP, 1004)
        self.K_CTX, self.K_TOTAL = K(_MTP, 1006), K(_MTP, 1007)
        self.K_TO_READ, self.K_READ = K(_MTP, 1008), K(_MTP, 1009)
        self.K_TO_WRITE = K(_MTP, 1010)
        self.K_DATA = K(_MTP, 1012)
        from comtypes import GUID
        self.CAT = GUID(_MTP)
        self.dev = cc.CreateObject(self.api.PortableDevice, interface=self.api.IPortableDevice)
        client = cc.CreateObject(self.lib.PortableDeviceValues, interface=self.ty.IPortableDeviceValues)
        client.SetStringValue(K("{204D9F0C-2292-4080-9F42-40664E70F859}", 2), "astro-rig")  # client name
        client.SetUnsignedIntegerValue(K("{204D9F0C-2292-4080-9F42-40664E70F859}", 3), 0)
        client.SetUnsignedIntegerValue(K("{204D9F0C-2292-4080-9F42-40664E70F859}", 4), 1)
        client.SetUnsignedIntegerValue(K("{204D9F0C-2292-4080-9F42-40664E70F859}", 5), 0)
        self.dev.Open(device_id, client)
        self._note(f"opened {device_id}")

    def _note(self, s: str) -> None:
        self.log.write(f"{time.strftime('%H:%M:%S')} {s}\n")
        self.log.flush()

    def _values(self):
        import comtypes.client as cc
        return cc.CreateObject(self.lib.PortableDeviceValues, interface=self.ty.IPortableDeviceValues)

    def _params(self, op: int, params: list[int], cmd: int):
        import comtypes.client as cc
        v = self._values()
        v.SetGuidValue(self.K_CAT, self.CAT)
        v.SetUnsignedIntegerValue(self.K_CMD, cmd)
        v.SetUnsignedIntegerValue(self.K_OP, op)
        coll = cc.CreateObject(self.lib.PortableDevicePropVariantCollection,
                               interface=self.ty.IPortableDevicePropVariantCollection)
        for p in params:
            pv = self.ty.tag_inner_PROPVARIANT()
            pv.vt = 19                                   # VT_UI4
            union = getattr(pv, pv._fields_[4][0])
            union.ulVal = p & 0xFFFFFFFF
            setattr(pv, pv._fields_[4][0], union)
            coll.Add(pv)
        v.SetIPortableDevicePropVariantCollectionValue(self.K_PARAMS, coll)
        return v

    def _send(self, v):
        r = self.dev.SendCommand(0, v)
        hr = r.GetErrorValue(self.K_HR)
        if hr != 0:
            raise CameraError(f"WPD command failed, HRESULT 0x{hr & 0xFFFFFFFF:08X}")
        return r

    def _end(self, ctx: str, op: int) -> int:
        v = self._values()
        v.SetGuidValue(self.K_CAT, self.CAT)
        v.SetUnsignedIntegerValue(self.K_CMD, 17)        # END_DATA_TRANSFER
        v.SetStringValue(self.K_CTX, ctx)
        r = self._send(v)
        rc = r.GetUnsignedIntegerValue(self.K_RC)
        self._note(f"   op 0x{op:04X} -> response 0x{rc:04X}")
        return rc

    def _start(self, op: int, params: list[int], cmd: int, total: int | None = None) -> tuple[str, int]:
        v = self._params(op, params, cmd)
        if total is not None:
            v.SetUnsignedLargeIntegerValue(self.K_TOTAL, total)
        r = self._send(v)
        ctx = r.GetStringValue(self.K_CTX)
        return ctx, (r.GetUnsignedLargeIntegerValue(self.K_TOTAL) if total is None else total)

    def _read_chunk(self, ctx: str, want: int) -> bytes:
        v = self._values()
        v.SetGuidValue(self.K_CAT, self.CAT)
        v.SetUnsignedIntegerValue(self.K_CMD, 15)        # READ_DATA
        v.SetStringValue(self.K_CTX, ctx)
        v.SetUnsignedIntegerValue(self.K_TO_READ, want)
        buf = (ctypes.c_ubyte * want)()
        v.SetBufferValue(self.K_DATA, buf, want)
        rr = self._send(v)
        got = rr.GetUnsignedIntegerValue(self.K_READ)
        p, n = rr.GetBufferValue(self.K_DATA)
        try:
            return ctypes.string_at(p, min(n, got)) if p else b""
        finally:
            if p:
                ctypes.windll.ole32.CoTaskMemFree(p)

    def _write_chunk(self, ctx: str, payload: bytes) -> None:
        w = self._values()
        w.SetGuidValue(self.K_CAT, self.CAT)
        w.SetUnsignedIntegerValue(self.K_CMD, 16)        # WRITE_DATA
        w.SetStringValue(self.K_CTX, ctx)
        w.SetUnsignedIntegerValue(self.K_TO_WRITE, len(payload))
        buf = (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)
        w.SetBufferValue(self.K_DATA, buf, len(payload))
        self._send(w)

    def _end_quietly(self, ctx: str, op: int) -> None:
        """Close a transfer after a failure without hiding the original error."""
        try:
            self._end(ctx, op)
        except Exception as e:                            # noqa: BLE001
            self._note(f"   op 0x{op:04X}: END_DATA_TRANSFER after a failure also failed: {e}")

    def read(self, op: int, *params: int) -> tuple[int, bytes]:
        """PTP transaction with a data-in phase; returns (response code, data).

        Raises CameraError if fewer bytes arrive than the camera announced.
        """
        self._note(f"op 0x{op:04X} {[hex(p) for p in params]} (data in)")
        ctx, total = self._start(op, list(params), 13)   # WITH_DATA_TO_READ
        data = bytearray()
        try:
            while len(data) < total:
                part = self._read_chunk(ctx, min(256 * 1024, total - len(data)))
                if not part:
                    break
                data += part
            if len(data) != total:
                raise CameraError(f"op 0x{op:04X}: got {len(data)} of {total} bytes")
        except BaseException:
            self._end_quietly(ctx, op)
            raise
        return self._end(ctx, op), bytes(data)

    def write(self, op: int, payload: bytes, *params: int) -> int:
        """PTP transaction with a data-out phase; returns the response code."""
        self._note(f"op 0x{op:04X} {[hex(p) for p in params]} (data out {payload.hex(' ')})")
        ctx, _ = self._start(op, list(params), 14, total=len(payload))   # WITH_DATA_TO_WRITE
        try:
            self._write_chunk(ctx, payload)
        except BaseException:
            self._end_quietly(ctx, op)
            raise
        return self._end(ctx, op)

    def close(self) -> None:
        try:
            self.dev.Close()
        finally:
            self._note("closed")


def find_sony_device() -> str:
    """WPD device path of the first Sony camera, from the PnP list."""
    import subprocess
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Get-PnpDevice -PresentOnly -Class WPD | Where-Object InstanceId -match 'VID_054C' "
         "| Select-Object -ExpandProperty InstanceId"],
        capture_output=True, text=True, timeout=30).stdout.split()
    if not out:
        raise CameraError("no Sony camera in PC Remote mode found (USB cable, PC Remote: USB?)")
    inst = out[0].lower().replace("\\", "#")
    return f"\\\\?\\{inst}#{WPD_DEVICE_IFACE}"


# ---- Sony sequence -------------------------------------------------------------

class Sony:
    def __init__(self, wpd: Wpd):
        self.w = wpd

    def _ok(self, rc: int, what: str) -> None:
        if rc != RC_OK:
            raise CameraError(f"{what}: PTP response 0x{rc:04X}")

    def connect(self) -> int:
        self._ok(self.w.read(OC_SONY_SDIO_CONNECT, 1, 0, 0)[0], "SDIO connect 1")
        self._ok(self.w.read(OC_SONY_SDIO_CONNECT, 2, 0, 0)[0], "SDIO connect 2")
        rc, info = self.w.read(OC_SONY_GET_EXT_DEVICE_INFO, SONY_PROTOCOL_3, 1)
        self._ok(rc, "GetExtDeviceInfo")
        version = struct.unpack_from("<H", info, 0)[0] if len(info) >= 2 else 0
        self._ok(self.w.read(OC_SONY_SDIO_CONNECT, 3, 0, 0)[0], "SDIO connect 3")
        rc = self.w.write(OC_SONY_SET_EXT_PROP, b"\x01", DPC_PRIORITY_MODE)   # PC has priority
        if rc != RC_OK:
            self.w._note(f"   priority mode not set (0x{rc:04X}); continuing")
        return version

    def props(self) -> dict[int, object]:
        rc, blob = self.w.read(OC_SONY_GET_ALL_EXT_PROPS)
        self._ok(rc, "GetAllExtDevicePropInfo")
        return parse_sony_props(blob)

    def descs(self) -> dict[int, tuple[int, int, object]]:
        rc, blob = self.w.read(OC_SONY_GET_ALL_EXT_PROPS)
        self._ok(rc, "GetAllExtDevicePropInfo")
        return parse_sony_descs(blob)

    def set_prop(self, code: int, value: int, name: str, wait_s: float = 5.0) -> object:
        """Set one property and wait until the body reports it; returns the old value.

        The response code is not proof: a locked body answers OK and ignores the write.
        """
        until = time.monotonic() + wait_s
        while True:                                       # the body locks everything briefly after a shot
            desc = self.descs().get(code)
            if desc is None:
                raise CameraError(f"{name}: the camera does not report 0x{code:04X}")
            dt, enabled, old = desc
            if old == value:
                return old
            if enabled == 1 or time.monotonic() > until:
                break
            time.sleep(0.1)
        if enabled != 1:
            mode = self.props().get(DPC_EXPOSURE_MODE)
            raise CameraError(f"{name} is locked by the camera (exposure mode {mode}; 1 = M: is the dial on M?)")
        self._ok(self.w.write(OC_SONY_SET_EXT_PROP, struct.pack(_DT_FMT[dt], value), code), f"set {name}")
        until = time.monotonic() + wait_s
        while True:
            got = self.props().get(code)
            if got == value:
                return old
            if time.monotonic() > until:
                raise CameraError(f"{name}: asked for {value}, the camera still reports {got}")
            time.sleep(0.05)

    def _button(self, code: int, pressed: bool) -> None:
        self._ok(self.w.write(OC_SONY_CONTROL_DEVICE, struct.pack("<H", 2 if pressed else 1), code),
                 f"button 0x{code:04X}")

    def shoot(self, wait_s: float | None = None, focus_s: float = 1.5) -> tuple[dict, bytes, dict]:
        t = {"start": time.monotonic()}
        before = self.props()
        if (before.get(DPC_OBJECT_IN_MEMORY) or 0) >= 0x8000:
            raise CameraError("a previous image is still waiting in the camera; reconnect the USB cable")
        if wait_s is None:                                # exposure, the same again for noise reduction, margin
            wait_s = 35.0 + 2 * exposure_s(before.get(DPC_SHUTTER_SPEED))
        manual = before.get(DPC_FOCUS_MODE) == 1
        t["focus"] = "manual" if manual else "auto"
        try:
            self._button(DPC_SHUTTER_HALF, True)
            self._button(DPC_SHUTTER_FULL, True)
            if manual:
                time.sleep(0.2)
            else:                                         # AF: the body fires only once focus locks
                until = time.monotonic() + focus_s
                t["focus"] = "auto, not found"
                while time.monotonic() < until:
                    if self.props().get(DPC_FOCUS_FOUND) in (2, 3):
                        t["focus"] = f"auto, found after {time.monotonic() - t['start']:.2f} s"
                        break
                    time.sleep(0.05)
        finally:                                          # always release both buttons
            failed = []
            for code in (DPC_SHUTTER_FULL, DPC_SHUTTER_HALF):
                try:
                    self._button(code, False)
                except Exception as e:                    # noqa: BLE001
                    failed.append(f"0x{code:04X}")
                    self.w._note(f"   release 0x{code:04X} failed: {e}")
        if failed:
            raise CameraError(f"shutter release failed for {', '.join(failed)}: "
                              "switch the camera off and on before the next shot")
        t["released"] = time.monotonic()
        deadline = time.monotonic() + wait_s
        while True:
            v = self.props().get(DPC_OBJECT_IN_MEMORY) or 0
            if v >= 0x8000:
                break
            if time.monotonic() > deadline:
                hint = " (autofocus did not lock: use manual focus, or aim at something with detail)" \
                    if t["focus"].endswith("not found") else ""
                raise CameraError(f"no image after {wait_s:.0f} s (0xD215 = 0x{v:04X}, focus {t['focus']}){hint}")
            time.sleep(0.2)
        t["ready"] = time.monotonic()
        rc, oi = self.w.read(OC_GET_OBJECT_INFO, SHOT_HANDLE)
        self._ok(rc, "GetObjectInfo")
        info = parse_object_info(oi)
        rc, data = self.w.read(OC_GET_OBJECT, SHOT_HANDLE)
        self._ok(rc, "GetObject")
        if info["size"] and len(data) != info["size"]:
            raise CameraError(f"download incomplete: {len(data)} of {info['size']} bytes")
        t["downloaded"] = time.monotonic()
        return info, data, t


def _arg(parse):
    """argparse type: a bad value becomes a usage error, before the camera is touched."""
    def convert(text: str) -> int:
        try:
            return parse(text)
        except (ValueError, KeyError, OverflowError) as e:
            raise argparse.ArgumentTypeError(f"bad value {text!r}: {e}") from None
    return convert


SETTINGS = (
    ("focus", DPC_FOCUS_MODE, lambda s: FOCUS[s.lower()], "/".join(FOCUS)),
    ("iso", DPC_ISO, iso_value, "e.g. 1600 or auto"),
    ("shutter", DPC_SHUTTER_SPEED, shutter_value, "e.g. 1/250, or seconds: 2"),
    ("fnumber", DPC_FNUMBER, fnumber_value, "e.g. 2.8"),
    ("wb", DPC_WHITE_BALANCE, lambda s: WHITE_BALANCE[s.lower()], "/".join(WHITE_BALANCE)),
)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="camera_probe", description=__doc__.splitlines()[0])
    ap.add_argument("--shoot", action="store_true", help="take and download one frame")
    for name, _code, parse, hint in SETTINGS:
        ap.add_argument(f"--{name}", type=_arg(parse), help=f"set on the camera, {hint}")
    ap.add_argument("--device", help="WPD device path (default: first Sony camera)")
    ap.add_argument("--captures", default="captures")
    a = ap.parse_args(argv)
    out = Path(a.captures)
    out.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with open(out / f"camera-{stamp}.log", "w", encoding="utf-8") as log:
        try:
            dev = a.device or find_sony_device()
            w = Wpd(dev, log)
        except Exception as e:                            # noqa: BLE001
            print(f"cannot open the camera: {e}")
            return 2
        try:
            sony = Sony(w)
            ver = sony.connect()
            props = sony.props()
            fm = props.get(DPC_FOCUS_MODE)
            print(f"connected: Sony protocol 0x{ver:04X}, {len(props)} properties, "
                  f"0xD215 = {props.get(DPC_OBJECT_IN_MEMORY)}, focus mode 0x500A = "
                  f"{fm if fm is not None else 'not reported'}")
            for name, code, _parse, _hint in SETTINGS:
                value = getattr(a, name)
                if value is not None:
                    old = sony.set_prop(code, value, name)
                    print(f"set {name}: 0x{old:X} -> 0x{value:X}")
            if a.shoot:
                info, data, t = sony.shoot()
                name = info["filename"] or "frame.jpg"
                path = out / f"{stamp}-{name}"
                path.write_bytes(data)
                print(f"shot {name}: {len(data)} bytes, {info['width']}x{info['height']}")
                print(f"focus: {t['focus']}")
                print(f"timing: trigger {t['released'] - t['start']:.2f} s, "
                      f"until ready {t['ready'] - t['released']:.2f} s, "
                      f"download {t['downloaded'] - t['ready']:.2f} s")
                print(f"saved: {path}")
        except Exception as e:                            # noqa: BLE001 (COM, struct, CameraError)
            print(f"camera error: {type(e).__name__}: {e}")
            return 1
        finally:
            w.close()
    print(f"log: {log.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
