# TODO

- [ ] Tracking: keep each target centred while the queue shoots it, and drop "The mount does not follow the sky yet" from the page. Owner, 2026-12-26: another branch, on the laptop, has it with other fixes. Merge that branch; do not build it again here. Not on GitHub yet: the seam is `TargetQueue._shoot`.

Phases (see docs/DETAILS.md for the workflow):
- Phase 0: hardware spikes (docs/plans/2026-12-20-phase0-spikes.md).
- Phase 1: core CLI: site+time, home, goto alt/az, shoot, solve, fit the pointing model. Exit: solve-and-sync points within 1 deg.
- Phase 2: sky check: 5-shot survey and clear/blocked mask, under 5 min.
- Phase 3: sequence + live stack, viewable from a phone.
- Phase 4: object picker: Stellarium telescope-protocol stopgap, then a browser picker (Aladin Lite or Stellarium Web Engine) with the mask overlaid.
- Phase 5: generic adapters (ASCOM Alpaca, INDI, gphoto2) tested against simulators.
