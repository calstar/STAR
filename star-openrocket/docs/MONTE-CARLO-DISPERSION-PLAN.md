# Monte Carlo landing dispersion — plan

Status: **proposal, nothing built yet** (2026-12-05).

Two goals, in order:

1. **Find the lost rocket.** We know only the launch date and time, the rail
   inclination, an estimated apogee, and which parachutes it carried with their
   areas (we believe they deployed at apogee). We want a map of where it most likely came down, to guide a search.
2. **Add dispersion to star-openrocket for good.** Every future flight gets a
   landing-probability map before it flies.

Goal 1 should not wait for goal 2. Phase 0 is a one-off script built from the
same pieces that Phases 1–4 then turn into the app feature, so the work is not
thrown away.

---

## 1. What we already have

Nothing in the repo samples randomly yet. `routers/simulate.py:99` and
`physics/cases.py:187` both say Monte Carlo was left for "Phase 2 with wind".
Most of the parts already exist:

| Need | Already in star-openrocket |
|---|---|
| Ascent to apogee | RocketPy 6-DOF, `backend/onshape/aero/rocketpy_flight.py::run_flight`. Takes rail length, inclination and heading. Flies to apogee only. RocketPy is an optional dependency (`requirements-flight.txt`) and is not installed in CI. |
| Descent from apogee | Our own point-mass ODE, `physics/solver.py::integrate` and `physics/drift.py`. It is fast and has no RocketPy dependency. |
| Wind | `physics/wind.py::WindProfile` (u/v against altitude MSL), used for both ascent and descent. |
| Wind statistics | IGRA monthly climatology (`site-climatology/`): mean, standard deviation and p05/p50/p95 at each altitude, from Edwards AFB (72381), China Lake (74612) and Las Vegas soundings. METAR history for KMHV. |
| Parachutes | `physics/schema.py::Device`: one `CdS`, `D0`, an altitude or time trigger, and inflation parameters. 1–8 devices, so dual deploy is supported. Fruity Chutes catalogue in `physics/devices.py`. |
| Site | FAR only: `physics/site.py` has `FAR_LAT`, `FAR_LON` and `FAR_ELEV_M = 630`. |
| Batching | Deterministic corner sweep (`physics/cases.py::sweep`) and study (`physics/study.py`). Both run inside the request's time budget (`backend/deadline.py`). |
| Ascent and descent together | Only on the frontend: the Full Flight tab adds the apogee drift to the descent drift. |

What is missing:

- the sampler itself;
- one backend function that runs ascent and descent together;
- lat/lon output (the landing point today is metres east and north of the pad);
- historical winds for a specific date (we have climatology only);
- an async job for long runs;
- a map view.

---

## 2. The lost-rocket problem (Phase 0)

### 2.1 What the four facts give us, and what they leave open

| Known | How it enters the model | What it leaves uncertain |
|---|---|---|
| **Date and time** | Fixes the winds. This is the biggest single input. See 2.2. | Winds still vary between soundings and with distance from the station. |
| **Rail inclination** | Ascent initial condition. | **Rail azimuth (heading) is not known.** Tilt combined with an unknown heading is a ring, not a point. Ask whoever was there: launch crews usually tilt away from the crowd or downwind. If nobody remembers, sample the heading from a distribution weighted toward "away from the flight line" and "into the wind". |
| **Estimated apogee** | If the simulation file still exists, rerun it with the recorded mass and that day's wind for the ascent. Otherwise run RocketPy with a stand-in airframe, and scale its impulse or drag until it reaches the sampled apogee. | It comes from a pre-flight simulation, not a measurement. As a rule of thumb, sims of amateur rockets miss real apogee by 10–20 %, more often high than low. |
| **Parachutes and their areas** | `CdS` = Cd × known area, with Cd from the maker's figure or sampled from about 1.3 to 2.2 by canopy type. All canopies open at apogee in the nominal case. | Each canopy's Cd, and whether all of them opened fully. |

Things we also need and have to guess or ask about:

- **Launch site.** I assumed FAR, because it is the only site the code models.
  Please confirm.
- **Descent mass: known.** Descent uses the mass after burnout: if the recorded
  mass was weighed with the motor loaded, subtract the propellant mass from the
  motor's data sheet. Descent rate goes as √(m / CdS), so a 3 % mass error
  moves drift by only about 1.5 %.
- **Stability:** how strongly it weathercocks into the wind on the rail.

Deploying at apogee keeps the rocket under canopy from apogee to the ground,
the longest possible drift, so plan for a large search area.

### 2.2 Winds for that day

