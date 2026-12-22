"""Each package may import only what docs/plans/2026-12-21-gui.md allows."""
import ast
from pathlib import Path

ROOT = Path(__file__).parent.parent / "astro_rig"
ALLOWED = {
    "mount": set(), "camera": set(), "solving": set(), "pointing": set(),
    "annotate": {"solving"}, "sim": {"mount", "camera"},
    "session": {"mount", "camera", "solving", "annotate", "pointing", "sim"},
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

