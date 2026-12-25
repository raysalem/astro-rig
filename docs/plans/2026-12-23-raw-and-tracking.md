# Plan: RAW files and following the sky

Status: built 2026-12-23 as 0.10.0 (astro-id 1.1.0), reviewed, findings fixed. Open: calibration and RAW from the page on the real
devices, then alignment, following and a RAW stack on real stars.

## Measured on the real camera (A7R IV, 2026-12-23)
- 0xD253 file type: 1 RAW, 2 RAW+JPEG, 3 JPEG. 0xD252 JPEG quality: 1, 2, 3 = 15.3, 6.6, 3.7 MB for the same photo. Both can be set.
- RAW+JPEG gives two files through handle 0xFFFFC001, RAW first (61 MB, 2.4 s), then the JPEG; 0xD215 stays 0x8001 until both are
  fetched. `SonyCamera.shoot()` up to 0.9.1 fetches one: it takes the RAW for the JPEG and leaves the JPEG stuck.
- Long exposure noise reduction is on: ready after 2.45 s at 0.8 s, 3.98 s at 1 s, 5.92 s at 2 s, 9.95 s at 4 s.

## Mount, 2026-12-23
The hand control echoed at 9600 baud, but the azimuth motor board did not answer GET_VER. Moments later the hand control did not
echo either, and nothing answered at 115200. Read only, nothing was moved. Cause (owner): the mount had no power. USB alone starts
the hand control, so a lit hand control that even answers version requests says nothing about the mount.

With power, `Mount.track` ran on the real mount for the first time (owner present): each axis both ways at 60 arcsec/s and both
together at 15 arcsec/s, about 9 s each. Direction and unit are right, the path was held to about 10 arcsec, and nothing moved
after a stop.

## Tracking design
- `protocol.guide(axis, value)`: commands 0x06 / 0x07 by sign, 3 bytes, unit 1/1024 arcsec/s (INDI celestronaux.h).
- `Mount.track(path, cancel)`, blocking like `goto`, under the same claim, stop, floor, ceiling, cable and stale checks.
  Each second: read both axes, rate = speed of the path + error / 4 s, at most 0.1 deg/s; more than 0.3 deg off = stop.
- `Sky.follow(now, fitted)`: holds the RA/Dec now in the middle; time from the monotonic clock, so a clock change does no harm.
- Session run `Following`: starts after centring, unless a stop came since (epoch); arrows and GoTo refused until STOP; photos allowed;
  goes on when the page closes. After a lost reply it starts again once it had run for a minute.
- Simulator: guide rates in `SimPort._apply`.
- Longest exposure while following: field rotation, 15.04 arcsec/s x cos(lat) x cos(az) / cos(alt).
- Alignment, objects and following need the calibration after every connection (`session/calibration.py`), with the camera off. This
  replaced the idea of a check once per rig.

First diagonal and GoTo on the real mount (owner present): diagonals in the right direction, stops confirmed, no movement after them;
GoTo 5/5 degrees in 2.8 s, 0.045 degrees off, and back 0.03 off.