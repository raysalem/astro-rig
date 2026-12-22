import argparse
from pathlib import Path

from astro_rig.version import version_id


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="astro-rig")
    ap.add_argument("--version", action="store_true", help="print the version id")
    sub = ap.add_subparsers(dest="command")
    serve = sub.add_parser("serve", help="open the control page on this computer")
    serve.add_argument("--sim", action="store_true", help="use the simulated mount and camera")
    serve.add_argument("--data", type=Path, default=Path.home() / "astro-rig",
                       help="folder for photos and camera setups (default: astro-rig in your home folder)")
    serve.add_argument("--port", type=int, default=8765, help="port on this computer (default: 8765)")
    args = ap.parse_args(argv)
    if args.version:
        print(version_id())
        return 0
    if args.command == "serve":
        from astro_rig import web
        from astro_rig.session.compose import build_session, installed_parts
        return web.serve(build_session(installed_parts(args.sim, args.data), args.data), version_id(), args.port)
    ap.print_help()
    return 0
