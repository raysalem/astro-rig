import io

import pytest
from PIL import Image

from astro_rig.camera import CameraError, SonyCamera
from astro_rig.sim.camera import SimCamera
from camera_guard import no_hardware  # noqa: F401  (autouse)


def quick(**kw):
    delays = []
    return SimCamera(sleep=delays.append, scale=8, **kw), delays


def test_same_public_methods_as_the_real_one():
    def public(cls):
        return {n for n, v in vars(cls).items() if not n.startswith("_") and callable(v)}
    assert public(SimCamera) == public(SonyCamera)


def test_live_frames_are_jpegs_and_change():
    cam, delays = quick()
    a, b = cam.live_frame(), cam.live_frame()
    assert a.startswith(b"\xff\xd8\xff") and a != b and Image.open(io.BytesIO(a)).size == (1024, 680)
    assert delays == [pytest.approx(1 / 23)] * 2


def test_shot_honours_settings_and_carries_exif():
    cam, delays = quick()
    cam.apply({"shutter": "4", "iso": "800", "fnumber": "4", "size": "S"})
    shot = cam.shoot()
    assert Image.open(io.BytesIO(shot.jpeg)).size == (594, 396)
    assert (shot.exposure_s, shot.iso, shot.fnumber, shot.focal_mm) == (4.0, 800, 4.0, 20.0)
    assert shot.lens and shot.taken_at[10] == "T" and shot.name == "SIM00001.JPG"
    assert delays[-1] > 4


def test_exposure_changes_brightness():
    cam, _ = quick()

    def brightness():
        return sum(Image.open(io.BytesIO(cam.live_frame())).histogram()[i] * i for i in range(256))
    before = brightness()
    cam.apply({"shutter": "8"})
    assert brightness() > 1.5 * before


def test_full_size():
    cam = SimCamera(sleep=lambda _s: None)
    cam.apply({"size": "S"})
    assert Image.open(io.BytesIO(cam.shoot().jpeg)).size == (4752, 3168)


def test_bad_values_change_nothing():
    cam, _ = quick()
    before = cam.settings()
    for changes in ({"iso": "100", "shutter": "99"}, {"iso": "100", "shutter": "3"}, {"zoom": "1"}):
        with pytest.raises(CameraError):
            cam.apply(changes)
    assert cam.settings() == before


def test_failures_on_request():
    cam, _ = quick(fail={"shoot"})
    with pytest.raises(CameraError, match="shoot"):
        cam.shoot()
    cam.fail = {"status"}
    assert cam.shoot().jpeg
    with pytest.raises(CameraError):
        cam.status()
    cam.close()
    with pytest.raises(CameraError, match="closed"):
        cam.settings()


def test_the_simulator_has_jpeg_only_and_its_quality_counts():
    cam, _ = quick()
    assert cam.choices()["format"] == ["jpeg"] and cam.shoot().raw is None
    with pytest.raises(CameraError, match="format: the camera does not offer"):
        cam.apply({"format": "raw+jpeg"})
    sizes = []
    for quality in ("extra fine", "fine", "standard"):
        cam.apply({"quality": quality})
        sizes.append(len(cam.shoot().jpeg))
    assert sizes == sorted(sizes, reverse=True)
