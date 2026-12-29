# Mount accuracy, exposure time and photo quality

From simple to complex: read level 1 to take good photos, level 2 to choose the numbers, level 3 for the formulas.
Last reviewed: 2026-12-28. Which cameras work: [CAMERAS](CAMERAS.md).

## Level 1: the idea

1. **The sky turns.** Without tracking, stars become lines after a few seconds.
2. **The mount follows the sky**, but never perfectly. Its error decides **how long one photo may be**.
3. **The total time decides the quality.** Many short photos added together are nearly as good as one long one.
4. **A longer lens shows things larger, and the mount's errors too.** Twice the focal length: half the exposure time.

> The mount sets the length of one photo. The number of photos sets the quality.

| What you want | Lens | One photo | How many |
|---|---|---|---|
| Moon | telescope, long lens | very short: 1/100 s and less | a few, or a video |
| Planets | telescope | short: about 1/30 s | hundreds, from a video |
| Constellations, Milky Way | 14 to 35 mm | 5 to 15 s | 20 to 150 |
| Large nebulae, clusters, Andromeda | 50 to 200 mm | as long as the mount allows | as many as you can |
| Small galaxies, planetary nebulae | telescope | needs a better mount or guiding | hours |

## Level 2: choosing the numbers

### How large will it look? (view and magnification)
In photos there is no "50 times". What counts is **how much sky the picture shows** and **how many pixels the object gets**.

| Camera and lens | Sky in the picture | One pixel sees | Moon | Orion Nebula | Andromeda | Ring Nebula | Jupiter |
|---|---|---|---|---|---|---|---|
| A7R IV, 20 mm | 84 x 62 deg | 39" | 48 px | 100 px | 290 px | 2 px | 1 px |
| T3i, 14 mm | 77 x 56 deg | 63" | 30 px | 60 px | 180 px | 1 px | 1 px |
| T3i, 50 mm | 25 x 17 deg | 18" | 105 px | 220 px | 640 px | 5 px | 3 px |
| A7R IV, 200 mm | 10 x 7 deg | 3.9" | 480 px | 1000 px | 2900 px | 22 px | 12 px |
| T3i, 5SE telescope (1250 mm) | 1.0 x 0.7 deg | 0.7" | 2600 px | too large | too large | 120 px | 64 px |

- " is an arcsecond: 1 degree = 3600". The Moon is about 1870" (half a degree) wide.
- An object needs **about 100 pixels** to look like something, and 500 or more to fill a picture.
- The RAW stack is made at half size today, so halve the pixels for it.
- **Looking through an eyepiece:** magnification = telescope focal length / eyepiece focal length. 1250 mm / 25 mm = 50x.
  More than about twice the opening in mm (250x for a 125 mm telescope) only makes it dimmer and softer.

### How long may one photo be?
Four limits. **The shortest one counts.**

| Limit | What you see | What helps |
|---|---|---|
| 1. The mount drifts | short lines everywhere, all the same way | better alignment, shorter photos |
| 2. The picture turns | sharp middle, curved lines in the corners | shorter photos, crop, or a wedge |
| 3. The sky is too bright | grey or orange, washed out | shorter photos, lower ISO, a darker place |
| 4. Bright parts burn out | white Moon, white middle of the Orion Nebula | shorter photos |

**Longest useful photo, in seconds**

| Camera and lens | No tracking | Tracking: drift | Tracking: corners | So use |
|---|---|---|---|---|
| A7R IV, 20 mm at f/2.8 | 10 | 65 | 6 | 6; up to 15 if only the middle counts |
| T3i, 14 mm at f/2.8 | 16 | 105 | 10 | 10 |
| T3i, 50 mm at f/2.8 | 4 | 30 | 10 | 10; up to 25 for the middle |
| A7R IV, 200 mm at f/4 | 1 | 6 | 6 | 2 to 5 |
| T3i, 1250 mm at f/10 | 0.4 | 1 | 10 | below 1: Moon, planets, bright clusters |

- *No tracking* is the rule astro-rig shows on the page. It accepts slightly long stars.
- *Drift* allows 1 pixel, at 0.6" per second. That was **measured on one night with one alignment**: about 0.04 degrees in
  4 minutes. A better or worse alignment changes it in proportion.
- *Corners* allows 3 pixels, for an object 50 degrees up in the south, at latitude 35.
- With a wide lens the turning picture is the limit; with a long lens it is the mount.

### Where in the sky the picture turns least
An alt-az mount (no wedge) keeps the object in the middle, but the picture turns around it.

| Speed of turning, " per second | 30 deg up | 50 deg up | 70 deg up | 80 deg up |
|---|---|---|---|---|
| East or west | 0 | 0 | 0 | 0 |
| South-east, south-west | 10 | 14 | 26 | 50 |
| South or north | 14 | 19 | 36 | 71 |

**So:** objects in the east or west, 30 to 60 degrees up, allow the longest photos. Avoid straight overhead.

### How many photos?
Noise shrinks with the **square root** of the total time. Four times the time is twice as clean.

| Photos | Cleaner than one photo | Fainter things seen |
|---|---|---|
| 4 | 2 times | 0.8 magnitudes |
| 16 | 4 times | 1.5 magnitudes |
| 64 | 8 times | 2.3 magnitudes |
| 150 | 12 times | 2.7 magnitudes |

- **150 photos of 6 s** (15 minutes) are about twice as clean as **16 photos of 15 s** (4 minutes), with sharper corners.
- After about an hour, doubling again is hard to see. A darker place or a night without the Moon then helps more.
- **Long Exposure NR** in the camera takes a second, dark photo each time: half the light for the same evening. Turn it off.

### What each kind of object needs

