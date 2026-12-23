"""A made-up night sky with a known position, and a small catalogue folder for astro-id. No download, no ASTAP."""
import io

import numpy as np
from astropy.wcs import WCS
from PIL import Image

from astro_id.core import data, solve

BELT = {26727: (85.190, -1.943, 1.7), 26311: (84.053, -1.202, 1.7), 25930: (83.002, -0.299, 2.2)}   # Orion's Belt
W, H, FOCAL = 3000, 2000, 24.0
CENTRE, ROLL = (84.0, 3.0), 30.0
ROTATION = 210.0                   # "up" in the photo: position angle on the sky, from the matrix below


def use_catalogue(monkeypatch, folder, naming=True, stars=9000):
    """Points astro-id at a folder with ``stars`` random stars plus the Belt; with ``naming`` the other files too."""
    rng = np.random.default_rng(3)
    n = stars
    ra, dec = rng.uniform(0, 360, n), np.degrees(np.arcsin(rng.uniform(-1, 1, n)))
    mag = np.clip(7.8 + np.log10(np.maximum(rng.random(n), 1e-9)) / 0.5, 1.0, 7.8)
    hips = np.r_[np.arange(200001, 200001 + n), list(BELT)]
    belt = np.array(list(BELT.values()))
    np.savez(folder / "hipparcos.npz", hip=hips, ra=np.r_[ra, belt[:, 0]], dec=np.r_[dec, belt[:, 1]],
             vmag=np.r_[mag, belt[:, 2]], pmra=np.zeros(n + 3), pmdec=np.zeros(n + 3))
    if naming:
        (folder / "de421.bsp").write_bytes(b"not used by these tests")
        (folder / "IAU-CSN.txt").write_text(
            "Alnilam           Alnilam           HR 1903   eps Ori  46   Ori -  - 05:36:13  1.69 V  26311  37128 "
            "84.053389  -1.201919 2016-07-20\n")
        (folder / "constellationship.fab").write_text("Ori 2 26727 26311 26311 25930\n")
        head = "Name;Type;RA;Dec;MajAx;MinAx;PosAng;B-Mag;V-Mag;SurfBr;M;Common names\n"
        (folder / "NGC.csv").write_text(head + "NGC1976;Cl+N;05:35:16.48;-05:23:22.8;90;60;;4.0;4.0;;042;Great Orion Nebula\n")
        (folder / "addendum.csv").write_text(head)
    monkeypatch.setattr(data, "_MIN_BYTES", {})      # these files are far smaller than the real ones
    monkeypatch.setattr(data, "HIP_MIN_STARS", 0)
    monkeypatch.setenv("ASTRO_ID_DATA", str(folder))
    forget()


def forget():
    for fn in (data.hipparcos, data.star_names, data.constellation_lines, data.deep_sky, data.ephemeris):
        fn.cache_clear()


def true_wcs() -> WCS:
    scale = np.degrees(36.0 / W / FOCAL)
    c, s = np.cos(np.radians(ROLL)), np.sin(np.radians(ROLL))
    w = WCS(naxis=2)
    w.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    w.wcs.crval, w.wcs.crpix = list(CENTRE), [(W + 1) / 2, (H + 1) / 2]
    w.wcs.cd = scale * np.array([[-c, s], [s, c]])
    return w


def photo(faintest=7.8, sky=12.0, crowd=0) -> bytes:
    """``crowd``: that many faint stars the catalogue does not have, as every real photo shows."""
    cat = data.hipparcos()
    img = np.full((H, W), sky)
    x, y = solve.safe_world2pix(true_wcs(), cat.ra, cat.dec, W, H)
    ok = np.isfinite(x) & (x > 8) & (y > 8) & (x < W - 9) & (y < H - 9) & (cat.vmag <= faintest)
    rng = np.random.default_rng(2)
    xs, ys = np.r_[x[ok], rng.uniform(9, W - 10, crowd)], np.r_[y[ok], rng.uniform(9, H - 10, crowd)]
    g = np.arange(-6, 7)
    for a, b, m in zip(xs, ys, np.r_[cat.vmag[ok], rng.uniform(7, 8.5, crowd)]):
        i, j = round(a), round(b)
        img[j - 6:j + 7, i - 6:i + 7] += 60 * 10 ** (-0.4 * (m - 7)) * np.exp(
            -((g[None, :] + i - a) ** 2 + (g[:, None] + j - b) ** 2) / (2 * 1.3 ** 2))
    img += np.random.default_rng(1).normal(0, 2, img.shape)
    out = io.BytesIO()
    Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).convert("RGB").save(out, "JPEG", quality=92)
    return out.getvalue()
