# lost rocket 2026-05-03 -- rail into wind, main 40 ft above 48 in, 60 lb

Monte Carlo landing dispersion. 2000 of 2000 samples landed (0 failed), seed 1, 218 s. Dispersion code version 1.

## Where it lands

- Median landing: **35.379173, -117.818669**, 3248 m from the pad (Friends of Amateur Rocketry (FAR), Mojave CA).
- Spread (1 sigma): 1635 m along the major axis, 1029 m across it; 1932 m radial.
- 95% of samples land within 5539 m of the pad; the farthest 8597 m.

| Probability | Highest-density area | Containment ellipse |
| --- | --- | --- |
| 50 % | 6.35 km² | 7.33 km² (1925 m × 1211 m) |
| 80 % | 15.94 km² | 17.01 km² (2934 m × 1846 m) |
| 95 % | 31.57 km² | 31.66 km² (4003 m × 2518 m) |

Search grid of 100 m cells: the best 373 cells hold 50 % of the probability, 1097 cells hold 90 %. Search them in rank order (grid CSV / KML).

## Scenarios

| Scenario | Weight | Samples | Mean landing (E, N) | 1σ radial |
| --- | --- | --- | --- | --- |
| both open at apogee | 0.75 | 1492 | -917 m, 3380 m | 1676 m |
| partial opening or tangle | 0.10 | 216 | -1340 m, 1349 m | 1510 m |
| 48 in alone | 0.05 | 100 | -1244 m, 1698 m | 1337 m |
| 60 in alone | 0.05 | 81 | -1326 m, 1972 m | 1348 m |
| ballistic | 0.05 | 111 | -1454 m, -379 m | 1102 m |

## What drives the spread

Each row re-flies 200 samples with only that input varying (the rest at nominal, nominal scenario). Shares are of the sum of those variances; interactions are not counted.

| Input | 1σ radial | Share | Rank corr. with major axis |
| --- | --- | --- | --- |
| Wind direction | 976 m | 32 % | – |
| Apogee | 909 m | 28 % | 0.37 |
| Weathercocking | 735 m | 18 % | 0.36 |
| Wind speed | 632 m | 13 % | – |
| Drag: IFC-60 | 352 m | 4 % | 0.14 |
| Descent mass | 277 m | 3 % | 0.12 |
| Rail inclination | 213 m | 2 % | 0.12 |
| Rail heading | 139 m | 1 % | 0.02 |
| Drag: IFC-48 | 37 m | 0 % | 0.01 |
| Launch time | 31 m | 0 % | 0.01 |

## Convergence

| Samples | 95 % ellipse | 95 % density area |
| --- | --- | --- |
| 125 | 29.90 km² | 24.65 km² |
| 250 | 29.98 km² | 25.03 km² |
| 500 | 32.54 km² | 30.60 km² |
| 1000 | 31.13 km² | 31.26 km² |
| 2000 | 31.66 km² | 31.57 km² |

Last doubling moved the ellipse area by 1.7 %.

## Inputs and their sources

| Input | Distribution and source |
| --- | --- |
| apogee | 5486.4 m, truncnormal sd 823 m in [1, 15000] (team: 18,000 ft simulated estimate; 15 % rule of thumb) |
| ascent.v_off_rail | uniform 20-35 m/s (default placeholder -- typical high-power rail exit speed; replace with a measured value) |
| ascent.weathercock_gain | uniform 0.3-1 (default placeholder -- surrogate weathercock gain; calibrate against RocketPy or a recovered flight; replace with a measured value) |
| ascent.arc_factor | 1, fixed (default placeholder -- vacuum ballistic arc, x = 2 h tan(phi); replace with a measured value) |
| mass | 27.2155 kg, normal sd 2.72 kg (team: 60 lb case; 10 % because it was not weighed) |
| rail.inclination | 85 deg, truncnormal sd 1 deg in [0, 90] (team: angled five degrees) |
| rail.heading | one of 210, 220, 230 deg (team: confirmed rail leaned 5 deg into the wind; KMHV wind from 220 at 19:58Z, +-10 deg) |
| drag:IFC-60 | uniform 1.045-2.31 (maker's Cd 2.2 +-5 %, times 50-100 % for riding 40 ft (team) above the 48 in, in its wake: far-wake scaling estimate, see final2.py docstring) |
| drag:IFC-48 | uniform 2.09-2.31 (Fruity Chutes calculator: Cd 2.2 on projected area (scraped, physics/data/parachutes.csv); +-5 % maker's-figure spread) |
| launch_time_offset_min | 0 min, normal sd 5 min (team: 12:58 pm) |
| wind error | speed_dir: speed 2 m/s, direction 15°, correlated over 1500 m (only one source: the floor, 2 m/s and 15 deg -- a placeholder, not measured for this site) |
| wind source: HRRR 2026-05-03 19Z + surface | NOAA HRRR analysis (f00) 2026-05-03 19Z, nearest 3 km grid point to the pad, 28 pressure levels, rotated grid->earth; lowest 300 m anchored to KMHV (3 obs, 8.9 m/s), 2026-05-03T19:00:00+00:00, weight 1 |
| wind source: HRRR 2026-05-03 20Z + surface | NOAA HRRR analysis (f00) 2026-05-03 20Z, nearest 3 km grid point to the pad, 28 pressure levels, rotated grid->earth; lowest 300 m anchored to KMHV (3 obs, 8.9 m/s), 2026-05-03T20:00:00+00:00, weight 1 |
| scenario: both open at apogee | nominal, weight 0.75 (team: believed) |
| scenario: partial opening or tangle | partial, weight 0.1 (team judgement) |
| scenario: 48 in alone | single, weight 0.05 (team judgement) |
| scenario: 60 in alone | single, weight 0.05 (team judgement) |
| scenario: ballistic | ballistic, weight 0.05 (team judgement) |

## Assumptions

- Ascent: the arc surrogate (vacuum arc to the sampled apogee, plus weathercocking and wind advection) -- first-order; see physics/dispersion/ascent.py.
- Descent: the coupled point-mass descent of physics/solver.py, axial airframe drag.
- Launch site fixed at Friends of Amateur Rocketry (FAR), Mojave CA (physics/site.py).
- Placeholders are marked 'default placeholder' in their source above.
