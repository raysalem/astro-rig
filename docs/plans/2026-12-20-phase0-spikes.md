# Plan: Phase 0 hardware spikes

Goal: prove the three device links before any app code. Branch: one per subtask (now `phase0-camera-settings`). Planner: Claude on the machine the devices plug into. Started 2026-12-20. Status: in progress (1, 2a, 2c and 4 done and reviewed; 4b in review; 2b partly run; 3 and 5 open).

## Big picture
1. Project: astro-rig (see AGENTS.md, docs/DETAILS.md).
2. Task: first contact with the mount and camera; results decide the adapter design.
3. Touches: `spikes/`, `tests/`, `pyproject.toml` (pytest path, version, pyserial in the dev group), `uv.lock` (version, pyserial; lock revision 3 -> 5 from a newer uv), docs/DETAILS.md (Decisions, Gotchas), docs/ISSUES.md.
4. Nearby: none.
5. Risk: mount motion with no stop path; the camera SDK licence (owner must accept it himself).

## Code read
Navigation: text search (INDI source is C++). Source: indi-3rdparty `indi-celestronaux/` at commit b462a55 (2026-12-20), files `auxproto.h`, `auxproto.cpp`, `celestronaux.h`, `celestronaux.cpp`. LGPL-2.1: we take protocol facts only, no code.
- Packet: `3B len src dst cmd data... cs`. `len` = 3 + data bytes (counts src, dst, cmd, data). `cs` = two's complement of the byte sum from `len` through the last data byte (`AUXCommand::fillBuf`, `checksum`).
- Device ids (`AUXTargets`): MB 0x01, HC 0x04, HC+ 0x0D, AZM 0x10, ALT 0x11, FOCUS 0x12, APP 0x20 (us), GPS 0xB0, WiFi 0xB5, BAT 0xB6, CHG 0xB7, LIGHT 0xBF.
- Commands (`AUXCommands`, motor boards): GET_POSITION 0x01 (reply 3 bytes), GOTO_FAST 0x02, SET_POSITION 0x04, GET_MODEL 0x05 (reply 2 bytes), SET_POS/NEG_GUIDERATE 0x06/0x07 (3-byte rate; 2-byte 0xFFFF/FFFE/FFFD = sidereal/solar/lunar), SLEW_DONE 0x13 (reply 0xFF = done), GOTO_SLOW 0x17, MOVE_POS/NEG 0x24/0x25 (1-byte rate 0-9; 0 = stop), GET_VER 0xFE (reply 4 bytes `major.minor.build16`, HC replies 2 bytes).
- Values are big-endian unsigned, 1-3 bytes (`getData`, `setData`). Positions are 24-bit: 2^24 steps per turn.
- Stop (`stopAxis`): guide rate 0 (`SET_POS_GUIDERATE 00 00 00`), then `MOVE_POS 00`.
- TCP (`tcpReadResponse`): the stream carries every bus packet, including echoes of our own commands (source APP) and traffic for other devices; the driver scans for 0x3B, frames by `len`, and keeps a partial packet for the next read. A reply is the packet from the addressed device to APP with the same command. The plan draft assumed request/reply; it is a shared bus.
- Firmware text: `formatVersionString` prints `%d.%02d.%d` from the 4 bytes (`b0.b1.(b2*256+b3)`).
- Repo: `spikes/` is not on `sys.path` under pytest; tests need `pythonpath = ["."]` in `pyproject.toml`. `tests/test_version.py` hard-codes `0.1.0`; it must read the number from package metadata so a bump does not break it.

