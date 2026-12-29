"""Naming and labels on the made-up sky."""
import io
from datetime import datetime, timezone

import numpy as np
import pytest
from PIL import Image

import synthetic_sky as sky
from astro_id.core import identify
from astro_id.core import solve as engine
from astro_rig import annotate as A
from astro_rig.solving import Solver
from test_solving import SHOT, astap, catalogue, no_network  # noqa: F401 (fixtures)

NOW = datetime(2026, 12, 21, 5, tzinfo=timezone.utc)


@pytest.fixture
def bodies(monkeypatch):
    """No ephemeris file: ``spots`` places bodies on the frame, everything else is far outside it."""
    spots = {"uranus barycenter": (80.0, 8.0)}

    def where(key, times, site):
        ra, dec = spots.get(key, (264.0, -3.0))
        return np.full(len(times), ra), np.full(len(times), dec), None
    monkeypatch.setattr(identify, "body_positions", where)
    monkeypatch.setattr(identify, "body_magnitude", lambda key, t, fallback: fallback)
    return spots


def test_payload_tags_and_picture(catalogue, astap, bodies):  # noqa: F811
    jpeg = sky.photo()
    solved = Solver().solve(jpeg, SHOT)
    out = A.annotate(solved.solution, NOW, jpeg=jpeg)
    p = out.payload
    assert p["version"] == 1 and p["source"] == "astro-id" and p["image"] == {"width": sky.W, "height": sky.H}
    by_name = {i["label"]: i for i in p["items"]}
    assert {"Orion", "Orion's Belt", "Alnilam"} <= set(by_name)
    x, y = engine.safe_world2pix(sky.true_wcs(), *[[v] for v in sky.BELT[26311][:2]], sky.W, sky.H)
    assert by_name["Alnilam"]["x"] == pytest.approx(x[0], abs=1.5)
    assert by_name["Alnilam"]["y"] == pytest.approx(y[0], abs=1.5)
    assert "orion" in out.tags() and "orion's belt" in out.tags()
    assert "Uranus" not in by_name and out.left_out == ("Uranus",)     # nothing there, clock not confirmed
    sure = A.annotate(solved.solution, NOW, jpeg=jpeg, clock_confirmed=True)
    assert "held" not in {i["label"]: i for i in sure.payload["items"]}["Uranus"] and sure.left_out == ()

    picture = Image.open(io.BytesIO(A.draw(jpeg, out, width=1500)))
    plain = Image.open(io.BytesIO(jpeg)).resize(picture.size)
    assert picture.format == "JPEG" and picture.size == (1500, 1000)
    assert np.abs(np.asarray(picture, float) - np.asarray(plain, float)).max() > 100


def test_refusals(catalogue, astap):  # noqa: F811
    solved = Solver().solve(sky.photo(), SHOT)
    with pytest.raises(ValueError, match="time zone"):
        A.annotate(solved.solution, datetime(2026, 12, 21))
    with pytest.raises(ValueError, match="not solved"):
        A.annotate(None, NOW)
    (catalogue / "NGC.csv").unlink()
    assert [f.name for f in A.missing_files()] == ["NGC.csv"]
    with pytest.raises(A.MissingData, match="NGC.csv"):
        A.annotate(solved.solution, NOW)


def with_glow(jpeg, ra, dec, radius):
    """The photo with a white disc of ``radius`` px at a sky position."""
    img = np.array(Image.open(io.BytesIO(jpeg)))
    x, y = engine.safe_world2pix(sky.true_wcs(), [ra], [dec], sky.W, sky.H)
    yy, xx = np.mgrid[:sky.H, :sky.W]
    img[(xx - x[0]) ** 2 + (yy - y[0]) ** 2 <= radius ** 2] = 255
    out = io.BytesIO()
    Image.fromarray(img).save(out, "JPEG", quality=92)
    return out.getvalue()


def test_bodies_only_the_wrong_clock_puts_there_are_not_shown(catalogue, astap, bodies):  # noqa: F811
    bodies.update({"sun": (70.0, 5.0), "moon": (84.3, -1.0), "venus": (95.0, 10.0), "mercury": (75.0, -5.0)})
    jpeg = sky.photo()                 # the "Moon" is a quarter degree from Alnilam, a bright star
    solved = Solver().solve(jpeg, SHOT)
    out = A.annotate(solved.solution, NOW, jpeg=jpeg)
    assert set(out.left_out) == {"Sun", "Moon", "Venus", "Mercury", "Uranus"}
    shown = {o.name for o in out.objects} | {i["label"] for i in out.payload["items"]}
    assert not shown & set(out.left_out) and "Alnilam" in shown
    bodies.clear()
    without = A.annotate(solved.solution, NOW, jpeg=jpeg)
    assert A.draw(jpeg, out) == A.draw(jpeg, without)


def test_a_moon_the_photo_shows_stays(catalogue, astap, bodies):  # noqa: F811
    bodies["moon"] = (92.0, 9.0)
    jpeg = with_glow(sky.photo(), 92.1, 9.05, 14)
    out = A.annotate(Solver().solve(jpeg, SHOT).solution, NOW, jpeg=jpeg)
    assert "Moon" in {o.name for o in out.objects} and "moon" not in out.tags() and out.left_out == ("Uranus",)
