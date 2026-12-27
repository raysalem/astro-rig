"""The Sony body over PTP: connect, settings, live view, one shot.

COM belongs to a thread: create the SonyCamera and call every method, close() included, on
one and the same thread (the session's camera thread). Calls from another thread are refused.
"""
from __future__ import annotations

import functools
import struct
import threading
import time
from typing import Mapping, NamedTuple

from . import ptp, values, wpd
from .ptp import CameraError, IncompleteShot
from .shot import Shot, read_shot

EXPOSURE_MODES = {1: "M", 2: "P", 3: "A", 4: "S"}       # standard PTP; 1 = M is measured
JPEG_START = b"\xff\xd8\xff"
MAX_FILES = 4                                           # of one shot; it has one or two


class _File(NamedTuple):
    name: str
    data: bytes
    raw: bool


def _public(method):
    """Every public call: right thread, still open, and only CameraError comes out."""
    @functools.wraps(method)
    def call(self, *args, **kwargs):
        if threading.get_ident() != self._thread:
            raise CameraError("the camera was opened on another thread; use it only there")
        if self._w is None:
            raise CameraError("the camera is closed")
        try:
            return method(self, *args, **kwargs)
        except CameraError:
            raise
        except Exception as e:                            # noqa: BLE001 (COM, struct)
            raise CameraError(f"{method.__name__}: {type(e).__name__}: {e}") from e
    return call


