"""Imported by every camera test: makes the real camera unreachable."""
import subprocess
import sys

import pytest

from astro_rig.camera import wpd


@pytest.fixture(autouse=True)
def no_hardware(monkeypatch):
    def refuse(*_a, **_k):
        pytest.fail("a test tried to reach real hardware")
    monkeypatch.setattr(wpd, "find_sony_device", refuse)
    monkeypatch.setattr(wpd.Wpd, "__init__", refuse)
    for name in ("Popen", "run"):                        # the device list comes from PowerShell
        monkeypatch.setattr(subprocess, name, refuse)
    for name in ("comtypes", "comtypes.client"):         # "import comtypes" raises
        monkeypatch.setitem(sys.modules, name, None)
