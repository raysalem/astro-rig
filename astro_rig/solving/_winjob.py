"""Ends a helper program when this program ends, however that happens (closed, crashed, killed).

Windows: the helper joins a job object that is closed with this process, and closing it ends its members. Elsewhere
nothing is done.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading

log = logging.getLogger("astro_rig.solving")
KILL_ON_JOB_CLOSE = 0x2000
EXTENDED_LIMIT_INFORMATION = 9

_lock = threading.Lock()
_job = None                        # one for the life of the process; never closed by hand


class _Limits(ctypes.Structure):   # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", ctypes.c_uint32),
                ("min_working_set", ctypes.c_size_t), ("max_working_set", ctypes.c_size_t),
                ("active_processes", ctypes.c_uint32), ("affinity", ctypes.c_size_t), ("priority", ctypes.c_uint32),
                ("scheduling", ctypes.c_uint32), ("io_counters", ctypes.c_uint64 * 6),
                ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t)]


def end_with_us(process) -> bool:
    """Ties a started ``subprocess.Popen`` to this process. False (and a log line) if Windows refuses."""
    if sys.platform != "win32":
        return False
    try:
        kernel = _kernel()
        with _lock:
            job = _open_job(kernel)
        if not kernel.AssignProcessToJobObject(job, int(process._handle)):
            raise ctypes.WinError(ctypes.get_last_error())
        return True
    except OSError as exc:
        if process.poll() is None:     # one that already ended needs no tie
            log.warning("ASTAP is not tied to this program: %s", exc)
        return False


def _kernel():
    from ctypes import wintypes as w

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype, k.CreateJobObjectW.argtypes = w.HANDLE, [w.LPVOID, w.LPCWSTR]
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    return k


def _open_job(kernel):
    global _job
    if _job is None:
        job = kernel.CreateJobObjectW(None, None)
        limits = _Limits(flags=KILL_ON_JOB_CLOSE)
        if not job or not kernel.SetInformationJobObject(job, EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits),
                                                         ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        _job = job
    return _job
