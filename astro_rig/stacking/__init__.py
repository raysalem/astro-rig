"""One picture from many photos, by astro-id's engine as it is (``astro_id.combine``)."""
from ._astro_id import PhotoStack, Verdict

__all__ = ["Verdict", "new_stack"]


def new_stack(solve=None) -> PhotoStack:
    """``solve(path, cancel)`` gives an astro-id solution or None: asked for the first good photo, and for one whose
    stars do not match."""
    return PhotoStack(solve)
