import re
from importlib.metadata import version

from astro_rig.version import version_id


def test_version_id_shape():
    v = version_id()
    assert v.startswith(f"astro-rig-{version('astro-rig')}-")
    assert re.fullmatch(r"astro-rig-\d+\.\d+\.\d+-([0-9a-f]{7,}\+?|nogit)", v)