## Subtasks
| # | Subtask | Files / symbols | Agent | Depends on | Status | Review |
|---|---|---|---|---|---|---|
| 1 | AUX packet encode/decode, stream framer, command builders, reply parsers, unit tests (no hardware) | `spikes/auxproto.py` (not `aux.py`: AUX is a reserved file name on Windows), `tests/test_aux.py` | Claude (laptop) | none | done | reviewer (Sonnet, dev-notes-reviewer instructions), pass on framing/checksum, 2026-12-20, attempt 1 |
| 2a | Mount probe script with safety (move timeout cap, Ctrl+C/stop to both axes in `finally`, altitude-drop abort, read-only mode), byte log to `captures/`; tested against a fake AUX server (no hardware) | `spikes/mount_probe.py`, `tests/test_mount_probe.py`, `tests/fake_aux.py` | Claude (laptop) | 1 | done | reviewer, changes needed 2026-12-20 attempt 1 (unhandled AuxError mid-nudge; stop not robust to a second Ctrl+C; stale statuses), fixed; re-review attempt 2 below |
| 2b | Run the probe at the scope: read-only pass, then nudge each axis 2 s at rate 7 and back; owner present | `captures/` (not committed), docs/DETAILS.md Gotchas | Claude + owner | 2a | in progress: AZM done over USB through the NexStar+ hand control's mini-USB port 2026-12-20 (owner confirmed by eye); ALT, WiFi link and a probe run over USB open | |
| 2c | Serial transport for the probe (hand-control mini-USB port: 115200 8N1, no flow control, no echo) using pyserial; `--serial COM5`; transport-independent probe logic; test the still-moving abort | `spikes/mount_probe.py`, `tests/test_mount_probe.py`, `tests/fake_aux.py`, `pyproject.toml` (pyserial in dev group) | Claude (laptop) | 2a | done 2026-12-20 (40 tests; serial path tested through pyserial `socket://` against the fake bus) | dev-notes-reviewer, pass, 2026-12-20, attempt 3 (see below) |
| 3 | Hand control on the bus: the USB runs (2b) already had the NexStar+ hand control on the bus (its mini-USB port is the link). Remaining: the WiFi-module run with and without the hand control; record what changes | `spikes/mount_probe.py` | Claude (laptop) | 2b | open | |
| 4 | Camera probe, simplest first: camera in PC Remote (USB), M mode, exposure and JPEG S set on the body; laptop triggers a standard PTP/MTP capture through the Windows WPD driver and downloads the frame; time each step. Only if Sony ignores the standard capture: Sony Camera Remote SDK (needs Sony's application form) or gphoto2 | `spikes/camera_probe.py`, `tests/test_camera_probe.py` (comtypes in the dev group) | Claude (laptop) | camera plugged in | done 2026-12-20: 5 of 6 runs shot and downloaded over USB without the SDK (9504x6336 JPEG, about 15 MB; AF lock 1.0 s, ready 1.2 s, download 0.6 s; see DETAILS); the failure was GitHub #1, fixed. Route: WIA TakePicture = Not implemented (0x80004001); Sony vendor PTP ops through the WPD MTP-extension passthrough instead, protocol facts from libgphoto2 `camlibs/ptp2` at c74dd39 (LGPL, facts only). Manual-focus shot done 2026-12-21 | dev-notes-reviewer, pass, 2026-12-20, attempt 5 (attempt 4 changes needed, fixed; see below) |
| 4b | Camera settings from the PC: `--iso --shutter --fnumber --wb --focus` on the probe; each is refused if the body locks it, written with 0x9205 and read back until it matches | `spikes/camera_probe.py` (`parse_sony_descs`, `Sony.set_prop`, value parsers), `tests/test_camera_probe.py`, docs/DETAILS.md | Claude (laptop) | 4 | in progress | |
| 5 | Solve probe: run ASTAP on the downloaded frame (needs a night frame or a saved sample) | `spikes/solve_probe.py` | Claude (laptop) | 4 | open | |

## Decisions
- 2026-12-21: settings are checked by read-back, never by the response code: a locked body answers 0x2001 (OK) and changes nothing. Settings stay on the body after the probe ends; the probe prints old -> new.
- 2026-12-20, owner asked for something simpler than the SDK: the camera spike tries plain PTP capture via the Windows built-in driver first, with settings on the camera body; the SDK becomes the fallback.
- Probe moves AZM only unless `--axes` names ALT: ALT direction is unknown and the camera may be on the arm.
- Spikes are throwaway scripts; findings go to docs/DETAILS.md Gotchas and the adapter design in the next plan.
- Subtask 2 split into 2a (code + simulator test, now) and 2b (hardware run, owner present): the owner's time at the scope goes to the run only.
- First mount run (2b) was planned with the hand control unplugged on WiFi; it happened over USB through the hand control instead (owner's setup on the day). The WiFi run without the hand control moves to subtask 3.
- Probe nudge: rate 7 (about 1 deg/s on NexStar mounts, to be measured) for 2 s, hard cap 5 s per move; each nudge is reversed by the same move the other way. Motion aborts if altitude falls more than 3 deg below its start.
- Known limits left for the adapter (review suggestions, not blocking a spike): stop acks are logged but not required; a stale reply from a timed-out request could answer a later one; the framer can stall up to 258 bytes behind a stray 0x3B.
- Replies are matched by (source = addressed device, destination = APP, command); echoes and other traffic are logged and skipped.

## Review of the whole change
- dev-notes-reviewer, changes needed, 2026-12-20, attempt 1, stop path covers all move paths and the AUX framing/checksum match the Code read; fix the unhandled AuxError in the nudge, make the stop robust to a second interrupt, update the stale plan statuses. Fixed: AuxError caught and reported; `send_stops` sends every stop packet even after a Ctrl+C or a failed packet; any stop failure retries on a new link; move clock starts before the move command; send sets its own timeout; an axis still moving after stop aborts the run. New tests: malformed reply mid-move, Ctrl+C during stop, acks with a data byte.
- dev-notes-reviewer, pass, 2026-12-20, attempt 2, attempt-1 findings fixed (AuxError handled, send_stops sends every stop and retries on a new link, plan statuses); 35 tests pass, dev-notes check clean; suggestions only: test the still-moving abort (open), tighten the Ctrl+C test (done). Watch on hardware: the still-moving check (0.3 s after stop) may fire on a decelerating axis.

- dev-notes-reviewer, pass, 2026-12-20, attempt 3 (subtask 2c), serial transport keeps the stop path (close, then emergency stop on a new endpoint; SerialException is an OSError); AZM-only default and --axes open no hole; 40 tests pass, dev-notes check clean; suggestions taken: --axes validated in the CLI before any log file, still-moving test asserts the final stop to both axes; not taken: stop acks still not required (known limit). Real COMx behaviour (pulled cable, DTR/RTS at open) is only settled at the mount.

- dev-notes-reviewer, changes needed, 2026-12-20, attempt 4 (subtask 4), parsers and shutter release are sound; fix: short or zero-length reads reported as a successful download, no END_DATA_TRANSFER after a failed transfer, DETAILS says manual-focus needs no wait but it is untested. Fixed: `read` raises on a short transfer and `shoot` checks the ObjectInfo size; every data phase ends the transfer in a failure path (`_end_quietly`) and frees the WPD buffer in `finally`; DETAILS marks the manual-focus path untested and the probe prints focus mode 0x500A (A7R IV in AF: 32773); a failed shutter release now raises; `main` reports any error type. New tests: whole/short/failed read and failed write with a fake transport. Re-run on the camera: DSC00005 OK, size matched.
- dev-notes-reviewer, pass, 2026-12-20, attempt 5 (subtask 4), attempt-4 findings fixed (short reads and size mismatch raise, END_DATA_TRANSFER on every failure path, manual-focus marked untested, failed release raises); 50 tests pass, dev-notes check clean, no owner handle or URL in tracked files; suggestions open: test shoot's size and release checks, exposure-aware image wait for long subs, a captured 0x9209 fixture.
- Owner's decision 2026-12-20: bugs go to GitHub Issues on a private repo created for Issues only (no code pushed); docs/ISSUES.md only lists them; I-1 is GitHub #1.

- dev-notes-reviewer, changes needed, 2026-12-21, attempt 1 (subtask 4b), set/read-back logic sound; fixed: decimal shutter times that are not whole tenths are refused instead of rounded, the bad-argument test stubs the camera; also taken: main-level test of all settings, exposure-aware image wait, 30 s limit, infinity as a usage error, mode in the locked message.

## Open for the next dev
- Camera: settings and the manual-focus shot are done (4b). Left: a night frame for the solve probe (5).
- 2026-12-21: the mount did not answer on COM5 (port present, zero bytes back, two tries); mount power is the first thing to check.
- Mount next session: `python -m spikes.mount_probe --serial COM5 --move` (AZM), then `--axes ALT`; the owner still has to report the AZM direction sense.
- 2026-12-20 at the scope: the owner connected USB to the NexStar+ hand control's mini-USB port (the SE base has no USB port; first written here as "base USB port", corrected the same day), not the WiFi module. AZM moved and returned with a stop to both axes after every move (throwaway PowerShell serial script; Python venvs were being removed on the laptop, likely by the antivirus). Still to do: run `spikes/mount_probe.py --serial COMx` on the mount (serial transport done in 2c), the ALT nudge and its direction, AZM direction sense (owner to report), then the WiFi run. Whether the adapter should prefer USB over WiFi is a design change for the owner.
- After 2b: fill DETAILS Gotchas with the measured rate, the axis directions (does MOVE_POS raise ALT?), firmware versions, echo behaviour.
- Next plan: Phase 1 core (site+time, home, goto alt/az, shoot, solve, model fit).
