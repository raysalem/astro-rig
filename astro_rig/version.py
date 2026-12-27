"""Version id: astro-rig-X.Y.Z-sha (+ = uncommitted changes)."""
import subprocess
import tomllib
from importlib.metadata import version as _pkg_version
from pathlib import Path

NAME = "astro-rig"


def version_id() -> str:
    root = Path(__file__).resolve().parent.parent
    try:                                         # run from a copy of the repository: that one's own number
        num = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    except (OSError, KeyError, ValueError):
        num = _pkg_version(NAME)
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root,
                             capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=root,
                               capture_output=True, text=True, check=True).stdout.strip()
        return f"{NAME}-{num}-{sha}{'+' if dirty else ''}"
    except (OSError, subprocess.CalledProcessError):
        return f"{NAME}-{num}-nogit"