class SonyCamera:
    """A connected body. `transport` (read/write/note/close) is for tests; by default WPD."""

    wait_s = 5.0                                          # for a lock to end and a setting to read back
    gap_s = 10.0                                          # for the next file of the same shot

    def __init__(self, device_id: str | None = None, log=None, transport=None):
        self._thread = threading.get_ident()
        self._model = "Sony camera"
        try:
            self._w = transport if transport is not None else wpd.Wpd(device_id or wpd.find_sony_device(), log)
        except CameraError:
            raise
        except Exception as e:                            # noqa: BLE001
            raise CameraError(f"cannot open the camera: {type(e).__name__}: {e}") from e
        try:
            self.protocol = self._connect()
            self._wait_ready()
        except Exception as e:                            # noqa: BLE001
            w, self._w = self._w, None
            try:
                w.close()
            except Exception:                             # noqa: BLE001 (keep the first error)
                pass
            if isinstance(e, CameraError):
                raise
            raise CameraError(f"cannot connect to the camera: {type(e).__name__}: {e}") from e

    # ---- PTP helpers -------------------------------------------------------

    @staticmethod
    def _ok(rc: int, what: str) -> None:
        if rc != ptp.RC_OK:
            raise CameraError(f"{what}: PTP response 0x{rc:04X}")

    def _read(self, what: str, op: int, *params: int) -> bytes:
        rc, data = self._w.read(op, *params)
        self._ok(rc, what)
        return data

    def _connect(self) -> int:
        self._read("SDIO connect 1", ptp.OC_SONY_SDIO_CONNECT, 1, 0, 0)
        self._read("SDIO connect 2", ptp.OC_SONY_SDIO_CONNECT, 2, 0, 0)
        info = self._read("GetExtDeviceInfo", ptp.OC_SONY_GET_EXT_DEVICE_INFO, ptp.SONY_PROTOCOL_3, 1)
        version = struct.unpack_from("<H", info, 0)[0] if len(info) >= 2 else 0
        self._read("SDIO connect 3", ptp.OC_SONY_SDIO_CONNECT, 3, 0, 0)
        rc = self._w.write(ptp.OC_SONY_SET_EXT_PROP, b"\x01", ptp.DPC_PRIORITY_MODE)   # PC has priority
        if rc != ptp.RC_OK:
            self._w.note(f"   priority mode not set (0x{rc:04X}); continuing")
        try:                                              # UNVERIFIED on the body; the name is only a label
            self._model = ptp.parse_device_model(self._read("GetDeviceInfo", ptp.OC_GET_DEVICE_INFO)) or self._model
        except Exception as e:                            # noqa: BLE001
            self._w.note(f"   model name not read: {e}")
        return version

    def _wait_ready(self) -> bool:
        """Just after the connection the body reports values that are not its own (seen 2026-12-22: focus "mf"
        while it was on AF-A). The shutter speed tells when that is over."""
        until = time.monotonic() + self.wait_s
        while self._props().get(ptp.DPC_SHUTTER_SPEED) == values.SHUTTER_UNKNOWN:
            if time.monotonic() > until:
                self._w.note("   the camera still reports no shutter speed")
                return False
            time.sleep(0.1)
        return True

    def _descs(self) -> dict[int, ptp.PropDesc]:
        return ptp.parse_sony_descs(self._read("GetAllExtDevicePropInfo", ptp.OC_SONY_GET_ALL_EXT_PROPS))

    def _props(self) -> dict[int, object]:
        return {code: d.current for code, d in self._descs().items()}

    # ---- status and settings ----------------------------------------------

    @_public
    def status(self) -> Mapping[str, object]:
        d = self._descs()
        cur = {code: desc.current for code, desc in d.items()}
        mode = cur.get(ptp.DPC_EXPOSURE_MODE)
        name = EXPOSURE_MODES.get(mode) or ("unknown" if mode is None else f"0x{mode:X}")
        # UNVERIFIED: 0xD218 as signed percent (it read 98 once).
        battery = cur.get(ptp.DPC_BATTERY)
        if not (isinstance(battery, int) and 0 <= battery <= 100):
            battery = None
        iso = d.get(ptp.DPC_ISO)
        waiting = (cur.get(ptp.DPC_OBJECT_IN_MEMORY) or 0) >= 0x8000
        return {"model": self._model, "mode": name, "battery_pct": battery,
                "focus": values.text_for("focus", cur.get(ptp.DPC_FOCUS_MODE)),
                "busy": waiting or (name == "M" and iso is not None and iso.enabled != ptp.ENABLED)}

    def _settings(self) -> dict[str, str]:
        cur = self._props()
        out = {s.name: values.text_for(s.name, cur.get(s.prop)) for s in values.SETTINGS.values()}
        return {name: text for name, text in out.items() if text is not None}

    @_public
    def settings(self) -> Mapping[str, str]:
        """A setting the body does not report, or whose value has no text (bulb), is left out."""
        return self._settings()

    @_public
    def choices(self) -> Mapping[str, list[str]]:
        d = self._descs()
        out = {}
        for s in values.SETTINGS.values():
            desc = d.get(s.prop)
            texts = (values.text_for(s.name, c) for c in (desc.choices if desc else ()))
            out[s.name] = list(dict.fromkeys(t for t in texts if t is not None))
        return out

    @_public
    def apply(self, changes: Mapping[str, str]) -> Mapping[str, str]:
        """Every value is checked before the first write; a failure leaves the earlier ones set."""
        try:
            wanted = {name: values.code_for(name, text) for name, text in changes.items()}
        except ValueError as e:
            raise CameraError(str(e)) from None
        if not self._wait_ready():                        # else "already set" could be false
            raise CameraError("the camera does not report its settings yet: check that the dial is on M, "
                              "wait a moment and try again")
        self._apply(wanted)
        off = self._not_kept(wanted)
        if off:                                           # one setting can change another: once more, then say so
            self._apply({name: wanted[name] for name in off})
            off = self._not_kept(wanted)
        if off:
            raise CameraError("; ".join(f"{name}: asked for {values.text_for(name, wanted[name])}, the camera went "
                                        f"back to {got}" for name, got in off.items()))
        return self._settings()

    def _not_kept(self, wanted: Mapping[str, int]) -> dict[str, str | None]:
        now = self._settings()
        return {name: now.get(name) for name, code in wanted.items() if now.get(name) != values.text_for(name, code)}

    def _apply(self, wanted: Mapping[str, int]) -> None:
        order = list(values.SETTINGS.values())            # a fixed order, whatever the caller's
        if wanted.get("format") == values.FORMAT["raw"]:  # UNVERIFIED: with RAW only the body may lock the JPEG's
            order.sort(key=lambda s: s.name == "format")  # size and quality, so those go first
        for s in order:
            if s.name not in wanted:
                continue
            code = wanted[s.name]
            desc = self._descs().get(s.prop)
            text = values.text_for(s.name, code)
            for offered in (desc.choices if desc else ()):    # prefer the body's own encoding of it
                if values.text_for(s.name, offered) == text:
                    code = offered
                    break
            try:
                self._set_prop(s.prop, code, s.name)
            except CameraError as e:
                raise e if s.name in str(e) else CameraError(f"{s.name}: {e}") from e

    def _set_prop(self, prop: int, value: int, name: str) -> None:
        """Set one property and return only once the body reports it.

        The response code is not proof: a locked body answers OK and ignores the write.
        """
        def reads_as_wanted(got: object) -> bool:
            return got == value or values.text_for(name, got) == values.text_for(name, value)

        until = time.monotonic() + self.wait_s
        while True:                                       # the body locks everything briefly after a shot
            desc = self._descs().get(prop)
            if desc is None:
                raise CameraError(f"{name}: the camera does not report 0x{prop:04X}")
            if reads_as_wanted(desc.current):
                return
            if desc.enabled == ptp.ENABLED or time.monotonic() > until:
                break
            time.sleep(0.1)
        if desc.enabled != ptp.ENABLED:
            mode = self._props().get(ptp.DPC_EXPOSURE_MODE)
            raise CameraError(f"{name} is locked by the camera (exposure mode {mode}; 1 = M: is the dial on M?)")
        self._ok(self._w.write(ptp.OC_SONY_SET_EXT_PROP, struct.pack(ptp.DT_FMT[desc.dtype], value), prop),
                 f"set {name}")
        until = time.monotonic() + self.wait_s
        while True:
            got = self._props().get(prop)
            if reads_as_wanted(got):
                return
            if time.monotonic() > until:
                raise CameraError(f"{name}: asked for {values.text_for(name, value)}, the camera still reports "
                                  f"{values.text_for(name, got) or got}")
            time.sleep(0.05)

    # ---- pictures ----------------------------------------------------------

    @_public
    def live_frame(self) -> bytes | None:
        rc, data = self._w.read(ptp.OC_GET_OBJECT, ptp.LIVE_HANDLE)
        if rc == ptp.RC_ACCESS_DENIED:                    # polled faster than the body makes frames
            return None
        self._ok(rc, "live view")
        start = data.find(JPEG_START)
        return data[start:] if start >= 0 else None

    def _button(self, code: int, pressed: bool) -> None:
        self._ok(self._w.write(ptp.OC_SONY_CONTROL_DEVICE, struct.pack("<H", 2 if pressed else 1), code),
                 f"button 0x{code:04X}")

    @_public
    def shoot(self, wait_s: float | None = None, focus_s: float = 1.5) -> Shot:
        start = time.monotonic()
        before = self._props()
        if (before.get(ptp.DPC_OBJECT_IN_MEMORY) or 0) >= 0x8000:
            raise CameraError("a previous image is still waiting in the camera; reconnect the USB cable")
        file_type = before.get(ptp.DPC_FILE_TYPE)
        if file_type == values.FORMAT["raw"]:             # the program needs a JPEG to show and to solve
            raise CameraError("the camera saves RAW only: set the file type to RAW + JPEG or JPEG")
        if wait_s is None:                                # exposure, the same again for noise reduction, margin
            wait_s = 35.0 + 2 * values.exposure_seconds(before.get(ptp.DPC_SHUTTER_SPEED))
        manual = before.get(ptp.DPC_FOCUS_MODE) == values.FOCUS["mf"]
        focus = "manual" if manual else "auto"
        try:
            self._button(ptp.DPC_SHUTTER_HALF, True)
            self._button(ptp.DPC_SHUTTER_FULL, True)
            if manual:
                time.sleep(0.2)
            else:                                         # AF: the body fires only once focus locks
                until = time.monotonic() + focus_s
                focus = "auto, not found"
                while time.monotonic() < until:
                    if self._props().get(ptp.DPC_FOCUS_FOUND) in (2, 3):
                        focus = "auto, found"
                        break
                    time.sleep(0.05)
        finally:                                          # always release both buttons
            failed = []
            for code in (ptp.DPC_SHUTTER_FULL, ptp.DPC_SHUTTER_HALF):
                try:
                    self._button(code, False)
                except Exception as e:                    # noqa: BLE001
                    failed.append(f"0x{code:04X}")
                    self._w.note(f"   release 0x{code:04X} failed: {e}")
        if failed:
            raise CameraError(f"shutter release failed for {', '.join(failed)}: "
                              "switch the camera off and on before the next shot")
        deadline = time.monotonic() + wait_s
        while True:
            v = self._props().get(ptp.DPC_OBJECT_IN_MEMORY) or 0
            if v >= 0x8000:
                break
            if time.monotonic() > deadline:
                hint = " (autofocus did not lock: use manual focus, or aim at something with detail)" \
                    if focus.endswith("not found") else ""
                raise CameraError(f"no image after {wait_s:.0f} s (0xD215 = 0x{v:04X}, focus {focus}){hint}")
            time.sleep(0.2)
        want_raw = file_type == values.FORMAT["raw+jpeg"]
        files, problem = self._fetch(want_raw)
        self._w.note(f"shot {', '.join(f'{f.name}: {len(f.data)} bytes' for f in files)}, focus {focus}, "
                     f"{time.monotonic() - start:.2f} s")
        raws, jpegs = [f for f in files if f.raw], [f for f in files if not f.raw]
        if len(jpegs) == 1 and (len(raws) == 1 or not raws and not want_raw):
            raw = raws[0] if raws else None
            return read_shot(jpegs[0].data, jpegs[0].name, raw and raw.data, raw and raw.name)
        why = f" ({problem})" if problem else ""
        if not jpegs and len(raws) == 1:
            text = f"the camera sent the RAW but not its JPEG{why}"
        elif not raws and len(jpegs) == 1:
            text = f"the camera sent the JPEG but not its RAW{why}"
        else:
            text = f"the camera sent {len(files)} files for one photo: set its drive mode to single shooting{why}"
        raise IncompleteShot(text, tuple((f.name, f.data) for f in files))

    def _fetch(self, want_raw: bool) -> tuple[list[_File], str]:
        """All files of the shot, and why there are not more. They come one after the other through one handle, the RAW
        first, and what is not fetched blocks the next shot. A file that is here is never lost to a later error."""
        files: list[_File] = []
        problem = ""
        until = time.monotonic() + self.gap_s
        while len(files) < MAX_FILES:
            complete = any(not f.raw for f in files) and (not want_raw or any(f.raw for f in files))
            try:
                if (self._props().get(ptp.DPC_OBJECT_IN_MEMORY) or 0) >= 0x8000:
                    got = self._fetch_file()
                    if got not in files:                  # else the body still offers the one just fetched
                        files.append(got)
                        problem, until = "", time.monotonic() + self.gap_s
                        continue
                elif complete:
                    break
            except Exception as e:                        # noqa: BLE001 (COM, struct)
                problem = str(e) or type(e).__name__
                self._w.note(f"   file {len(files) + 1} of the shot: {problem}")
                if complete:
                    break
            if time.monotonic() > until:
                break
            time.sleep(0.1)
        if not files:
            raise CameraError(problem or "the photo was gone before it could be fetched")
        return files, problem

    def _fetch_file(self) -> _File:
        info = ptp.parse_object_info(self._read("GetObjectInfo", ptp.OC_GET_OBJECT_INFO, ptp.SHOT_HANDLE))
        data = self._read("GetObject", ptp.OC_GET_OBJECT, ptp.SHOT_HANDLE)
        if info["size"] and len(data) != info["size"]:
            raise CameraError(f"download incomplete: {len(data)} of {info['size']} bytes")
        raw = info["format"] == ptp.FORMAT_ARW or info["filename"].lower().endswith(".arw")
        return _File(info["filename"] or ("frame.arw" if raw else "frame.jpg"), data, raw)

    def close(self) -> None:
        if self._w is None:
            return
        if threading.get_ident() != self._thread:
            raise CameraError("the camera was opened on another thread; close it there")
        w, self._w = self._w, None
        try:
            w.close()
        except Exception as e:                            # noqa: BLE001
            raise CameraError(f"close: {type(e).__name__}: {e}") from e
