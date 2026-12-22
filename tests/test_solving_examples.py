"""Real solves of astro-id's example photos. They are not ours to ship: set ASTRO_ID_EXAMPLES to that folder.

Needs ASTAP with W08. Without the Hipparcos file the solves are checked against ASTAP's own W08 stars instead, and
the names cannot be checked (that test then says which files are missing)."""
import json
import os
import tomllib
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pytest

import synthetic_sky as sky
from astro_id import solve as engine
from astro_id.imageio import read_exif
from astro_id.timeutil import parse_offset
from astro_rig import annotate as A
from astro_rig.solving import HIPPARCOS, Solver, missing

FOLDER = Path(os.environ.get("ASTRO_ID_EXAMPLES") or "missing")
pytestmark = pytest.mark.skipif(not (FOLDER / "expected.json").is_file(), reason="ASTRO_ID_EXAMPLES is not set")
NAMES = ["01-cassiopeia-perseus", "02-milky-way-cepheus", "03-dawn-orion-sirius", "04-orion-rising",
         "05-dawn-jupiter-mars"]


def expected(name):
    return json.loads((FOLDER / "expected.json").read_text(encoding="utf-8"))["files"][f"{name}.jpg"]


@pytest.fixture
def star_catalogue(monkeypatch, tmp_path):
    exe, db = engine.find_astap()
    if exe is None or "w08" not in engine.available_databases(db):
        pytest.skip("ASTAP with W08 is not installed")
    if missing([HIPPARCOS]):       # W08: 4 bytes, then magnitude x 10, RA, Dec (radians) per star
        mag, ra, dec = np.fromfile(db / "w08_0101.001", "<f4", offset=4).reshape(-1, 3).T.astype(float)
        zero = np.zeros(len(mag))
        np.savez(tmp_path / "hipparcos.npz", hip=-1 - np.arange(len(mag)), ra=np.degrees(ra), dec=np.degrees(dec),
                 vmag=mag / 10, pmra=zero, pmdec=zero)
        monkeypatch.setenv("ASTRO_ID_DATA", str(tmp_path))
    sky.forget()
    yield
    sky.forget()


@pytest.mark.parametrize("name", NAMES)
def test_solves_like_astro_id(name, star_catalogue):
    r = Solver(limit_s=60).solve((FOLDER / f"{name}.jpg").read_bytes())
    assert (r.ok, r.grade) == (expected(name)["solved"], expected(name)["grade"]), (r.reason, r.log)
    assert r.stars > 500 and r.residual_px < 0.5 and 85 < r.width_deg < 88


@pytest.mark.parametrize("name", NAMES)
def test_names_like_astro_id(name):
    if A.missing_files():
        pytest.skip("catalogue files missing: " + ", ".join(f.name for f in A.missing_files()))
    photo = FOLDER / f"{name}.jpg"
    folder = tomllib.loads((FOLDER / "astro-id.toml").read_text(encoding="utf-8"))["folder"]
    taken = read_exif(photo).datetime_original + parse_offset(folder["clock_offset"])
    site = A.Site(folder["site"]["lat"], folder["site"]["lon"], folder["site"]["elev_m"])
    jpeg = photo.read_bytes()
    r = Solver(limit_s=60).solve(jpeg)
    out = A.annotate(r.solution, taken.replace(tzinfo=ZoneInfo(folder["timezone"])), site, jpeg=jpeg,
                     clock_confirmed=True)
    assert set(expected(name)["tags"]) <= set(out.tags(80))
    assert set(out.tags(85)) <= set(expected(name)["tags"]) | set(expected(name)["borderline"])
