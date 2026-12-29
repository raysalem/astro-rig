import re
import tomllib
from pathlib import Path

from astro_rig.version import version_id


def test_version_id_shape():
    project = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    v = version_id()
    assert v.startswith(f"astro-rig-{project['version']}-")
    assert re.fullmatch(r"astro-rig-\d+\.\d+\.\d+-([0-9a-f]{7,}\+?|nogit)", v)