These are the sources, in order of preference. Each is wrapped as a function
that returns a `WindProfile`, so the rest of the pipeline does not care which
one was used.

1. **Day-of radiosondes:** IGRA soundings from Edwards (72381) and China Lake
   (74612) at 00Z/12Z either side of the launch, interpolated in time.
   `site-climatology/igra.py` already downloads and parses IGRA. We need a
   "single date" mode instead of monthly aggregation.
2. **Reanalysis or model archive** at the pad's coordinates:
   - HRRR (3 km, hourly, archived on AWS from 2014);
   - otherwise ERA5 (31 km, hourly, from 1940);
   - otherwise the GFS analysis.

   These give the wind at the pad at the right hour, which IGRA can't.
3. **Surface wind:** the KMHV METAR for that hour, from the Iowa Environmental
   Mesonet archive (`metar_history.py` already reads it). Use it to anchor the
   lowest few hundred metres, where the main spends most of its descent.
4. **Fallback:** climatology for that month (mean ± standard deviation). This
   is still useful, but the resulting ellipse will be several times bigger.

**Wind uncertainty model.** Each sample's wind is the day-of profile plus a
perturbation:

- one random bias per altitude band, with an error correlated across height
  (σ taken from the sounding-versus-reanalysis disagreement, or about 2 m/s);
- a random direction rotation.

We do not draw an independent random number at each altitude level. Errors
that are independent between levels cancel out over the descent and make the
ellipse look falsely small.

### 2.3 Failure modes as scenarios

A lost rocket is lost for a reason. We run a weighted mix of scenarios, not
only the nominal one:

| Scenario | Model | Starting weight (to discuss) |
|---|---|---|
| Deployed at apogee (believed) | All canopies open at apogee | 0.75 |
| Partial opening or tangle | Canopies open, `CdS` cut by 30–70 % | 0.1 |
| One canopy only | Only the smaller canopy opens, if there is more than one | 0.1 |
| Ballistic (no chute) | Body-only `CdS` | 0.05 |

Each scenario gets its own contour on the map. "Deployed at apogee" spends
the longest under canopy and drifts furthest. "Ballistic" lands closest to the pad and fastest, and is the case
where the rocket may be partly buried.

### 2.4 Uncertainty budget

Each unknown gets a distribution chosen by what we actually know about it. Its share of the landing spread is first estimated by hand, then measured by the simulation.

**How each distribution is chosen.**

1. **Measured value with a tolerance** (rail angle read off the launcher, recorded mass): normal, centred on the reading, σ = the instrument's or reader's stated tolerance.
2. **Known only as a range** (Cd for a canopy type, mass from "between X and Y"): uniform over the range, so no value inside is favoured. Its σ is the range ÷ √12.
3. **Direction with no information** (rail heading): uniform over 0–360°. If people remember "away from the crowd", narrow it to that half.
4. **Wind:** the day-of profile plus an error. Its size per altitude band is the disagreement between two independent sources for that day (balloon sounding vs HRRR or ERA5), or the climatology σ if only one source exists. The error is correlated over about 1–2 km of height, because a real forecast error is.
5. **What went wrong** (scenarios): discrete weights, as in the table above.

**How much each one matters, by hand.** Descent drift is wind × descent time, so to first order:

```latex
v_t = \sqrt{\frac{2 m g}{\rho \, C_D S}}, \qquad t_d \approx \frac{h}{v_t}, \qquad x_d \approx W \, t_d
```

```latex
\frac{\delta x_d}{x_d} \approx \frac{\delta W}{W} + \frac{\delta h}{h} + \frac{1}{2}\frac{\delta m}{m} - \frac{1}{2}\frac{\delta (C_D S)}{C_D S}
```

Rail tilt φ from vertical moves apogee sideways by roughly the ballistic distance:

```latex
x_a \approx 2 h \tan\varphi
```

**Worked example.** These inputs are placeholders until we have the real ones: apogee h = 3000 m AGL, descent mass m = 15 kg (replace with the recorded mass), drag area CdS = 4 m², air density ρ ≈ 1.0 kg/m³, mean wind W = 5 m/s, rail 85° (φ = 5°). That gives v_t ≈ 8.6 m/s, descent time ≈ 350 s and nominal drift ≈ 1.75 km.

