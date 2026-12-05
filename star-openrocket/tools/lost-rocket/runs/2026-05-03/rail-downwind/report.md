# lost rocket 2026-05-03, rail leaning downwind (toward 040, with the wind)

Monte Carlo landing dispersion. 2000 of 2000 samples landed (0 failed), seed 1, 119 s. Dispersion code version 1.

## Where it lands

- Median landing: **35.407051, -117.802730**, 6137 m from the pad (Friends of Amateur Rocketry (FAR), Mojave CA).
- Spread (1 sigma): 2236 m along the major axis, 1285 m across it; 2579 m radial.
- 95% of samples land within 9502 m of the pad; the farthest 13914 m.

| Probability | Highest-density area | Containment ellipse |
| --- | --- | --- |
| 50 % | 11.09 km² | 12.51 km² (2632 m × 1513 m) |
| 80 % | 26.20 km² | 29.05 km² (4011 m × 2305 m) |
| 95 % | 49.21 km² | 54.07 km² (5472 m × 3145 m) |

Search grid of 100 m cells: the best 533 cells hold 50 % of the probability, 1334 cells hold 90 %. Search them in rank order (grid CSV / KML).

## Scenarios

| Scenario | Weight | Samples | Mean landing (E, N) | 1σ radial |
| --- | --- | --- | --- | --- |
| both open at apogee | 0.75 | 1492 | 635 m, 6681 m | 2236 m |
| partial opening or tangle | 0.10 | 216 | 174 m, 4046 m | 1839 m |
| one canopy only (48 in) | 0.10 | 181 | 137 m, 4029 m | 1553 m |
| ballistic | 0.05 | 111 | -108 m, 1542 m | 1233 m |

## What drives the spread

Each row re-flies 200 samples with only that input varying (the rest at nominal, nominal scenario). Shares are of the sum of those variances; interactions are not counted.

| Input | 1σ radial | Share | Rank corr. with major axis |
| --- | --- | --- | --- |
| Apogee | 1608 m | 47 % | 0.52 |
| Wind direction | 1256 m | 29 % | – |
| Wind speed | 790 m | 11 % | – |
| Weathercocking | 735 m | 10 % | 0.25 |
| Descent mass | 364 m | 2 % | 0.11 |
| Rail inclination | 213 m | 1 % | 0.07 |
| Rail heading | 140 m | 0 % | 0.05 |
| Drag: IFC-60 | 69 m | 0 % | 0.02 |
| Launch time | 42 m | 0 % | 0.01 |
| Drag: IFC-48 | 41 m | 0 % | 0.00 |

## Convergence

| Samples | 95 % ellipse | 95 % density area |
| --- | --- | --- |
| 125 | 49.63 km² | 40.52 km² |
| 250 | 49.42 km² | 43.60 km² |
| 500 | 53.61 km² | 49.26 km² |
| 1000 | 52.88 km² | 49.24 km² |
| 2000 | 54.07 km² | 49.21 km² |

Last doubling moved the ellipse area by 2.2 %.

## Inputs and their sources

| Input | Distribution and source |
| --- | --- |
| apogee | 5486.4 m, truncnormal sd 823 m in [1, 15000] (team: 18,000 ft simulated estimate; 15 % rule of thumb) |
| ascent.v_off_rail | uniform 20-35 m/s (default placeholder -- typical high-power rail exit speed; replace with a measured value) |
| ascent.weathercock_gain | uniform 0.3-1 (default placeholder -- surrogate weathercock gain; calibrate against RocketPy or a recovered flight; replace with a measured value) |
| ascent.arc_factor | 1, fixed (default placeholder -- vacuum ballistic arc, x = 2 h tan(phi); replace with a measured value) |
| mass | 18.14 kg, normal sd 1.81 kg (team: 'around 40 lb'; 10 % because it was not weighed) |
| rail.inclination | 85 deg, truncnormal sd 1 deg in [0, 90] (team: angled five degrees) |
| rail.heading | one of 30, 40, 50 deg (team: 5 deg 'away from wind'; this run assumes downwind (toward 040, with the wind); KMHV wind from 220 at 19:58Z, +-10 deg) |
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
