# lost rocket 2026-05-03 -- rail into wind, main 40 ft above 48 in, 40 lb, two canopies seen

Monte Carlo landing dispersion. 2000 of 2000 samples landed (0 failed), seed 1, 235 s. Dispersion code version 1.

## Where it lands

- Median landing: **35.392112, -117.816241**, 4544 m from the pad (Friends of Amateur Rocketry (FAR), Mojave CA).
- Spread (1 sigma): 1718 m along the major axis, 1224 m across it; 2109 m radial.
- 95% of samples land within 7362 m of the pad; the farthest 10958 m.

| Probability | Highest-density area | Containment ellipse |
| --- | --- | --- |
| 50 % | 8.07 km² | 9.15 km² (2022 m × 1441 m) |
| 80 % | 19.92 km² | 21.26 km² (3082 m × 2196 m) |
| 95 % | 39.11 km² | 39.57 km² (4205 m × 2995 m) |

Search grid of 100 m cells: the best 421 cells hold 50 % of the probability, 1213 cells hold 90 %. Search them in rank order (grid CSV / KML).

## Scenarios

| Scenario | Weight | Samples | Mean landing (E, N) | 1σ radial |
| --- | --- | --- | --- | --- |
| both open at apogee | 0.75 | 1777 | -720 m, 4621 m | 1987 m |
| tangled (partial drag) | 0.10 | 223 | -1118 m, 2038 m | 1540 m |

## What drives the spread

Each row re-flies 200 samples with only that input varying (the rest at nominal, nominal scenario). Shares are of the sum of those variances; interactions are not counted.

| Input | 1σ radial | Share | Rank corr. with major axis |
| --- | --- | --- | --- |
| Apogee | 1194 m | 34 % | 0.51 |
| Wind direction | 1169 m | 32 % | – |
| Wind speed | 739 m | 13 % | – |
| Weathercocking | 733 m | 13 % | 0.33 |
| Drag: IFC-60 | 429 m | 4 % | 0.18 |
| Descent mass | 338 m | 3 % | 0.13 |
| Rail inclination | 212 m | 1 % | 0.10 |
| Rail heading | 139 m | 0 % | 0.02 |
| Drag: IFC-48 | 45 m | 0 % | 0.01 |
| Launch time | 39 m | 0 % | 0.03 |

## Convergence

| Samples | 95 % ellipse | 95 % density area |
| --- | --- | --- |
| 125 | 35.29 km² | 30.93 km² |
| 250 | 35.01 km² | 33.23 km² |
| 500 | 39.41 km² | 39.84 km² |
| 1000 | 39.00 km² | 37.77 km² |
| 2000 | 39.57 km² | 39.11 km² |

Last doubling moved the ellipse area by 1.5 %.

## Inputs and their sources

| Input | Distribution and source |
| --- | --- |
| apogee | 5486.4 m, truncnormal sd 823 m in [1, 15000] (team: 18,000 ft simulated estimate; 15 % rule of thumb) |
| ascent.v_off_rail | uniform 20-35 m/s (default placeholder -- typical high-power rail exit speed; replace with a measured value) |
| ascent.weathercock_gain | uniform 0.3-1 (default placeholder -- surrogate weathercock gain; calibrate against RocketPy or a recovered flight; replace with a measured value) |
| ascent.arc_factor | 1, fixed (default placeholder -- vacuum ballistic arc, x = 2 h tan(phi); replace with a measured value) |
| mass | 18.1437 kg, normal sd 1.81 kg (team: 40 lb case; 10 % because it was not weighed) |
| rail.inclination | 85 deg, truncnormal sd 1 deg in [0, 90] (team: angled five degrees) |
| rail.heading | one of 210, 220, 230 deg (team: confirmed rail leaned 5 deg into the wind; KMHV wind from 220 at 19:58Z, +-10 deg) |
| drag:IFC-60 | uniform 1.045-2.31 (maker's Cd 2.2 +-5 %, times 50-100 % for riding 40 ft (team) above the 48 in, in its wake: far-wake scaling estimate, see final2.py docstring) |
| drag:IFC-48 | uniform 2.09-2.31 (Fruity Chutes calculator: Cd 2.2 on projected area (scraped, physics/data/parachutes.csv); +-5 % maker's-figure spread) |
| launch_time_offset_min | 0 min, normal sd 5 min (team: 12:58 pm) |
| wind error | speed_dir: speed 2 m/s, direction 15°, correlated over 1500 m (only one source: the floor, 2 m/s and 15 deg -- a placeholder, not measured for this site) |
| wind source: HRRR 2026-05-03 19Z + surface | NOAA HRRR analysis (f00) 2026-05-03 19Z, nearest 3 km grid point to the pad, 28 pressure levels, rotated grid->earth; lowest 300 m anchored to KMHV (3 obs, 8.9 m/s), 2026-05-03T19:00:00+00:00, weight 1 |
| wind source: HRRR 2026-05-03 20Z + surface | NOAA HRRR analysis (f00) 2026-05-03 20Z, nearest 3 km grid point to the pad, 28 pressure levels, rotated grid->earth; lowest 300 m anchored to KMHV (3 obs, 8.9 m/s), 2026-05-03T20:00:00+00:00, weight 1 |
| scenario: both open at apogee | nominal, weight 0.75 (team: two canopies seen) |
| scenario: tangled (partial drag) | partial, weight 0.1 (team judgement) |

## Assumptions

- Ascent: the arc surrogate (vacuum arc to the sampled apogee, plus weathercocking and wind advection) -- first-order; see physics/dispersion/ascent.py.
- Descent: the coupled point-mass descent of physics/solver.py, axial airframe drag.
- Launch site fixed at Friends of Amateur Rocketry (FAR), Mojave CA (physics/site.py).
- Placeholders are marked 'default placeholder' in their source above.