| Unknown | Distribution | Where the numbers come from | Landing spread, 1σ (example) |
| --- | --- | --- | --- |
| Wind speed | Normal bias, σ = 2 m/s per band, correlated with height | Sounding vs model disagreement for that day | ~700 m along the wind (upper bound: fully correlated) |
| Wind direction | Normal rotation, σ = 15° | Same comparison | ~450 m across the wind |
| Rail heading | Uniform 0–360° | Nobody recorded it | ~370 m per axis (a ring of radius ~525 m) |
| Weathercocking | Static margin uniform 1–3 calibers | Typical for stable amateur rockets | ~100–300 m; computed by RocketPy runs |
| Apogee | Normal, σ = 15 % | Pre-flight simulation, not measured | ~260 m |
| Canopy Cd | Uniform 1.3–2.2 (σ ≈ 15 %), or maker's figure ±5 % | Canopy type | ~130 m (~45 m with a maker's figure) |
| Descent mass | Normal, σ = 3 % | Recorded mass, minus propellant if weighed loaded | ~25 m |
| Rail inclination | Normal, σ = 1° | Reading the launcher angle | ~105 m |
| Launch time | Normal, σ = 15 min | Logbook or memory | Folded into the wind; small unless a front passed |
| Scenario | Discrete weights | Team judgement | Separate clusters, not a spread |

Combined, these give a landing spread of about 1 km (1σ). The 95 % area is then a region roughly 2.4 km in radius, about 18 km².

**What the example says.** Wind and rail heading make up close to 90 % of the variance. Apogee comes next, at about 260 m, because it is a simulation estimate. Mass and Cd matter far less. So pinning down the day-of winds and the rail heading shrinks the search area most.

**How the simulation measures it.** The script repeats the run once per unknown with only that input varying and the rest at nominal, and reports the landing σ each one produces. That is the same table, computed rather than estimated. It also gives each input's rank correlation with landing position in the full run. If the computed table disagrees with the hand estimate by more than about 2×, that is a bug to find before anyone searches.

### 2.5 Phase 0 deliverable

The deliverable is a script, `star-openrocket/tools/lost_rocket.py`, plus a
YAML input file. Every input is a value with a stated source and spread, for
example `apogee: {value: 3000, unit: m, sd: 450, source: "pre-flight simulation"}`.

It produces:

- the landing points as CSV, with lat/lon;
- a **KML** file for Google Earth or phones, containing:
  - the 50 / 80 / 95 % containment contours;
  - the median point;
  - each scenario's cloud.
- a **search grid**: 100 m cells ranked by probability, written as a CSV and a
  KML overlay. Searching cells in that order covers the most probability per
  hour walked.
- a short report covering:
  - the inputs and their sources;
  - which wind source was used;
  - the number of samples and a convergence check;
  - which inputs the spread is most sensitive to.

The report's sensitivity section tells us which missing fact is worth chasing
down. If rail heading accounts for 60 % of the spread, finding someone who
remembers it is worth more than any amount of modelling.

---

## 3. The app feature (Phases 1–4)

### Phase 1 — library: `physics/dispersion.py`

- **`Dispersion` schema.** Each uncertain input is a distribution: normal,
  uniform, truncated or discrete. Each carries a source string, following the
  repo's provenance convention (no anonymous σ). The inputs are:
  - wind bias and rotation;
  - apogee or motor impulse;
  - mass;
  - Cd of each device;
  - deploy altitude and delay;
  - rail inclination and heading;
  - launch time offset;
  - scenario weights.
- **Seeded sampler.** Use `numpy.random.default_rng(seed)`. Latin hypercube
  sampling is optional. The seed goes in the result, so a run can be
  reproduced exactly.
- **One `fly(sample) -> landing` function** that runs ascent and descent
  together in the backend. This moves the stitching that the Full Flight tab
  currently does in the browser.
- **Two fidelity tiers:**
  - **fast:** the ascent is reduced to a surrogate (apogee position and
    lateral velocity), fitted from a small number of RocketPy runs over the
    ascent parameters. Every sample runs the full descent ODE. Thousands of
    samples take seconds, and RocketPy is not needed at runtime.
  - **full:** RocketPy for every sample. Only as an async job, and only where
    `requirements-flight` is installed.
- **Statistics:**
  - landing points in metres ENU and in lat/lon (local tangent plane at
    `FAR_LAT`/`FAR_LON`);
  - covariance ellipses at 1σ, 2σ and 3σ;
  - kernel-density highest-density contours at 50/80/95 %, because landing
    clouds are often banana-shaped and an ellipse would misdescribe them;
  - the probability-ranked grid;
  - per-input sensitivity (rank correlation of each input with the landing
    distance along the major axis);
  - convergence (whether the 95 % contour area stops changing as N doubles).

**We do not use RocketPy's built-in `MonteCarlo`.** Our descent model, wind
type and device model are our own. RocketPy is optional and absent in CI. And
the corner sweep and study should share one sampler. RocketPy's Monte Carlo is
still useful as a cross-check (see Phase 5).

