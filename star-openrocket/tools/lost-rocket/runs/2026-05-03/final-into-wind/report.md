# lost rocket 2026-05-03 -- rail into the wind (confirmed), 48 in wake

Monte Carlo landing dispersion. 2000 of 2000 samples landed (0 failed), seed 1, 120 s. Dispersion code version 1.

## Where it lands

- Median landing: **35.390364, -117.817102**, 4345 m from the pad (Friends of Amateur Rocketry (FAR), Mojave CA).
- Spread (1 sigma): 1976 m along the major axis, 1211 m across it; 2318 m radial.
- 95% of samples land within 7085 m of the pad; the farthest 11245 m.

| Probability | Highest-density area | Containment ellipse |
| --- | --- | --- |
| 50 % | 9.10 km² | 10.42 km² (2327 m × 1426 m) |
| 80 % | 22.14 km² | 24.21 km² (3545 m × 2173 m) |
| 95 % | 42.41 km² | 45.05 km² (4837 m × 2965 m) |

Search grid of 100 m cells: the best 452 cells hold 50 % of the probability, 1253 cells hold 90 %. Search them in rank order (grid CSV / KML).

## Scenarios

| Scenario | Weight | Samples | Mean landing (E, N) | 1σ radial |
| --- | --- | --- | --- | --- |
| both open at apogee | 0.75 | 1492 | -703 m, 4682 m | 1975 m |
| partial opening or tangle | 0.10 | 216 | -1185 m, 2184 m | 1660 m |
| 48 in alone | 0.05 | 100 | -1235 m, 1757 m | 1556 m |
| 60 in alone | 0.05 | 81 | -1078 m, 3606 m | 1576 m |
| ballistic | 0.05 | 111 | -1351 m, 48 m | 1115 m |

## What drives the spread

Each row re-flies 200 samples with only that input varying (the rest at nominal, nominal scenario). Shares are of the sum of those variances; interactions are not counted.

| Input | 1σ radial | Share | Rank corr. with major axis |
| --- | --- | --- | --- |
| Apogee | 1208 m | 34 % | 0.43 |
| Wind direction | 1178 m | 33 % | – |
| Wind speed | 745 m | 13 % | – |
| Weathercocking | 733 m | 13 % | 0.28 |
| Descent mass | 341 m | 3 % | 0.13 |
| Drag: IFC-48 | 340 m | 3 % | 0.13 |
| Rail inclination | 212 m | 1 % | 0.11 |
| Rail heading | 139 m | 0 % | 0.01 |
| Drag: IFC-60 | 74 m | 0 % | 0.01 |
| Launch time | 39 m | 0 % | 0.01 |

## Convergence

| Samples | 95 % ellipse | 95 % density area |
| --- | --- | --- |
| 125 | 40.84 km² | 33.09 km² |
| 250 | 40.56 km² | 32.88 km² |
| 500 | 44.45 km² | 40.42 km² |
| 1000 | 43.73 km² | 41.42 km² |
| 2000 | 45.05 km² | 42.41 km² |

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
| rail.heading | one of 210, 220, 230 deg (team: confirmed rail leaned 5 deg into the wind; KMHV wind from 220 at 19:58Z, +-10 deg) |
| drag:IFC-60 | uniform 2.09-2.31 (Fruity Chutes calculator: Cd 2.2 on projected area (scraped, physics/data/parachutes.csv); +-5 % maker's-figure spread) |
| drag:IFC-48 | uniform 0.627-2.31 (PLACEHOLDER: maker's Cd 2.2 +-5 %, times 30-100 % for flying in the 60 in's wake / beside it on the same line (rigging not known)) |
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
