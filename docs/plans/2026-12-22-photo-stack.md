# Photos on the page: alignment photos, the stack, every single photo

Status: in progress 2026-12-22, branch `stack-photos`.

**Goal (the owner):** see the alignment photos; see the target photos combined, during and after the run, and each one on its
own; leave bad shots out; show names on all of them; use astro-id for it, with an engine others can use too.

**Parts**
- astro-id 0.17.0 (`photo-stack`): `astro_id/combine.py`, the engine. Its plan is in that repo.
- `stacking/`: thin adapter. `solving/` and `annotate/` moved to `astro_id.core` (0.15.2), without patches.
- `session/stacking.py`: one thread that judges, adds, finishes and saves. `session/sequence.py`: the photo sequence.
- Page: the stack and "n of m used"; every photo with its verdict; names on or off everywhere.

**Kept off:** alignment, GoTo and objects with the real mount (`NOT_CHECKED`), with a test.

**Before use elsewhere:** the astro-id commit pinned here must first be in the shared astro-id repo.

**Dust check** (owner, same day): `dust/` runs astro-id's detector on the photos of a finished alignment, on its own thread. One at a time; a new alignment stops the old one before its next photo (GitHub #2, from the laptop's independent review).

**Review** (independent, 2026-12-22): no safety defect; two rounds, all stack and page findings fixed with tests. Left: several
unfinished stacks together may not all be saved within the 30 s the program takes to close.