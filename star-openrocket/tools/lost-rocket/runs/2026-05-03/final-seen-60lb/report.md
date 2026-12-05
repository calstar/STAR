# lost rocket 2026-05-03 -- rail into wind, main 40 ft above 48 in, 60 lb, two canopies seen

Monte Carlo landing dispersion. 2000 of 2000 samples landed (0 failed), seed 1, 219 s. Dispersion code version 1.

## Where it lands

- Median landing: **35.381556, -117.817891**, 3470 m from the pad (Friends of Amateur Rocketry (FAR), Mojave CA).
- Spread (1 sigma): 1449 m along the major axis, 1043 m across it; 1785 m radial.
- 95% of samples land within 5733 m of the pad; the farthest 8597 m.

| Probability | Highest-density area | Containment ellipse |
| --- | --- | --- |
| 50 % | 5.71 km² | 6.58 km² (1706 m × 1228 m) |
| 80 % | 14.52 km² | 15.28 km² (2600 m × 1871 m) |
| 95 % | 28.95 km² | 28.44 km² (3547 m × 2553 m) |

Search grid of 100 m cells: the best 367 cells hold 50 % of the probability, 1068 cells hold 90 %. Search them in rank order (grid CSV / KML).

## Scenarios

| Scenario | Weight | Samples | Mean landing (E, N) | 1σ radial |
| --- | --- | --- | --- | --- |
| both open at apogee | 0.75 | 1777 | -925 m, 3393 m | 1684 m |
| tangled (partial drag) | 0.10 | 223 | -1259 m, 1270 m | 1374 m |

## What drives the spread

Each row re-flies 200 samples with only that input varying (the rest at nominal, nominal scenario). Shares are of the sum of those variances; interactions are not counted.

| Input | 1σ radial | Share | Rank corr. with major axis |
| --- | --- | --- | --- |
| Wind direction | 976 m | 32 % | – |
| Apogee | 909 m | 28 % | 0.44 |
| Weathercocking | 735 m | 18 % | 0.41 |
| Wind speed | 632 m | 13 % | – |
| Drag: IFC-60 | 352 m | 4 % | 0.18 |
| Descent mass | 277 m | 3 % | 0.12 |
| Rail inclination | 213 m | 2 % | 0.12 |
| Rail heading | 139 m | 1 % | 0.03 |
| Drag: IFC-48 | 37 m | 0 % | 0.00 |
| Launch time | 31 m | 0 % | 0.03 |

## Convergence

| Samples | 95 % ellipse | 95 % density area |
| --- | --- | --- |
| 125 | 25.97 km² | 22.46 km² |
| 250 | 25.60 km² | 24.42 km² |
| 500 | 28.83 km² | 28.61 km² |
| 1000 | 28.21 km² | 28.69 km² |
| 2000 | 28.44 km² | 28.95 km² |

Last doubling moved the ellipse area by 0.8 %.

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
| scenario: both open at apogee | nominal, weight 0.75 (team: two canopies seen) |
| scenario: tangled (partial drag) | partial, weight 0.1 (team judgement) |

## Assumptions

- Ascent: the arc surrogate (vacuum arc to the sampled apogee, plus weathercocking and wind advection) -- first-order; see physics/dispersion/ascent.py.
- Descent: the coupled point-mass descent of physics/solver.py, axial airframe drag.
- Launch site fixed at Friends of Amateur Rocketry (FAR), Mojave CA (physics/site.py).
- Placeholders are marked 'default placeholder' in their source above.
