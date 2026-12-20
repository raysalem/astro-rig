from astro_rig.version import version_id


def test_version_id_shape():
    v = version_id()
    assert v.startswith("astro-rig-0.1.0-")
