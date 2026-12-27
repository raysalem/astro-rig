"""Windows: no sleep while something runs. A sleeping computer cannot stop a mount whose motors turn by themselves."""
import contextlib
import sys

_CONTINUOUS, _SYSTEM_REQUIRED = 0x80000000, 0x00000001


@contextlib.contextmanager
def awake():
    """For the calling thread. Closing the lid or an empty battery still puts the computer to sleep."""
    if sys.platform != "win32":
        yield
        return
    import ctypes
    state = ctypes.windll.kernel32.SetThreadExecutionState
    state(ctypes.c_uint(_CONTINUOUS | _SYSTEM_REQUIRED))
    try:
        yield
    finally:
        state(ctypes.c_uint(_CONTINUOUS))
