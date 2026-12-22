"""Raw PTP transactions over the Windows MTP driver's vendor-extension commands (WPD).

Copied from spikes/camera_probe.py. Importing this module touches nothing; COM is initialised
when a Wpd is created, on the calling thread, and the object must stay on that thread.
"""
from __future__ import annotations

import ctypes
import time

from .ptp import CameraError

WPD_DEVICE_IFACE = "{6ac27878-a6fa-4155-ba85-f98f491d4f33}"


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

    def __init__(self, device_id: str, log=None):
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
        self.note(f"opened {device_id}")

    def note(self, s: str) -> None:
        if self.log is None:
            return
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
        self.note(f"   op 0x{op:04X} -> response 0x{rc:04X}")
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
            self.note(f"   op 0x{op:04X}: END_DATA_TRANSFER after a failure also failed: {e}")

    def read(self, op: int, *params: int) -> tuple[int, bytes]:
        """PTP transaction with a data-in phase; returns (response code, data).

        Raises CameraError if fewer bytes arrive than the camera announced.
        """
        self.note(f"op 0x{op:04X} {[hex(p) for p in params]} (data in)")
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
        self.note(f"op 0x{op:04X} {[hex(p) for p in params]} (data out {payload.hex(' ')})")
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
            self.note("closed")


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
