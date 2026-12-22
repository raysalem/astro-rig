"""Naming and labels on the made-up sky."""
import io
from datetime import datetime, timezone

import numpy as np
import pytest
from PIL import Image

import synthetic_sky as sky
from astro_id import identify
from astro_id import solve as engine
from astro_rig import annotate as A
from astro_rig.solving import Solver
from test_solving import SHOT, astap, catalogue, no_network  # noqa: F401 (fixtures)

NOW = datetime(2026, 12, 21, 5, tzinfo=timezone.utc)


@pytest.fixture
def bodies(monkeypatch):
    """No ephemeris file: Uranus on the frame, everything else far outside it."""
    def where(key, times, site):
        ra, dec = (80.0, 8.0) if key == "uranus barycenter" else (264.0, -3.0)
        return np.full(len(times), ra), np.full(len(times), dec), None
    monkeypatch.setattr(identify, "body_positions", where)
    monkeypatch.setattr(identify, "body_magnitude", lambda key, t, fallback: fallback)


def test_payload_tags_and_picture(catalogue, astap, bodies):  # noqa: F811
    jpeg = sky.photo()
    solved = Solver().solve(jpeg, SHOT)
    out = A.annotate(solved.solution, NOW, jpeg=jpeg)
    p = out.payload
    assert p["version"] == 1 and p["source"] == "astro-id" and p["image"] == {"width": sky.W, "height": sky.H}
    by_name = {i["label"]: i for i in p["items"]}
    assert {"Orion", "Orion's Belt", "Alnilam", "Uranus"} <= set(by_name)
    x, y = engine.safe_world2pix(sky.true_wcs(), *[[v] for v in sky.BELT[26311][:2]], sky.W, sky.H)
    assert by_name["Alnilam"]["x"] == pytest.approx(x[0], abs=1.5)
    assert by_name["Alnilam"]["y"] == pytest.approx(y[0], abs=1.5)
    assert "orion" in out.tags() and "orion's belt" in out.tags()
    assert by_name["Uranus"]["held"] == "clock" and "uranus" not in out.tags()     # clock not confirmed
    sure = A.annotate(solved.solution, NOW, jpeg=jpeg, clock_confirmed=True)
    assert "held" not in {i["label"]: i for i in sure.payload["items"]}["Uranus"]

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
