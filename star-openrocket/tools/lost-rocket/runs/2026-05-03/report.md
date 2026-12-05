# lost rocket 2026-05-03

Monte Carlo landing dispersion. 2000 of 2000 samples landed (0 failed), seed 1, 116 s. Dispersion code version 1.

## Where it lands

- Median landing: **35.400435, -117.809879**, 5390 m from the pad (Friends of Amateur Rocketry (FAR), Mojave CA).
- Spread (1 sigma): 2386 m along the major axis, 1314 m across it; 2724 m radial.
- 95% of samples land within 8899 m of the pad; the farthest 13496 m.

| Probability | Highest-density area | Containment ellipse |
| --- | --- | --- |
| 50 % | 12.65 km² | 13.66 km² (2810 m × 1548 m) |
| 80 % | 29.29 km² | 31.72 km² (4281 m × 2358 m) |
| 95 % | 54.79 km² | 59.04 km² (5841 m × 3217 m) |

Search grid of 100 m cells: the best 566 cells hold 50 % of the probability, 1367 cells hold 90 %. Search them in rank order (grid CSV / KML).

## Scenarios

| Scenario | Weight | Samples | Mean landing (E, N) | 1σ radial |
| --- | --- | --- | --- | --- |
| both open at apogee | 0.75 | 1492 | 38 m, 5961 m | 2374 m |
| partial opening or tangle | 0.10 | 216 | -488 m, 3242 m | 2073 m |
| one canopy only (48 in) | 0.10 | 181 | -543 m, 3215 m | 1838 m |
| ballistic | 0.05 | 111 | -675 m, 855 m | 1585 m |

## What drives the spread

Each row re-flies 200 samples with only that input varying (the rest at nominal, nominal scenario). Shares are of the sum of those variances; interactions are not counted.

| Input | 1σ radial | Share | Rank corr. with major axis |
| --- | --- | --- | --- |
| Apogee | 1429 m | 34 % | 0.44 |
| Wind direction | 1256 m | 26 % | – |
| Rail heading | 991 m | 16 % | 0.37 |
| Wind speed | 790 m | 10 % | – |
| Weathercocking | 735 m | 9 % | 0.23 |
| Descent mass | 365 m | 2 % | 0.10 |
| Rail inclination | 214 m | 1 % | 0.00 |
| Drag: IFC-60 | 69 m | 0 % | 0.02 |
| Launch time | 42 m | 0 % | 0.00 |
| Drag: IFC-48 | 41 m | 0 % | 0.00 |

## Convergence

| Samples | 95 % ellipse | 95 % density area |
| --- | --- | --- |
| 125 | 56.17 km² | 44.41 km² |
| 250 | 56.18 km² | 47.35 km² |
| 500 | 58.66 km² | 53.91 km² |
| 1000 | 57.31 km² | 53.50 km² |
| 2000 | 59.04 km² | 54.79 km² |

Last doubling moved the ellipse area by 3.0 %.

## Inputs and their sources

| Input | Distribution and source |
| --- | --- |
| apogee | 5486.4 m, truncnormal sd 823 m in [1, 15000] (team: 18,000 ft simulated estimate; 15 % rule of thumb) |
| ascent.v_off_rail | uniform 20-35 m/s (default placeholder -- typical high-power rail exit speed; replace with a measured value) |
| ascent.weathercock_gain | uniform 0.3-1 (default placeholder -- surrogate weathercock gain; calibrate against RocketPy or a recovered flight; replace with a measured value) |
| ascent.arc_factor | 1, fixed (default placeholder -- vacuum ballistic arc, x = 2 h tan(phi); replace with a measured value) |
| mass | 18.14 kg, normal sd 1.81 kg (team: 'around 40 lb'; 10 % because it was not weighed) |
| rail.inclination | 85 deg, truncnormal sd 1 deg in [0, 90] (team: angled five degrees) |
| rail.heading | one of 30, 40, 50, 210, 220, 230 deg (team: 5 deg 'away from wind', direction unsure: downwind (040) or into it (220), 50/50; KMHV wind from 220 at 19:58Z) |
| drag:IFC-60 | uniform 2.09-2.31 (Fruity Chutes calculator: Cd 2.2 on projected area (scraped, physics/data/parachutes.csv); +-5 % maker's-figure spread) |
| drag:IFC-48 | uniform 2.09-2.31 (Fruity Chutes calculator: Cd 2.2 on projected area (scraped, physics/data/parachutes.csv); +-5 % maker's-figure spread) |
| launch_time_offset_min | 0 min, normal sd 5 min (team: 12:58 pm) |
| wind error | speed_dir: speed 2 m/s, direction 15°, correlated over 1500 m (only one source: the floor, 2 m/s and 15 deg -- a placeholder, not measured for this site) |
| wind source: HRRR 2026-05-03 19Z + surface | NOAA HRRR analysis (f00) 2026-05-03 19Z, nearest 3 km grid point to the pad, 28 pressure levels, rotated grid->earth; lowest 300 m anchored to KMHV (3 obs, 8.9 m/s), 2026-05-03T19:00:00+00:00, weight 1 |
| wind source: HRRR 2026-05-03 20Z + surface | NOAA HRRR analysis (f00) 2026-05-03 20Z, nearest 3 km grid point to the pad, 28 pressure levels, rotated grid->earth; lowest 300 m anchored to KMHV (3 obs, 8.9 m/s), 2026-05-03T20:00:00+00:00, weight 1 |
| scenario: both open at apogee | nominal, weight 0.75 (team: believed) |
| scenario: partial opening or tangle | partial, weight 0.1 (team judgement) |
| scenario: one canopy only (48 in) | single, weight 0.1 (team judgement) |
| scenario: ballistic | ballistic, weight 0.05 (team judgement) |

## Assumptions

- Ascent: the arc surrogate (vacuum arc to the sampled apogee, plus weathercocking and wind advection) -- first-order; see physics/dispersion/ascent.py.
- Descent: the coupled point-mass descent of physics/solver.py, axial airframe drag.
- Launch site fixed at Friends of Amateur Rocketry (FAR), Mojave CA (physics/site.py).
- Placeholders are marked 'default placeholder' in their source above.
