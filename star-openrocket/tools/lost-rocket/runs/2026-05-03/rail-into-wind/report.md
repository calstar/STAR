# lost rocket 2026-05-03, rail leaning into the wind (toward 220)

Monte Carlo landing dispersion. 2000 of 2000 samples landed (0 failed), seed 1, 117 s. Dispersion code version 1.

## Where it lands

- Median landing: **35.393899, -117.816574**, 4746 m from the pad (Friends of Amateur Rocketry (FAR), Mojave CA).
- Spread (1 sigma): 2110 m along the major axis, 1273 m across it; 2465 m radial.
- 95% of samples land within 7747 m of the pad; the farthest 11672 m.

| Probability | Highest-density area | Containment ellipse |
| --- | --- | --- |
| 50 % | 10.18 km² | 11.70 km² (2485 m × 1499 m) |
| 80 % | 25.04 km² | 27.18 km² (3786 m × 2285 m) |
| 95 % | 46.94 km² | 50.58 km² (5166 m × 3117 m) |

Search grid of 100 m cells: the best 484 cells hold 50 % of the probability, 1285 cells hold 90 %. Search them in rank order (grid CSV / KML).

## Scenarios

| Scenario | Weight | Samples | Mean landing (E, N) | 1σ radial |
| --- | --- | --- | --- | --- |
| both open at apogee | 0.75 | 1492 | -621 m, 5171 m | 2081 m |
| partial opening or tangle | 0.10 | 216 | -1130 m, 2494 m | 1722 m |
| one canopy only (48 in) | 0.10 | 181 | -1156 m, 2507 m | 1438 m |
| ballistic | 0.05 | 111 | -1351 m, 48 m | 1115 m |

## What drives the spread

Each row re-flies 200 samples with only that input varying (the rest at nominal, nominal scenario). Shares are of the sum of those variances; interactions are not counted.

| Input | 1σ radial | Share | Rank corr. with major axis |
| --- | --- | --- | --- |
| Apogee | 1320 m | 37 % | 0.44 |
| Wind direction | 1256 m | 34 % | – |
| Wind speed | 790 m | 13 % | – |
| Weathercocking | 733 m | 11 % | 0.26 |
| Descent mass | 365 m | 3 % | 0.13 |
| Rail inclination | 212 m | 1 % | 0.10 |
| Rail heading | 139 m | 0 % | 0.01 |
| Drag: IFC-60 | 69 m | 0 % | 0.02 |
| Launch time | 42 m | 0 % | 0.01 |
| Drag: IFC-48 | 41 m | 0 % | 0.00 |

## Convergence

| Samples | 95 % ellipse | 95 % density area |
| --- | --- | --- |
| 125 | 46.42 km² | 38.95 km² |
| 250 | 46.00 km² | 38.68 km² |
| 500 | 50.42 km² | 44.02 km² |
| 1000 | 48.99 km² | 44.02 km² |
| 2000 | 50.58 km² | 46.94 km² |

Last doubling moved the ellipse area by 3.3 %.

## Inputs and their sources

| Input | Distribution and source |
| --- | --- |
| apogee | 5486.4 m, truncnormal sd 823 m in [1, 15000] (team: 18,000 ft simulated estimate; 15 % rule of thumb) |
| ascent.v_off_rail | uniform 20-35 m/s (default placeholder -- typical high-power rail exit speed; replace with a measured value) |
| ascent.weathercock_gain | uniform 0.3-1 (default placeholder -- surrogate weathercock gain; calibrate against RocketPy or a recovered flight; replace with a measured value) |
| ascent.arc_factor | 1, fixed (default placeholder -- vacuum ballistic arc, x = 2 h tan(phi); replace with a measured value) |
| mass | 18.14 kg, normal sd 1.81 kg (team: 'around 40 lb'; 10 % because it was not weighed) |
| rail.inclination | 85 deg, truncnormal sd 1 deg in [0, 90] (team: angled five degrees) |
| rail.heading | one of 210, 220, 230 deg (team: 5 deg 'away from wind'; this run assumes into the wind (toward 220); KMHV wind from 220 at 19:58Z, +-10 deg) |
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
