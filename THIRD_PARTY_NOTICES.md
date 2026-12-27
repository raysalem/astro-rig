# Credits and third-party notices

astro-rig's own code is MIT-licensed (see [LICENSE](LICENSE)). It builds on the work below. Each item keeps its own licence.

## Data in this repository
- **OpenNGC**, (c) Mattia Verga and contributors, https://github.com/mattiaverga/OpenNGC, CC BY-SA 4.0. Deep-sky positions, sizes and magnitudes in `astro_rig/pointing/objects.py`. That table stays under CC BY-SA 4.0 although the code is MIT: keep the credit, and share changes to the table under the same terms.
- **d3-celestial**, (c) Olaf Frohn, https://github.com/ofrohn/d3-celestial, BSD-3-Clause. Bright-star data (based on Hipparcos), and the cross-check of the deep-sky positions.

## Used, not stored here
- **astro-id** (git submodule `vendor/astro-id`, MIT): plate solving and labels. The catalogues it downloads have their own credits, listed in its `THIRD_PARTY_NOTICES.md`.
- **ASTAP** by Han Kleijn, https://www.hnsky.org/astap.htm, MPL 2.0, and its star databases: the plate solver. Installed by the user.
- Python libraries: astropy, NumPy, SciPy, Skyfield, Pillow, FastAPI, Uvicorn, websockets, pySerial, comtypes.

## Protocol references (facts only, no code taken)
- **INDI** celestronaux driver, https://github.com/indilib/indi-3rdparty, LGPL-2.1: Celestron AUX packets and commands.
- **libgphoto2** `camlibs/ptp2`, https://github.com/gphoto/libgphoto2, LGPL: Sony PTP vendor commands.
- Celestron's NexStar communication protocol document: hand control commands.

Celestron, NexStar and Sony are trademarks of their owners; astro-rig is not affiliated with them.

## GeoNames

`astro_rig/session/towns.tsv.gz` is made from the `cities5000` list of [GeoNames](https://www.geonames.org/), licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Changed: parts of towns left out, only the name, the state or
country and rounded coordinates kept.
