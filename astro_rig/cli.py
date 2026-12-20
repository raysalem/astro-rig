import argparse

from astro_rig.version import version_id


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="astro-rig")
    ap.add_argument("--version", action="store_true", help="print the version id")
    args = ap.parse_args(argv)
    if args.version:
        print(version_id())
        return 0
    ap.print_help()
    return 0