### Phase 2 — API

- `POST /api/dispersion` starts a job and returns `job_id`.
- `GET /api/dispersion/{job_id}` returns progress, then the result.
- The job runner generalises the in-memory pattern already used for the
  Onshape build (`main.py` `_jobs` plus a thread) into a small shared runner.
  Batch runs no longer have to fit inside `deadline.py`'s 10–25 s budgets.
- `GET /api/dispersion/{job_id}/export.kml` and `.csv`.
- `GET /api/winds/historical?date=…&hour=…` serves the IGRA, HRRR and ERA5
  fetchers. Responses are cached on disk, because these downloads are large and
  the data never changes.

### Phase 3 — UI

Add a new **Dispersion** sub-panel in the Recovery tab, next to Drift and
Corners. It reuses `GroundTrack.tsx` and `WindProfileChart.tsx`.

- **Inputs:**
  - the nominal config, as today;
  - a table of uncertain inputs, each with its distribution and source;
  - the wind source (climatology, historical date and time, or manual);
  - the scenario weights;
  - N and the seed.
- **Outputs:**
  - a map with a satellite or topographic basemap, showing the landing cloud,
    the probability contours, the pad, and range or keep-out boundaries;
  - a sensitivity bar chart;
  - a convergence plot;
  - KML and CSV download buttons.
- **"Find a lost rocket" mode.** This is the same panel, with the airframe
  replaced by apogee-only inputs, as in Phase 0.

### Phase 4 — agents

Add an `openrocket_dispersion` tool to design-mcp
(`star_design_mcp/tools/openrocket.py`). It uses the existing job_id/
`job_status` pattern.

---

## 4. Verification (Phase 5)

The repo's rule applies here: **you cannot verify the sim with the sim.** A
smooth ellipse is not evidence. These are the checks:

1. **Hand calculation.** With a constant wind, no variance and a single chute,
   the drift should be wind × descent time, where descent time = h / v_term and
   v_term = √(2mg / ρ·CdS). This must hold within the ODE's settling error.
2. **Zero-variance collapse.** With every σ = 0, every sample should land on the
   deterministic `/api/drift` + Full Flight answer, bit for bit.
3. **Known statistics.** With only a normal wind bias of σ_w, the landing σ
   along the wind should be σ_w × descent time. The sampled σ should match
   within the expected sampling error for N samples.
4. **Cross-check against RocketPy's own `MonteCarlo`** for the same rocket and
   distributions. This runs locally, or in a CI job that installs
   requirements-flight.
5. **Past STAR flights with a recovered GPS or known landing point.** Run each
   one's day-of winds and check how often the true landing falls inside the
   predicted 50 % and 95 % contours. If too few fall inside, the spread is too
   small, which is the dangerous direction to be wrong in. These flights are
   the only real calibration we have, so please collect what landing data the
   team has.
6. Tests follow the repo's rule: each must go red when the thing it guards is
   broken.

All tests are offline (`conftest.py` blocks sockets). The historical-wind
fetchers are tested against saved fixture files.

---

## 5. Order of work and rough size

| Phase | Content | Rough effort |
|---|---|---|
| 0 | Lost-rocket script: IGRA day-of winds, apogee-anchored ascent, descent ODE, scenarios, KML and search grid | 2–4 days, once the open questions are answered |
| 1 | `physics/dispersion.py` library, two tiers, statistics, tests 1–3 | 1 week |
| 2 | Job runner, endpoints, HRRR/ERA5 fetchers with cache | 3–5 days |
| 3 | Dispersion sub-panel and map | 1 week |
| 4 | design-mcp tool | ½ day |
| 5 | RocketPy cross-check and calibration against past flights | ongoing; needs flight data |

## 6. Open questions

1. Launch site: FAR? If not, where (lat/lon and elevation)?
2. Rail heading. Does anyone remember it, or are there photos or video of the
   rail?
3. Do we still have the simulation file (.ork or similar) behind the apogee
   estimate? Rerunning it with the recorded mass and that day's wind gives a
   better apogee and ascent.
4. Parachutes: canopy type or maker of each, so Cd can be pinned down.
5. Rocket mass: was it weighed with or without the motor loaded, and which
   motor (for the propellant mass)?
6. Was there a tracker? A GPS or radio packet received partway through the
   flight shrinks the search enormously. Also, were there any sightings:
   direction last seen, or "chute seen"?
7. Where people have already searched, so those cells can be marked down
   (Bayesian search update).
8. Do we have past flights with known landing spots for calibration (Phase 5
   test 5)?
