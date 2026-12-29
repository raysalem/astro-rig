"""Each package may import only what docs/plans/2026-12-21-gui.md allows."""
import ast
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent / "astro_rig"
ALLOWED = {
    "mount": set(), "camera": set(), "solving": set(), "pointing": set(),
    "annotate": {"solving"}, "stacking": {"solving"}, "dust": {"solving"}, "sim": {"mount", "camera"},
    "session": {"mount", "camera", "solving", "annotate", "stacking", "dust", "pointing", "sim"},
    "web": {"session"},
}


def our_imports(path: Path) -> set[str]:
    """Top-level parts of astro_rig that a file imports, relative imports included."""
    here = ("astro_rig", *path.relative_to(ROOT).with_suffix("").parts)
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ".".join(here[:-node.level]) if node.level else ""
            mod = ".".join(x for x in (base, node.module) if x)
            names = [mod, *(f"{mod}.{a.name}" for a in node.names)]
        for n in names:
            parts = n.split(".")
            assert parts[0] != "spikes", f"{path} imports spikes"
            if parts[0] == "astro_rig" and len(parts) > 1 and parts[1] in ALLOWED:
                found.add(parts[1])
    return found


def test_every_package_is_listed():
    assert {p.name for p in ROOT.iterdir() if p.is_dir() and p.name != "__pycache__"} <= set(ALLOWED)


def test_imports_follow_the_plan():
    for path in ROOT.glob("*/**/*.py"):
        part = path.relative_to(ROOT).parts[0]
        extra = our_imports(path) - ALLOWED[part] - {part}
        assert not extra, f"{path.relative_to(ROOT)} may not import {sorted(extra)}"


# astro-id (vendor/astro-id): only its library, and only through one small module per package.
ASTRO_ID_USERS = {"solving/_astro_id.py", "annotate/_astro_id.py", "stacking/_astro_id.py", "dust/_astro_id.py"}
ASTRO_ID_PARTS = {"core", "imageio", "combine", "dust"}


def astro_id_imports(path: Path) -> set[str]:
    """astro_id modules a file imports ("" for the bare package)."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            names = [f"astro_id.{a.name}" for a in node.names] if node.module == "astro_id" else [node.module]
        else:
            continue
        found |= {n.partition(".")[2] for n in names if n.split(".")[0] == "astro_id"}
    return found


def test_astro_id_is_used_as_a_library_in_four_places_only():
    for path in ROOT.glob("**/*.py"):
        found = astro_id_imports(path)
        if path.relative_to(ROOT).as_posix() in ASTRO_ID_USERS:
            extra = {m for m in found if m.split(".")[0] not in ASTRO_ID_PARTS}
            assert not extra, f"{path} imports astro_id {sorted(extra)}"
        else:
            assert not found, f"{path} must not import astro_id"


@pytest.mark.parametrize("part", ["annotate", "stacking", "dust"])
def test_astro_id_app_parts_are_not_loaded(part):
    if part == "dust":
        pytest.importorskip("astro_id.dust", reason="this astro-id in vendor/ has no dust check yet")
    code = (f"import sys, astro_rig.{part}; "
            "print([m for m in sys.modules if m.startswith(('astro_id.facet', 'astro_id.cli', 'astro_id.session', 'astro_id.catalogs', "
            "'astro_id.sources', 'requests', 'rawpy', 'mcp'))])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT.parent)
    assert out.stdout.strip() == "[]", out.stdout + out.stderr
