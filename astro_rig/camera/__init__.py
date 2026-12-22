"""Sony camera over USB: PTP parsing, WPD transport, camera control and saved setups.

SonyCamera must be opened and used on one and the same thread (COM).
"""
from .ptp import CameraError
from .setups import SetupError, SetupStore
from .shot import Shot, read_shot
from .sony import SonyCamera

__all__ = ["CameraError", "SetupError", "SetupStore", "Shot", "SonyCamera", "read_shot"]