| Object | Size | Brightness | One photo | Total | What matters most |
|---|---|---|---|---|---|
| **Moon** | 0.5 deg | very bright | full Moon at f/11: 1/ISO s; half Moon about 4 times longer | 1 to 100 photos | focus, still air, not too bright |
| **Jupiter** | 30 to 50" | bright | 1/30 to 1/60 s at f/10, ISO 800 | video, 1 to 2 minutes | magnification, still air |
| **Saturn with rings** | about 40" | bright | 1/15 to 1/30 s at f/10, ISO 800 | video, 2 to 4 minutes | magnification, still air |
| **Mars** | 4 to 25" | bright | about 1/100 s at f/10, ISO 800 | video, 2 to 3 minutes | near its closest point, every 26 months |
| **Stars, constellations** | points | easy | 5 to 15 s, wide lens | 1 to 20 photos | tracking and focus; stars never get larger |
| **Open clusters** (M45, M44) | 1 to 2 deg | easy | as the table above | 5 to 15 minutes | 50 to 200 mm |
| **Globular clusters** (M13) | 20' | medium | short enough to keep the middle | 15 to 30 minutes | 200 mm and more |
| **Bright nebulae** (M42) | 1 deg | easy, very bright middle | long for the edge, short for the middle | 15 to 60 minutes | mix two exposure times |
| **Large galaxies** (M31) | 3 deg | bright middle, faint arms | as long as the limits allow | 1 to 2 hours | dark sky, 50 to 200 mm |
| **Small galaxies** (M51) | 11' | faint | long, needs an exact mount | 2 to 5 hours | telescope, dark sky, guiding |
| **Planetary nebulae** (M57) | 1 to 2' | small, quite bright | medium | 30 to 60 minutes | magnification |
| **Large faint nebulae** (NGC 7000) | 2 deg | very faint | long | 3 hours and more | dark sky or a filter; most cameras block much of their red light |

Totals are starting points for a bright suburb and a lens of f/2.8 to f/4. A dark place needs a fraction of that.

**Messier and NGC** are only catalogues, not a kind of object. Messier's 110 are mostly the bright ones and a good place to
start. NGC has thousands, from easy to very hard. So look at type, size and brightness, not at the name.

**Brightness (magnitude) can mislead.** It is all the light of the object added up. A large galaxy spreads it thin: M33
(5.7) is much harder than a star of the same number.

### Recipe
1. Choose the lens so that the object gets 100 pixels or more.
2. Take the shortest limit from the table. That is your exposure time.
3. Look at one photo: small round stars in the middle? The brightness curve clear of the left edge, and nothing important white?
4. Longer than needed? Halve the time and take twice as many.
5. Then take as many as the night allows, and let astro-rig leave out the bad ones.

## Level 3: the formulas

**Picture scale:** `s = 206.3 x pixel / focal length` ("/pixel; pixel in micrometres, focal length in mm).
**Field:** `2 x atan(sensor width / (2 x focal length))`.
**Size on the sensor:** `pixels = size in " / s`.

**Without tracking** (NPF rule, used on the page): `t = (35 x f-number + 30 x pixel) / focal length`. The strict limit for one
pixel at the celestial equator is `s / 15`.

**Drift:** `t = allowed pixels x s / drift` (drift in "/s).

**The mount's own wobble.** The motors followed the path to about 10" in the tests. That is 0.3 pixels at 20 mm and 0.6 at
50 mm on a T3i, but 14 pixels at 1250 mm. So with the telescope no exposure time removes it: photos must be shorter than
the wobble, or a second camera must guide. Play in the gears does not show in the motors' counters.

**Turning of the picture** (alt-az): `w = 15.04 x cos(latitude) x |cos(azimuth)| / cos(altitude)` in "/s. The smear at a
distance of r pixels from the middle: `r x w x t / 206265`. It does **not** depend on the focal length, only on the size of
the picture in pixels. The stacker turns every photo back, so it adds up only within one photo.

**A wedge** tips the mount to the pole, so the picture stops turning, but only if it is aligned to the pole well. With a
wide lens and photos of 5 to 10 s it gains little. For long photos through the telescope it is needed.

**Noise of a stack:**
`signal / noise = S x T / sqrt((S + B + D) x T + n x R^2)`, with S, B, D the light of object, sky and heat per second, T the
total time, n the number of photos and R the noise of reading one photo.
- n appears only with R. So short photos cost nothing **once the sky's light in each is well above the read noise**:
  `t > 10 x R^2 / B` is a safe rule. In a city at f/2.8 a few seconds are enough. At a dark place, or at f/10, it takes much longer.
- Hence: in a city many short photos are right; under a dark sky make them as long as the mount allows.

**Light per pixel:** proportional to `(pixel / f-number)^2 x t`. One stop (f/2.8 instead of f/4) halves the time.
ISO does not collect light. Too low hides faint light under the read noise, too high burns out stars. ISO 800 to 1600 suits
most cameras.

**Planets:** the finest detail a telescope shows is about `116 / opening in mm` arcseconds: 0.9" for 125 mm. To record it,
use an f-number of about 5 times the pixel size in micrometres (f/20 for 4 micrometres), often with a 2x Barlow lens. The air
usually blurs more than that, which is why hundreds of short pictures are taken and only the sharpest are kept.

## What we measured, and what not

| | Value | State |
|---|---|---|
| Following, by the motors' counters | at most 5" off in 10 minutes | measured 2026-12-26, 20 mm |
| Drift against the stars | about 0.6" per second | measured on one night, one alignment |
| Alignment photos agree | 0.09 deg | measured, same night |
| 15 s at 20 mm | small stars in the middle, longer in the corners | seen in the photos |
| Everything for other lenses, cameras and the telescope | | **calculated, not tried** |

**To measure next:** the drift on several nights and in several directions; 4 s against 15 s in the corners; a 50 mm lens.
